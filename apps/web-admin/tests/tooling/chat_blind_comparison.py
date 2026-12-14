"""在首个请求发出前截获，交叉替换完整装配草案，检验独立清单是否泄漏候选。无网络。"""

import argparse
import json
import re
import sys
from base64 import b64decode
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat.craft_preflight import preflight
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha

_ROOT = (Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation").resolve()


class _Captured(Exception):
    """在生产传输边界停止，不返回伪造的独立清单。"""


def _check_first(request: Record, task: CreativeSession) -> None:
    system, user = request["messages"]
    if system["role"] != "system" or user["role"] != "user":
        raise ValueError("独立请求中存在前文")
    content = user["content"]
    if task.reference:
        text, label, picture = content
        if (
            label != {"type": "text", "text": "参考图"}
            or picture["type"] != "image_url"
            or not picture["image_url"]["url"].startswith("data:image/png;base64,")
            or b64decode(picture["image_url"]["url"].split(",", 1)[1], validate=True)
            != task.reference
        ):
            raise ValueError("输入图片与用户参考不符")
        content = text["text"]
    if content != encode({"用户题意": task.brief, "画幅宽高比": "12:7"}).decode():
        raise ValueError("独立清单收到了题意以外的提示")


def _capture(brief: str, original: bytes | None, draft: Record) -> tuple[str, str]:
    request: Record = {}
    journal: dict[str, bytes] = {}

    def stop(payload: Record) -> Record:
        request.update(payload)
        raise _Captured

    task = CreativeSession(brief, stop, original, journal.__setitem__)
    try:
        preflight(task, draft["plan"], Structure.model_validate(draft["structure"]))
    except _Captured:
        if task.calls != 1 or journal != {"structure-original.json": encode(draft)}:
            raise ValueError("截获时机错误或原方案已改变") from None
        _check_first(request, task)
        return sha(encode(request)), sha(encode(request["messages"][0]))
    raise ValueError("未走到独立推理入口")


def isolate(source: Path, output: Path, references: list[Path]) -> Record:
    """替换为下一题的完整有效合同。仅记录摘要，不存题面、图片或模型凭据。"""
    source, output = source.resolve(strict=True), output.resolve()
    if (
        not all(p != _ROOT and p.is_relative_to(_ROOT) for p in (source, output))
        or source.is_relative_to(output)
        or output.is_relative_to(source)
        or output.exists()
    ):
        raise ValueError("须在验证根使用独立未占用目录")
    refs = {}
    for path in references:
        if not path.is_file() or path.stat().st_size > 32 << 20:
            raise ValueError("参考图无效")
        raw = path.read_bytes()
        refs[sha(raw)] = raw
    inputs = []
    for file in sorted(source.glob("*/subject-contract.json")):
        job = file.with_name("job.json")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", file.parent.name) or any(
            p.resolve(strict=True) != p or not p.is_file() or p.stat().st_size > 1 << 20
            for p in (job, file)
        ):
            raise ValueError("验证输入无效")
        inputs.append(
            (file.parent.name, json.loads(job.read_bytes()), json.loads(file.read_bytes()))
        )
    if len(inputs) < 2:
        raise ValueError("至少需要两份不同的装配方案")
    cases = []
    systems = set()
    for i, (key, job, plan) in enumerate(inputs):
        swap, _, alternate = inputs[(i + 1) % len(inputs)]
        if plan == alternate:
            raise ValueError("替换方案没有变化")
        ref = refs[job["referenceSHA256"]] if job["referenceSHA256"] else None
        a, b = (_capture(job["brief"], ref, d) for d in (plan, alternate))
        if a != b:
            raise ValueError(f"{key} 的首个请求依赖候选设计")
        systems.add(a[1])
        cases.append(
            {
                "case": key,
                "substitute": swap,
                "originalSHA256": sha(encode(plan)),
                "substituteSHA256": sha(encode(alternate)),
                "referenceSHA256": job["referenceSHA256"],
                "requestSHA256": a[0],
                "substituteRequestSHA256": b[0],
            }
        )
    if len(systems) != 1:
        raise ValueError("系统指令随案例变化")
    result = {"cases": cases, "systemSHA256": systems.pop(), "networkCalls": 0, "modelVerdicts": 0}
    output.mkdir(parents=True)
    (output / "blind-inputs.json").write_bytes(encode(result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", type=Path, action="append", default=[])
    args = parser.parse_args()
    print(len(isolate(args.source, args.output, args.reference)["cases"]))
