"""用相同相机、光源和材质复验两份真实主体的结构变化。离线、按题去重、不补造缺失稿。"""

import argparse
import json
import re
import sys
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_subject import _geometry
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_turntable import _angles, _frame
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_occlusion import occlusion_report
from toolkits.studio_chat.workspace import encode, sha

_ROOT = (Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation").resolve()


def _read(path: Path) -> Record:
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 32 << 20:
        raise ValueError("归档证据无效")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("需要归档对象")
    return value


def _valid(row: Record) -> bool:
    ratios = row.get("sizeRatio", [])
    return (
        len(ratios) == 3
        and not row["issues"]
        and min(ratios) >= 1 / 1.5
        and max(ratios) <= 1.5
        and max(ratios) <= 1.5 * min(ratios)
    )


def _groups(data: Record, plan: Record, views: list[Record]) -> Record:
    """按完整组核验。不允许丢掉阵列成员后仅靠剩余的一个实例得分。"""
    counts = {m["id"]: m.get("count") or 1 for m in plan["members"]}
    shaped, exposed, complete = [], [], []
    for key, ids in data["core"].items():
        if len(set(ids)) != counts[key] or len(ids) != counts[key]:
            continue
        complete.append(key)
        rows = [r for r in data["forms"] if r["id"] == key]
        if {r["instance"] for r in rows} == set(ids) and all(_valid(r) for r in rows):
            shaped.append(key)
        if all(sum(i in v["visible"] for v in views) >= 2 for i in ids):
            exposed.append(key)
    # 仅以同一实例、同一端点和同一父件追踪接点。改名导致无法核实也不计保留。
    contacts = sorted(
        {
            "|".join((c["child"], c["end"], c["parent"]))
            for c in data["joints"]["contacts"]
            if c["satisfied"] and c["source"] == "plan"
        }
    )
    return {
        "core": sorted(data["core"]),
        "complete": sorted(complete),
        "shape": sorted(shaped),
        "visible": sorted(exposed),
        "contacts": contacts,
        "issues": len(data["issues"]),
    }


def _delta(a: Record, b: Record) -> Record:
    """结构改善须有新增合格核心组，且不损失旧组或已经满足的设计接点。"""
    if a["core"] != b["core"]:
        raise ValueError("两稿核心目标不一致")
    keys = ("complete", "shape", "visible", "contacts")
    lost = {k: sorted(set(a[k]) - set(b[k])) for k in keys}
    gained = {k: sorted(set(b[k]) - set(a[k])) for k in keys}
    return {
        "lost": lost,
        "gained": gained,
        "improved": bool(gained["shape"]) and not any(lost.values()) and b["issues"] <= a["issues"],
    }


def _shoot(spec: Record, studio: Record, camera: Record, ids: set[str]) -> tuple[Record, bytes]:
    # 素模只控制表面观感。屏幕统计取不透明投影，不能据此声称模型能认出该零件。
    candidate = {
        **spec,
        **studio,
        "camera": camera,
        "materials": [
            {"id": m["id"], "color": "#C6CCD3", "metallic": 0.0, "roughness": 0.72}
            for m in spec["materials"]
        ],
    }
    objects = occlusion_report(candidate, ids, width=576, height=336)["objects"]
    pixels = {r["id"]: round(r["projected"] * r["transmission"], 3) for r in objects}
    visible = sorted(
        r["id"]
        for r in objects
        if r["transmission"] >= 0.1 and r["projected"] * r["transmission"] >= 3
    )
    image = render_scene(candidate)
    return {"visible": visible, "pixels": pixels, "pngSHA256": sha(image)}, image


def _pair(folder: Path, output: Path, original: Path | None = None) -> Record:
    contract = _read(folder / "subject-contract.json")
    targets = Structure.model_validate(contract["structure"])
    prefix = [folder / f"subject-{i}" for i in (1, 2)]
    if original is not None:
        prior = _read(original / "subject-contract.json")
        receipt = _read(folder / "structure-decision.json")
        if (
            receipt["passed"] is not True
            or receipt["source"] != sha(encode(prior))
            or receipt["contract"] != sha(encode(contract))
            or prior == contract
            or _read(folder / "subject-decision.json")["targets"] != receipt["contract"]
        ):
            raise ValueError("历史方案、修订审批和制网回执未能对应")
        prefix = [original / "subject-1"]
        for i in range(1, 6):
            base = folder / f"subject-{i}"
            if base.with_name(base.name + "-measured.json").is_file():
                prefix.append(base)
        if len(prefix) < 2:
            raise ValueError("没有可测量的新网格")
    specs = [_read(p.with_name(p.name + "-scene.json")) for p in prefix]
    compiled = [prepare(s) for s in specs]
    points = np.concatenate([g.triangles.reshape(-1, 3) for _, g in compiled]).astype(float)
    center = (points.max(axis=0) + points.min(axis=0)) * 0.5
    cameras = {
        name: _frame(points, center, axis)[0] for name, axis in _angles(compiled[0][0].camera)
    }
    studio = {
        "width": 576,
        "height": 336,
        "samples": 1,
        "background": "#404650",
        "horizon": "#404650",
        "effects": {"bloom": 0.0, "hologram": []},
        "ambient": 0.42,
        "light": specs[0]["light"],
    }
    canvas = Image.new("RGB", (576 * len(specs), 1008))
    drafts = []
    for index, (spec, (scene, mesh)) in enumerate(zip(specs, compiled, strict=True)):
        base = prefix[index]
        design = _read(base.with_name(base.name + "-design.json"))
        baseline = original is not None and index == 0
        if design["members"] != (prior if baseline else contract)["plan"]["members"]:
            raise ValueError("设计构件清单已改变，不能对同一目标比较")
        original_targets = Structure.model_validate(prior["structure"]) if baseline else targets
        data = measure_core(spec, design, original_targets)
        if sha(encode(data)) != sha(encode(_read(base.with_name(base.name + "-measured.json")))):
            raise ValueError(f"{base} 重新测量与归档不一致")
        if baseline:
            # 只把修订合同作为同一把尺子。旧网格不改名，缺件记零，不沿用旧目标评分。
            design = contract["plan"]
            data = measure_core(spec, design, targets)
        ids = {obj.id for obj in scene.objects}
        views = []
        for i, camera in enumerate(cameras.values()):
            row, image = _shoot(spec, studio, camera, ids)
            views.append(row)
            with Image.open(BytesIO(image)) as shot:
                canvas.paste(shot, (index * 576, i * 336))
        drafts.append(
            {
                **_groups(data, design, views),
                "views": views,
                "triangles": len(mesh.triangles),
                "instances": sorted(ids),
                "geometrySHA256": _geometry(spec),
                "sceneSHA256": sha(encode(spec)),
            }
        )
        if original is not None:
            # 有接触不意味着指定端部接对了。并列给出两项证据，保留原裁决。
            links = [
                (r["child"], r["parent"])
                for r in design.get("joints", [])
                if not r.get("via") and {r["child"], r["parent"]} <= ids
            ]
            report = _read(base.with_name(base.name + "-verdict.json"))
            drafts[-1].update(
                stage=base.name,
                gaps=[
                    {"pair": pair, "gap": gap}
                    for pair, gap in zip(links, joint_gaps(spec, links), strict=True)
                ],
                shapeRatios={row["instance"]: row.get("sizeRatio") for row in data["forms"]},
                reasons=data["issues"],
                modelAccepted=(report["model"] or {}).get("passed") if not baseline else None,
                accepted=report["passed"] if not baseline else None,
            )
    canvas.save(output.with_suffix(".png"))
    if original is not None:
        return {
            "source": original.relative_to(_ROOT).as_posix(),
            "revision": folder.relative_to(_ROOT).as_posix(),
            "contractSHA256": sha(encode(contract)),
            "studio": studio,
            "cameras": cameras,
            "baseline": drafts[0],
            "attempts": drafts[1:],
        }
    return {
        "case": output.name,
        "source": folder.relative_to(_ROOT).as_posix(),
        "contractSHA256": sha(encode(contract)),
        "studio": studio,
        "cameras": cameras,
        "before": drafts[0],
        "after": drafts[1],
        "delta": _delta(*drafts),
    }


def compare(source: Path, output: Path, revision: Path | None = None) -> Record:
    """同一题优先使用主档的完整配对，否则仅使用原始批次的完整配对。绝不跨批拼接。"""
    source, output = source.resolve(strict=True), output.resolve()
    if (
        not all(p != _ROOT and p.is_relative_to(_ROOT) for p in (source, output))
        or source.is_relative_to(output)
        or output.is_relative_to(source)
        or output.exists()
    ):
        raise ValueError("须在验证根使用独立未占用目录")
    if revision is not None:
        revision = revision.resolve(strict=True)
        if (
            revision == _ROOT
            or not revision.is_relative_to(_ROOT)
            or revision == source
            or output.is_relative_to(revision)
        ):
            raise ValueError("修订输入需要独立的验证目录")
        output.mkdir(parents=True)
        result = _pair(revision, output / "transfer", source)
        (output / "transfer.json").write_bytes(encode(result))
        return result
    paths = sorted(p.parent for p in source.glob("*/subject-contract.json"))
    if not paths or any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", p.name) for p in paths):
        raise ValueError("没有有效验证案例")
    output.mkdir(parents=True)
    summary: Record = {"cases": [], "excluded": []}
    for folder in paths:
        pair = next(
            (
                d
                for d in (folder, folder / "initial")
                if all(
                    (d / f"subject-{i}-{stage}.json").is_file()
                    for i in (1, 2)
                    for stage in ("scene", "design", "measured")
                )
            ),
            None,
        )
        if not pair:
            summary["excluded"].append(folder.name)
            continue
        if _read(folder / "subject-contract.json") != _read(pair / "subject-contract.json"):
            raise ValueError("不同批次的合同发生改变，不能替用")
        result = _pair(pair, output / folder.name)
        (output / f"{folder.name}.json").write_bytes(encode(result))
        row = {k: result[k] for k in ("case", "source", "delta")}
        for side in ("before", "after"):
            row[side] = {
                k: len(v) if isinstance(v, list) else v
                for k, v in result[side].items()
                if k in ("issues", "complete", "shape", "visible", "contacts", "core", "triangles")
            }
        summary["cases"].append(row)
        print(folder.name, row["before"]["issues"], row["after"]["issues"], flush=True)
    (output / "summary.json").write_bytes(encode(summary))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--revision", type=Path, help="比较同一原合同经预检修订后的全部实际网格，source 指单题目录"
    )
    args = parser.parse_args()
    compare(args.source, args.output, args.revision)
