"""离线复测同一份归档主体的三个机位和几何摘要，不生成模型投票或改写原档。"""

import argparse
import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat import scene_geometry
from toolkits.studio_chat.craft_gate import inspect_subject
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha

_ROOT = (Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation").resolve()


def _read(folder: Path, name: str) -> Record:
    file = folder / name
    if file.resolve(strict=True) != file or not file.is_file() or file.stat().st_size > 32 << 20:
        raise ValueError("无效的主体归档文件")
    content = json.loads(file.read_bytes())
    if not isinstance(content, dict):
        raise ValueError("归档必须是对象")
    return content


def _offline(_: Record) -> Record:
    raise RuntimeError("基准禁止调用模型")


def _run(folder: Path, index: int) -> Record:
    spec = _read(folder, "subject-1-scene.json")
    plan = _read(folder, "subject-1-design.json")
    targets = Structure.model_validate(_read(folder, "subject-contract.json")["structure"])
    # 固定输入并将预算设为已用完，实测几何、投影、遮挡与 PNG。此时不会有模型批准。
    task = CreativeSession("离线三机位复算", _offline, budget=1)
    task.calls = task.budget
    with patch.object(scene_geometry, "_build", wraps=scene_geometry._build) as build:
        start = perf_counter()
        cpu = process_time()
        verdict, photos = inspect_subject(task, spec, plan, targets)
        duration = perf_counter() - start
        used = process_time() - cpu
    if len(photos) != 3 or verdict.get("model") is not None:
        raise ValueError(f"{folder.name} 缺少独立三视图或意外调用模型")
    return dict(
        case=folder.name,
        index=index,
        wall=duration,
        cpu=used,
        builds=build.call_count,
        images=[sha(data) for _, data in photos],
        geometry=verdict["geometry"],
        calls=task.calls - 1,
    )


def main() -> None:
    """通过目录传入各题的原始合同、首稿设计和场景。输出新文件，拒绝覆盖。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, nargs="+")
    parser.add_argument("--rounds", type=int, choices=range(1, 10), default=3)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    folders = [p.resolve(strict=True) for p in args.cases]
    target = args.output.resolve()
    if not all(p.is_relative_to(_ROOT) for p in [*folders, target]) or target.exists():
        parser.error("输入输出须位于验证区，输出文件不能已存在")
    if len(folders) > 64 or len({p.name for p in folders}) != len(folders):
        parser.error("案例目录名称不能重复，最多 64 题")
    runs = []
    for index in range(args.rounds):
        for folder in folders[:: (-1 if index % 2 else 1)]:
            runs.append(_run(folder, index))
    totals = {key: 0.0 for key in ("wall", "cpu", "builds")}
    for folder in folders:
        rows = [r for r in runs if r["case"] == folder.name]
        if len({(r["geometry"], *r["images"]) for r in rows}) != 1:
            raise ValueError(f"{folder.name} 重复取景结果不一致")
        for key in totals:
            totals[key] += median(row[key] for row in rows)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as fp:
        fp.write(encode({"sumOfMedians": totals, "runs": runs}))
    print(json.dumps(totals))


if __name__ == "__main__":
    main()
