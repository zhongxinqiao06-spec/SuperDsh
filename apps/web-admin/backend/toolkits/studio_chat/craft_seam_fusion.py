"""在三机位验收前为有明确依据的连续放样重建共享接缝。保持原始零件、关节与控制点。"""

import re
from collections import Counter

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import (
    Scene,
    _Loft,
    _rotation,
    geometry_cache,
    prepare_rest,
)
from toolkits.studio_chat.workspace import encode, sha

# 历史模型没有连续体字段。仅有自然语言证据仍不足以判定，后面还要逐端验证同心、同径。
_CONTINUOUS = re.compile(r"同轴连续|连续过渡|无缝衔接|连续曲面|\bseamless\b", re.I)
_SEPARATE = re.compile(r"不|非|独立|铰|活动|可拆|转动|\b(no|not|separate|joint|hinge)\b", re.I)


def _members(spec: Record, plan: Record) -> dict[str, str]:
    result = {}
    for group in identity_report(plan, spec)["members"]:
        if group["status"] in {"direct", "alias"} and len(group["instances"]) == 1:
            result[group["id"]] = group["instances"][0]
    counts = Counter(result.values())
    return {key: value for key, value in result.items() if counts[value] == 1}


def missing_seams(spec: Record, plan: Record) -> list[str]:
    """实际制网成功后核对每条明示的连续体关系，未编译或身份已丢失则否决。"""
    claimed = [m for m in plan.get("members", []) if m.get("continuous") is True]
    if not claimed:
        return []
    ids = _members(spec, plan)
    pairs = {frozenset((s["left"], s["right"])) for s in spec.get("seams", [])}
    errors = []
    for row in claimed:
        obj = ids.get(row["id"])
        base = ids.get(row.get("parent"))
        if not obj or not base or frozenset((obj, base)) not in pairs:
            errors.append(
                f"{row['id']} 与 {row.get('parent')} 没有实现连续体共享接缝，请对齐两侧放样端环和切向"
            )
    return errors


def _ends(scene: Scene) -> dict[str, dict[str, tuple[np.ndarray, np.ndarray]]]:
    meshes = {m.id: m for m in scene.meshes if isinstance(m, _Loft)}
    uses = Counter(o.mesh for o in scene.objects)
    result: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]] = {}
    for obj in scene.objects:
        m = meshes.get(obj.mesh)
        if not m or uses[obj.mesh] != 1:
            continue
        result[obj.id] = {}
        for side, node, rounded in (
            ("start", m.sections[0], m.roundStart),
            ("end", m.sections[-1], m.roundEnd),
        ):
            if rounded or min(node[3:]) <= 0:
                continue
            center = _rotation(obj.rotation) @ (np.array(node[:3]) * obj.scale) + obj.position
            result[obj.id][side] = (center, np.array(sorted(node[3:])) * min(obj.scale))
    return result


def _pairs(spec: Record, plan: Record, targets: Structure) -> list[Record]:
    eligible = []
    blocked = {f.id for f in targets.forms if f.cavity != "none"}
    blocked.update(m["id"] for m in plan.get("members", []) if (m.get("count") or 1) > 1)
    # 仅禁止把分叉或支撑的接合面本身焊掉，另一端仍允许与同轴段连续衔接。
    excluded = {frozenset((r.root, k)) for r in targets.branches for k in r.arms}
    excluded.update(frozenset((r.load, k)) for r in targets.supports for k in r.bases)
    for m in plan.get("members", []):
        key, parent = m["id"], m.get("parent")
        if (
            not parent
            or m.get("joint") != "touch"
            or key in blocked
            or parent in blocked
            or frozenset((key, parent)) in excluded
        ):
            continue
        declared = m.get("continuous")
        shape = m.get("shape", "")
        if declared is True or (
            declared is None
            and m.get("profile") == "volume"
            and _CONTINUOUS.search(shape)
            and not _SEPARATE.search(shape)
        ):
            eligible.append((key, parent, declared is True))
    if not eligible:
        return []
    scene = Scene.model_validate(spec)
    ids = _members(spec, plan)
    ends = _ends(scene)
    pending: list[Record] = []
    taken = Counter[tuple[str, str]]()
    for a, b, declared in eligible:
        left, right = ids.get(a), ids.get(b)
        if not left or not right or left not in ends or right not in ends:
            continue
        matches = []
        for side, (p, r) in ends[left].items():
            for other, (q, s) in ends[right].items():
                scale = min(*r, *s)
                if declared:
                    valid = np.linalg.norm(p - q) <= scale * 0.1
                else:
                    valid = np.linalg.norm(p - q) <= scale * 1e-4 and np.allclose(
                        r, s, rtol=1e-4, atol=1e-7
                    )
                if valid:
                    matches.append(dict(left=left, leftEnd=side, right=right, rightEnd=other))
        if len(matches) == 1:
            edge = matches[0]
            taken[(left, edge["leftEnd"])] += 1
            taken[(right, edge["rightEnd"])] += 1
            pending.append(edge)
    return [
        e
        for e in pending
        if taken[e["left"], e["leftEnd"]] == taken[e["right"], e["rightEnd"]] == 1
    ]


def _summary(report: Record) -> Record:
    return {
        "issues": len(report["issues"]),
        "sectionError": sum(
            (s["actual"] - s["expected"]) ** 2 for row in report["forms"] for s in row["sections"]
        ),
    }


def _safe(old: Record, new: Record) -> bool:
    # 新接缝允许局部取样变化，但既有合格项不能出界，已满足的接点不得断开。
    def defects(data: Record) -> set[str]:
        return {s.split(" 的宽高深相对设计为")[0].split("截面宽度偏差")[0] for s in data["issues"]}

    def contacts(data: Record) -> set[tuple[str, str, str]]:
        return {
            (r["child"], r["parent"], r["end"])
            for r in data["joints"]["contacts"]
            if r["satisfied"]
        }

    if (
        old["identity"] != new["identity"]
        or old["core"] != new["core"]
        or len(new["issues"]) > len(old["issues"])
        or not defects(new) <= defects(old)
        or contacts(old) - contacts(new)
    ):
        return False
    if [r["instance"] for r in old["forms"]] != [r["instance"] for r in new["forms"]]:
        return False
    for a, b in zip(old["forms"], new["forms"], strict=True):
        if len(a["sections"]) != len(b["sections"]):
            return False
        # 环数变化可能令椭圆更接近真正极点。仅在向冻结尺寸收敛的轴上允许超过 1% 的变化。
        moved = ~np.isclose(a["size"], b["size"], rtol=0.01, atol=1e-7)
        desired = np.asarray(a["target"]) * old["scale"]
        if np.any(moved & (np.abs(b["size"] - desired) >= np.abs(a["size"] - desired))):
            return False
        if any(
            abs(v["actual"] - v["expected"]) > abs(u["actual"] - u["expected"]) + 0.02
            for u, v in zip(a["sections"], b["sections"], strict=True)
        ):
            return False
    return True


@geometry_cache()
def fuse_sections(task: CreativeSession, spec: Record, plan: Record, targets: Structure) -> Record:
    """每个合格端点最多使用一次。只增添声明式接缝，候选不通过则原样返回，继续常规验收。"""
    if spec.get("seams"):
        return spec
    pairs = _pairs(spec, plan, targets)
    if not pairs:
        return spec
    evidence: Record = {"adopted": False, "pairs": pairs, "original": sha(encode(spec))}
    result = spec
    try:
        candidate = {**spec, "seams": pairs}
        before = prepare_rest(spec)[1]
        after = prepare_rest(candidate)[1]
        if len(after.owner) > len(before.owner):
            raise ValueError("接缝超出原有三角面预算")
        old, new = measure_core(spec, plan, targets), measure_core(candidate, plan, targets)
        evidence.update(
            before={**_summary(old), "faces": len(before.owner)},
            after={**_summary(new), "faces": len(after.owner)},
        )
        if not _safe(old, new):
            raise ValueError("接缝会破坏原有尺寸、身份、截面或接合关系")
        evidence.update(adopted=True, trial=sha(encode(candidate)))
        result = candidate
    except ValueError as exc:
        evidence["reason"] = str(exc)[:200]
    task.save("seam-fusion", evidence)
    return result
