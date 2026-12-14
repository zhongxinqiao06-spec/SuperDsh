"""历史控制点负对照。固定分镜和已存源件，只改变制网时的结构输入。全程离线。"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.craft_subject import _geometry
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_turning import apply_axes
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha

_VALIDATION = (
    Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
).resolve()
_CASE = r"[A-Za-z0-9_-]{1,80}"


def _bytes(path: Path) -> bytes:
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 2**20:
        raise ValueError("证据路径或大小不合法")
    return path.read_bytes()


class Archive:
    """按原归档的相对文件名和 SHA256 精确取证，不将不同题、不同轮次相互补齐。"""

    def __init__(self, root: Path):
        self.root = root
        raw = _bytes(root / "SHA256SUMS")
        self.sha256 = sha(raw)
        self.index: dict[str, str] = {}
        for line in raw.decode("utf8").splitlines():
            digest, _, name = line.partition("  ")
            if not name or name in self.index or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("证据目录存在非法摘要或重复名称")
            self.index[name] = digest

    def read(self, name: str) -> Record:
        if name not in self.index:
            raise ValueError(f"摘要表缺少 {name}")
        path = self.root / name
        if not path.is_relative_to(self.root):
            raise ValueError("证据不属于当前目录")
        raw = _bytes(path)
        if sha(raw) != self.index[name]:
            raise ValueError(f"证据摘要不符 {name}")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError(f"证据格式不符 {name}")
        return value


def _targets(contract: Record) -> Structure:
    targets = Structure.model_validate(contract["structure"])
    targets.bind(validated_plan(contract["plan"]))
    return targets


def _compile(lens: Lens, raw: Record, contract: Record) -> Record:
    # source 已是原装配阶段留下的控制点。禁止在这里补造新件或重跑模型、配准、返修。
    source = apply_axes(raw, _targets(contract))
    result = sculpture(lens, source)
    _, mesh = prepare_rest(result)
    return {
        "controlSHA256": sha(encode(source)),
        "geometrySHA256": _geometry(result),
        "triangles": len(mesh.triangles),
    }


def _attempts(archive: Archive, prefix: str, kind: str) -> set[int]:
    pattern = re.compile(re.escape(prefix) + r"subject-([1-9][0-9]*)-" + kind + r"\.json")
    return {int(found[1]) for name in archive.index if (found := pattern.fullmatch(name))}


def _inspect(history: Archive, plans: Archive, key: str) -> Record:
    root = key + "/"
    proposal = plans.read(key + ".json")
    job = history.read(root + "job.json")
    original = history.read(root + "subject-contract.json")
    candidate = proposal["candidate"]
    proof = history.read(root + "proof.json")
    if (
        proof["case"] != key
        or proposal["case"] != key
        or proof["title"] != proposal["title"]
        or original != proposal["source"]
        or sha(encode(original)) != proposal["sourceSHA256"]
        or sha(encode(candidate)) != proposal["candidateSHA256"]
        or proposal["modelReview"] is not None
        or proposal["approved"] is not False
        or proposal["meshStarted"] is not False
    ):
        raise ValueError(f"{key} 的案例或修订合同无法对应")
    # 同一题全程只用一个归档批次。主路径无成对记录时才从首批选取，以免补选更好看的稿。
    prefix = root
    incomplete: list[str] = []
    for prefix in (root, root + "initial/"):
        sources = _attempts(history, prefix, "source")
        scenes = _attempts(history, prefix, "scene")
        incomplete.extend(prefix + f"subject-{i}" for i in sorted(sources ^ scenes))
        active = sorted(sources & scenes)
        if active:
            break
    else:
        raise ValueError(f"{key} 缺少完整控制点和工程对")
    if (
        history.read(prefix + "subject-contract.json") != original
        or history.read(prefix + "core-targets.json") != original["structure"]
        or history.read(prefix + "job.json") != job
        or history.read(prefix + "proof.json")["case"] != key
    ):
        raise ValueError(f"{key} 的冻结目标或原始题意不一致")
    lenses = [
        name
        for name in history.index
        if re.fullmatch(re.escape(prefix) + r"lens-[0-9]+\.json", name)
    ]
    if len(lenses) != 1 or any(name.startswith(prefix + "extent-") for name in history.index):
        raise ValueError(f"{key} 缺少唯一最终分镜")
    lens = Lens.model_validate(history.read(lenses[0])["result"])
    attempts = []
    seen: dict[str, int] = {}
    for i in active:
        stem = prefix + f"subject-{i}-"
        raw = history.read(stem + "source.json")
        scene = history.read(stem + "scene.json")
        verdict = stem + "verdict.json"
        if verdict in history.index and history.read(verdict).get("scene") != sha(encode(scene)):
            raise ValueError(f"{key} 第 {i} 稿工程与验收回执不匹配")
        digest = sha(encode(raw))
        before = _compile(lens, raw, original)
        after = _compile(lens, raw, candidate)
        if sha(encode(raw)) != digest:
            raise ValueError("制网过程意外修改控制点")
        attempts.append(
            {
                "index": i,
                "earliest": i == active[0],
                "sameSourceAs": seen.get(digest),
                "sourceSHA256": digest,
                "archivedSceneSHA256": sha(encode(scene)),
                "original": before,
                "candidate": after,
                "controlsChanged": before["controlSHA256"] != after["controlSHA256"],
                "geometryChanged": before["geometrySHA256"] != after["geometrySHA256"],
            }
        )
        seen.setdefault(digest, i)
    old_ids = {r["id"] for r in original["plan"]["members"]}
    new_ids = {r["id"] for r in candidate["plan"]["members"]}
    return {
        "case": key,
        "title": proposal["title"],
        "batch": prefix,
        "fallback": root != prefix,
        "incompleteIgnored": incomplete,
        "jobSHA256": sha(encode(job)),
        "lensSHA256": history.index[lenses[0]],
        "contractChanged": original != candidate,
        "structureChanged": original["structure"] != candidate["structure"],
        "sourceSHA256": proposal["sourceSHA256"],
        "candidateSHA256": proposal["candidateSHA256"],
        "addedDesignIds": sorted(new_ids - old_ids),
        "attempts": attempts,
    }


def _counts(rows: list[Record]) -> Record:
    return {
        "pairs": len(rows),
        "controlsChanged": sum(r["controlsChanged"] for r in rows),
        "geometryChanged": sum(r["geometryChanged"] for r in rows),
        "originalTriangles": sum(r["original"]["triangles"] for r in rows),
        "candidateTriangles": sum(r["candidate"]["triangles"] for r in rows),
    }


def _totals(cases: list[Record]) -> Record:
    rows = [a for c in cases for a in c["attempts"]]
    return {
        "cases": len(cases),
        "contractChangedCases": sum(c["contractChanged"] for c in cases),
        "structureChangedCases": sum(c["structureChanged"] for c in cases),
        "multipleAttemptCases": sum(len(c["attempts"]) > 1 for c in cases),
        "fallbackCases": [c["case"] for c in cases if c["fallback"]],
        "earliest": _counts([a for a in rows if a["earliest"]]),
        "later": _counts([a for a in rows if not a["earliest"]]),
        "all": _counts(rows),
        "duplicateSources": sum(a["sameSourceAs"] is not None for a in rows),
        "changedContractsOnly": _counts(
            [a for c in cases if c["contractChanged"] for a in c["attempts"]]
        ),
    }


def compare(source: Path, proposals: Path, output: Path, controls: set[str]) -> Record:
    """对两份隔离归档逐一核验，并在未占用的独立目录写入 JSON 证据。"""
    paths = [p.resolve() for p in (source, proposals, output)]
    if (
        any(not p.is_relative_to(_VALIDATION) or p == _VALIDATION for p in paths)
        or any(
            a.is_relative_to(b) for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j
        )
        or output.is_symlink()
        or paths[2].exists()
    ):
        raise ValueError("输入归档与新输出目录须位于隔离验证根内且互不包含")
    history, plans = Archive(paths[0]), Archive(paths[1])
    keys = {
        p.split("/")[0] for p in history.index if re.fullmatch(_CASE + "/subject-contract.json", p)
    }
    proposed = {p[:-5] for p in plans.index if re.fullmatch(_CASE + r"\.json", p)}
    if (
        not keys
        or keys != proposed
        or not controls <= keys
        or plans.read("汇总.json")["cases"] != len(keys)
    ):
        raise ValueError("案例全集不一致或指定了未知对照案例")
    cases = [_inspect(history, plans, key) for key in sorted(keys)]
    totals = {
        "all": _totals(cases),
        "benchmark": _totals([c for c in cases if c["case"] not in controls]),
        "control": _totals([c for c in cases if c["case"] in controls]),
    }
    report = {
        "purpose": "固定历史控制点，比较原合同和候选合同在 apply_axes 及 sculpture 初始制网时的几何差异。",
        "limitations": "不调用模型，不补写控制点，不评估模型独立发现、整景美术质量或最终审批。面数为展开后的初始三角面数。",
        "selection": "主路径优先，无完整稿时使用同合同首批记录。每题最早可测稿独立计数，后续稿不作为新题。",
        "modelCalls": 0,
        "controls": sorted(controls),
        "historyIndexSHA256": history.sha256,
        "proposalIndexSHA256": plans.sha256,
        "totals": totals,
        "cases": cases,
    }
    paths[2].mkdir(parents=True)
    with (paths[2] / "mesh-counterfactual.json").open("x", encoding="utf8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
    return totals


def main() -> None:
    """--control 可重复指定对照题，未指定时整批按主样本统计。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "proposals", "output"):
        parser.add_argument("--" + field, required=True, type=Path)
    parser.add_argument("--control", action="append", default=[])
    args = parser.parse_args()
    print(
        json.dumps(
            compare(args.source, args.proposals, args.output, set(args.control)), ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
