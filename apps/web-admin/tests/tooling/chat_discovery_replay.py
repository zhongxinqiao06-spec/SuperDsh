"""用实际请求摘要和已有供应商回执离线重演盲推、复核、修订及主体制作。拒绝网络或缺答补造。"""

import argparse
import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat import (
    craft_expectations,
    craft_plan_repair,
    craft_preflight,
    craft_subject,
)
from toolkits.studio_chat.craft_design import Lens, direct_world
from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_subject import SubjectRejected
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha

_ROOT = (Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation").resolve()


def _read(p: Path) -> Record:
    if p.resolve(strict=True) != p or not p.is_file() or p.stat().st_size > 2**21:
        raise ValueError("不合法的回放数据")
    record = json.loads(p.read_bytes())
    if not isinstance(record, dict):
        raise ValueError("回放数据格式无效")
    return record


def _typed(task: CreativeSession, *, attempts: int = 2) -> Expectations:
    """仅重现第二次请求带有具体字段错误的实验组。语义清单和合法性判定没有更换。"""

    def check(raw: Record) -> None:
        try:
            Expectations.model_validate(raw)
        except ValueError as error:
            roles = raw.get("roles")
            if not isinstance(roles, list) or len(roles) > 26:
                raise
            core = [
                str(r.get("id", ""))[:36]
                for r in roles
                if isinstance(r, dict) and r.get("core") is True
            ]
            ratios = raw.get("ratios")
            if not core or not isinstance(ratios, list):
                raise
            # 只反馈盲推自身已给出的角色，绝不把候选装配的字段注入独立请求。
            axes = {"x", "y", "z", "min", "max"}
            for i, row in enumerate(ratios):
                if not isinstance(row, dict):
                    raise
                left, right = row.get("left"), row.get("right")
                a, b = row.get("dim"), row.get("ref")
                if (
                    left not in core
                    or right not in core
                    or not isinstance(a, str)
                    or not isinstance(b, str)
                    or a not in axes
                    or b not in axes
                    or (left, a) == (right, b)
                ):
                    raise ValueError(
                        f"ratios[{i}] 的尺寸引用不合法。dim 是分子方向，ref 是分母方向，"
                        '二者只能填 "x"、"y"、"z"、"max"、"min" 之一，不能填解释或物体名。'
                        "分子分母不可为同一尺寸。每一项的 left 和 right 只可取核心 ID " + str(core)
                    ) from error
            raise

    raw = task.ask("structure-brief", craft_expectations._EXTRACT, {}, check, attempts=attempts)
    return Expectations.model_validate(raw)


def _replay(home: Path, source: Path, ref: bytes | None, stage: str, ledger: Record) -> Record:
    dest = home / stage
    job = (
        _read(dest / "job.json")
        if (dest / "job.json").exists()
        else _read(source / home.name / "job.json")
    )
    original = _read(dest / "structure-original.json")
    reference = ref if job["referenceSHA256"] else None
    if (sha(reference) if reference else None) != job["referenceSHA256"]:
        raise ValueError("原始参考摘要不一致")
    calls = []
    folder = dest

    def replay(payload: Record) -> Record:
        digest = sha(encode(payload))
        raw = _read(home / f"response-{digest}.json")
        if (
            raw["requestSHA256"] != digest
            or raw["status"] != 200
            or raw["state"] != "received"
            or raw["model"] != "deepseek-flash"
            or not raw.get("responseId")
        ):
            raise ValueError("回执校验失败")
        item = {
            k: raw[k] for k in ("responseId", "model", "requestSHA256", "usage", "finish_reason")
        }
        item["answerSHA256"] = sha(encode(raw["content"]))
        if ledger.setdefault(raw["responseId"], item) != item:
            raise ValueError("响应 ID 冲突")
        calls.append(raw["responseId"])
        return {
            "model": raw["model"],
            "choices": [
                {
                    "finish_reason": raw["finish_reason"],
                    "message": {"content": raw["content"], "tool_calls": raw.get("tool_calls")},
                }
            ],
        }

    def compare(label: str, data: bytes) -> None:
        p = folder / label
        if p.resolve(strict=True) != p or p.parent != folder or p.read_bytes() != data:
            raise ValueError(f"重放与原始产出不同 {home.name} {stage} {label}")

    task = CreativeSession(job["brief"], replay, reference, compare, budget=32)
    start = Structure.model_validate(original["structure"])
    with patch.object(
        craft_preflight,
        "infer_expectations",
        _typed if stage == "typed" else craft_expectations.infer_expectations,
    ):
        result = craft_preflight.preflight(task, original["plan"], start)
    (first_path,) = dest.glob("structure-brief-1*.json")
    first = _read(first_path)
    row: Record = {
        "case": home.name,
        "stage": stage,
        "firstAnswer": first.get("result", first.get("candidate")),
        "firstValid": "result" in first,
        "preflight": result.decision,
        "calls": calls,
        "briefSHA256": sha(job["brief"].encode()),
        "referenceSHA256": job["referenceSHA256"],
    }
    if (dest / "structure-requirements.json").exists():
        row["requirements"] = _read(dest / "structure-requirements.json")["expectations"]
    if not result.decision["passed"]:
        return row
    approved = result.contract()
    compare("approved-contract.json", encode(approved))
    if not (dest / "selected-lens.json").exists():
        return row
    lens = direct_world(task)
    compare("selected-lens.json", encode(lens.model_dump()))
    if not (home / "build").is_dir():
        return row
    folder = home / "build"
    # 只替换历史输入的读取点。预检、造型、制网和三视复验依然逐步重算。
    builder = CreativeSession(job["brief"], replay, reference, compare, budget=32)
    with (
        patch.object(craft_subject, "blueprint", return_value=original["plan"]),
        patch.object(craft_subject, "define_structure", return_value=start),
    ):
        try:
            built = craft_subject.build_subject(
                builder, Lens.model_validate(lens.model_dump()), rounds=2
            )
            built.verify()
            row["subject"] = built.decision
        except SubjectRejected as exc:
            row["subject"] = exc.receipt
    if row["subject"]["targets"] != result.decision["contract"]:
        raise ValueError("造型时方案已被改写")
    return row


def verify(run: Path, source: Path, protocols: Path, reference: Path, output: Path) -> Record:
    """只允许从隔离验证目录读取历史项目，输出仅含结构证据与用量。"""
    run, source, protocols = (p.resolve(strict=True) for p in (run, source, protocols))
    output = output.resolve()
    if (
        not all(p != _ROOT and p.is_relative_to(_ROOT) for p in (run, source, protocols, output))
        or output.exists()
        or output.is_relative_to(source)
        or output.suffix != ".json"
    ):
        raise ValueError("验证路径无效或已有回放报告")
    if reference.stat().st_size > 32 << 20:
        raise ValueError("参考文件过大")
    data = reference.read_bytes()
    ledger: Record = {}
    rows = []
    expected: set[str] = set()
    for batch, config in _read(protocols).items():
        for name, stages in config["experiments"].items():
            if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", k) for k in (batch, name)):
                raise ValueError("批次或题号无效")
            home = run / batch / "live" / name
            expected.update(p.stem.removeprefix("response-") for p in home.glob("response-*.json"))
            for stage in stages:
                if stage not in {"review", "typed"}:
                    raise ValueError("未知实验阶段")
                with (
                    patch.object(craft_expectations, "_EXTRACT", config["extract"]),
                    patch.object(craft_plan_repair, "_FIX", config["repair"]),
                ):
                    rows.append({"batch": batch, **_replay(home, source, data, stage, ledger)})
    if not ledger or expected != {x["requestSHA256"] for x in ledger.values()}:
        raise ValueError("未完整覆盖原始回执")
    result = {
        "networkCalls": 0,
        "uniqueResponses": len(ledger),
        "totalTokens": sum(r["usage"]["total_tokens"] for r in ledger.values()),
        "runs": rows,
        "receipts": ledger,
    }
    output.parent.mkdir(exist_ok=True, parents=True)
    with output.open("xb") as f:
        f.write(encode(result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("run", "source", "protocols", "reference", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    print(verify(**vars(parser.parse_args()))["uniqueResponses"])
