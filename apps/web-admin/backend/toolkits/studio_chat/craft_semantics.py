"""按设计意图复核静态主体。分开报告可证实的违约、待确认的语义和算法无法确诊的情况。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import _closest, _parts, joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest


def _basin(mesh: Record) -> bool:
    if mesh["type"] != "lathe":
        return False
    profile = np.array(mesh["profile"], dtype=float)
    if profile[0, 0] > profile[-1, 0]:
        profile = profile[::-1]
    r, y = profile.T
    height = y[-1] - y[0]
    if r[-1] <= 0 or abs(height) <= 1e-6 or r[0] > 0.12 * r[-1]:
        return False
    x = r / r[-1]
    z = (y - y[0]) / height
    # 必须存在内侧低于母线弦的中间截面，排除圆锥、倒扣凸面与平板。
    return bool(
        np.min(np.diff(x)) >= -0.01
        and np.min(np.diff(z)) >= -0.01
        and np.any((x > 0.15) & (x < 0.85) & (x - z > 0.035))
    )


def _shape(profile: str | None, mesh: Record, points: np.ndarray) -> tuple[str, str, bool] | None:
    centered = points - points.mean(axis=0)
    a, b, c = np.linalg.svd(centered, compute_uv=False)
    if b < 1e-7 * max(a, 1e-7):
        return "collapse", "网格退化成点或线", True
    if profile == "basin" and not _basin(mesh):
        return (
            "basin",
            "未检出中心至外缘连续的凹曲面",
            mesh["type"] in {"box", "sphere", "torus", "cone", "cylinder"},
        )
    if profile == "rod" and a < 1.55 * b:
        return "rod", "长轴不明显，检查是否符合杆件", False
    if profile == "sheet" and (b < 0.045 * a or c > 0.65 * b):
        return "sheet", "宽薄面退化为窄条或厚块", False
    if profile == "ring" and mesh["type"] in {"box", "sphere", "cone", "cylinder"}:
        return "ring", "环件实际为无孔实体", True
    if profile == "volume" and c < 0.01 * b:
        return "volume", "体积特征近乎共面", False
    return None


def semantic_report(plan: Record, hero: Record) -> Record:
    """仅评价已制成的主体。间隙为三角面候选上界，包围盒只提供分离或越界的单向证据。"""
    identity = identity_report(plan, hero)
    members = {m["id"]: m for m in identity["members"]}
    scene, geometry = prepare_rest(hero)
    mesh = {m["id"]: m for m in hero["meshes"]}
    points = {
        o.id: geometry.triangles[geometry.owner == i].reshape(-1, 3).astype(float)
        for i, o in enumerate(scene.objects)
    }
    types = {o.id: mesh[o.mesh] for o in scene.objects}
    low = {key: p.min(axis=0) for key, p in points.items()}
    high = {key: p.max(axis=0) for key, p in points.items()}
    size = {key: float(np.linalg.norm(high[key] - low[key])) for key in points}
    issues: list[Record] = []

    def note(code: str, key: str, reason: str, hard: bool = False, **details: object) -> None:
        issues.append(dict(code=code, id=key, reason=reason, blocking=bool(hard), **details))

    if not members:
        note("unplanned", "主体", "无有效装配图，无法核实设计意图")
    clearance: list[tuple[str, str]] = []
    signatures: dict[bytes, str] = {}
    for row in plan.get("members", []):
        name = row["id"]
        state = members[name]
        ids = state["instances"]
        if not ids:
            note(
                state["status"],
                name,
                "未找到可单独核验的实体",
                state["status"] == "removed",
                critical=row.get("show", False),
                mergedInto=state.get("containedIn"),
            )
            continue
        count = row.get("count")
        if count and len(ids) != count:
            note(
                "count",
                name,
                f"预期{count}件，仅能对应{len(ids)}件",
                expected=count,
                actual=len(ids),
            )
        parents = members.get(row.get("parent"), {}).get("instances", [])
        for key in ids:
            p = points[key]
            sig = p.tobytes()
            if sig in signatures:
                note("duplicate", key, "与其他实例网格完全重合", True, other=signatures[sig])
            signatures[sig] = key
            if mismatch := _shape(row.get("profile"), types[key], p):
                note(
                    mismatch[0],
                    key,
                    mismatch[1],
                    mismatch[2],
                    designId=name,
                    actual=types[key]["type"],
                )
            if row["joint"] not in {"inside", "clearance"}:
                continue
            if len(parents) != 1:
                note("parent", key, "套合关系缺少唯一父件")
                continue
            parent = parents[0]
            if row["joint"] == "clearance":
                if len(clearance) < 32:
                    clearance.append((key, parent))
                else:
                    note("budget", key, "超出活动间隙复核预算")
            else:
                outside = float(
                    max(np.max(low[parent] - low[key]), np.max(high[key] - high[parent]))
                )
                if outside > 0.005 * size[parent]:
                    note(
                        "outside", key, "实体超出父件包围盒", True, parent=parent, distance=outside
                    )

    for (kid, base), gap in zip(clearance, joint_gaps(hero, clearance), strict=True):
        if gap < 1e-6 * min(size[kid], size[base]):
            note("clearance", kid, "活动件静止姿态无有效间隙", True, parent=base)
    for link in identity["links"]:
        if link["status"] == "unverified":
            note("unverified", link["child"], link["reason"], parent=link["parent"])
    pairs = [(kid, base) for kid, base in identity["pairs"]]
    for (kid, base), gap in zip(pairs, joint_gaps(hero, pairs), strict=True):
        scale = max(1e-7, min(size[kid], size[base]))
        lower = float(
            np.linalg.norm(np.maximum(np.maximum(low[kid] - high[base], low[base] - high[kid]), 0))
        )
        if gap / scale > 0.005:
            proven = bool(lower / scale > 0.005)
            note(
                "gap",
                kid,
                "设计接触的两个实体分离" if proven else "未证实在接触容差内",
                proven,
                parent=base,
                relative=gap / scale,
                minimum=lower / scale,
            )

    def brief(blocking: bool) -> list[str]:
        return [f"{i['id']} · {i['reason']}" for i in issues if i["blocking"] == blocking]

    return {
        "issues": issues,
        "blockers": brief(True),
        "concerns": brief(False),
        "members": len(members),
        "pairs": len(pairs),
        "clearancePairs": len(clearance),
    }


def _restore_basin(spec: Record, key: str) -> Record:
    """只重建单件旋转体且两端有明确口径差。保留口沿方向、中心底点和最大口径。"""
    result = deepcopy(spec)
    item = next((o for o in result["objects"] if o["id"] == key), None)
    if item is None or sum(o.mesh == item["mesh"] for o in prepare_rest(spec)[0].objects) != 1:
        raise ValueError("不替换共享网格或阵列")
    shape = next(m for m in result["meshes"] if m["id"] == item["mesh"])
    if shape["type"] == "lathe":
        r, y = np.array(shape["profile"], float).T
    elif shape["type"] == "mesh":
        x, y, z = np.array(shape["vertices"], float).T
        r = np.hypot(x, z)
        if max(abs(x.max() + x.min()), abs(z.max() + z.min())) > 0.08 * r.max():
            raise ValueError("自定义曲面缺乏明确回转轴")
    else:
        raise ValueError("无法确认敞口方向")
    h = float(np.ptp(y))
    radius = float(r.max())
    if h < 0.04 * radius or h > 2.5 * radius or radius <= 0:
        raise ValueError("截面高度与半径不合适")
    top = float(r[y >= y.max() - 0.06 * h].max())
    bottom = float(r[y <= y.min() + 0.06 * h].max())
    if min(top, bottom) > 0.5 * max(top, bottom) or max(top, bottom) < 0.94 * radius:
        raise ValueError("口沿不明确")
    base, lip = (y.min(), y.max()) if top > bottom else (y.max(), y.min())
    curve = [[radius * t, float(base + (lip - base) * t * t)] for t in np.linspace(0, 1, 13)]
    shape.clear()
    shape.update(
        id=item["mesh"], type="lathe", segments=32, profile=curve if top > bottom else curve[::-1]
    )
    return result


def _stitch(spec: Record, key: str, parent: str) -> Record:
    """仅在全场存在确定空带时沿其法线平移子层。保留层内刚性关系及阵列节距。"""
    scene, _ = prepare_rest(spec)
    shells = _parts(spec, {o.id for o in scene.objects})
    child, base = shells[key], shells[parent]
    delta = _closest(child, base, 4096)
    length = float(np.linalg.norm(delta))
    axis = int(np.argmax(abs(delta)))
    if (
        length <= 0
        or abs(delta[axis]) < 0.99999 * length
        or length > 0.22 * min(child.size, base.size)
    ):
        raise ValueError("间隙过大或偏离坐标轴")
    sign = 1 if delta[axis] > 0 else -1

    def interval(k: str) -> tuple[float, float]:
        p = shells[k]
        return (p.low[axis], p.high[axis]) if sign == 1 else (-p.high[axis], -p.low[axis])

    cut = interval(key)[1]
    group = {k for k in shells if interval(k)[1] <= cut}
    if parent in group or any(interval(k)[0] < cut + length - 1e-6 for k in shells.keys() - group):
        raise ValueError("没有完整空带")
    result = deepcopy(spec)
    for o in [*result["objects"], *result.get("arrays", [])]:
        name = o["id"]
        ids = [
            k
            for k in shells
            if k == name
            or k.startswith(name + ".radial.")
            or ("count" in o and k.startswith(name + "."))
        ]
        if any(k in group for k in ids):
            if not all(k in group for k in ids):
                raise ValueError("平移会拆分阵列")
            o["position"] = (np.array(o["position"]) + delta).tolist()
    return result


def refine_assembly(task: CreativeSession, lens: Lens, plan: Record, hero: Record) -> Record:
    """一次仅修改一处有设计依据的结构，几何和双视图复验均通过才采用。"""
    current = hero
    attempts: list[Record] = []
    first = semantic_report(plan, hero)
    report = first
    for item in first["issues"]:
        if (
            item["code"] not in {"gap", "basin"}
            or len(attempts) >= 6
            or item not in report["issues"]
            or hero.get("motions")
        ):
            continue
        step: Record = {"issue": item, "changed": False}
        attempts.append(step)
        try:
            proposal = (
                _restore_basin(current, item["id"])
                if item["code"] == "basin"
                else _stitch(current, item["id"], item["parent"])
            )
            if len(prepare_rest(proposal)[1].triangles) > 18500:
                raise ValueError("面数超限")
            measured = semantic_report(plan, proposal)

            def problems(data: Record) -> set[tuple[str, str, str]]:
                return {(r["code"], r["id"], r.get("parent", "")) for r in data["issues"]}

            if not problems(measured) < problems(report) or (
                item["code"],
                item["id"],
                item.get("parent", ""),
            ) in problems(measured):
                raise ValueError("目标未消除或出现新结构问题")
            a = inspect_form(current, plan, task.reference, lens.rect)
            b = inspect_form(proposal, plan, task.reference, lens.rect)
            if any(
                v["relative"] > u["relative"] + 0.0001
                for u, v in zip(a["joints"], b["joints"], strict=True)
            ):
                raise ValueError("其他连接间隙变大")
            if veto := guard_form(a, b):
                raise ValueError("、".join(veto))
        except ValueError as error:
            step["reason"] = str(error)[:140]
            continue
        current, report = proposal, measured
        step["changed"] = True
    task.save(
        "semantic-repair",
        {"before": first, "after": report, "changed": current is not hero, "attempts": attempts},
    )
    return current
