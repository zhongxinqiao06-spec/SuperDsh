"""从已审装配和旧式定位稿提取无歧义的安装面。没有明确接点时保留模型原稿。"""

from toolkits.studio_chat.art_projection import Piece, Projection
from toolkits.studio_chat.craft_plan import Blueprint, validated_plan
from toolkits.studio_chat.craft_targets import Structure, seat_depth
from toolkits.studio_chat.creative_session import Record


def normalize_supports(plan: Record, targets: Structure) -> tuple[Record, list[Record]]:
    """无方向的等轴体由底面承接，不能要求其提供路径的起止截面。保留支承和接触复测。"""
    loads = {b.load: b.bases[0] for b in targets.supports if len(b.bases) == 1}
    if not loads:
        return plan, []
    forms = {f.id: f for f in targets.forms}
    members = {m["id"]: m for m in plan["members"]}
    changes = []
    joints = []
    for e in plan["joints"]:
        child = e["child"]
        f = forms.get(child)
        m = members[child]
        if (
            f
            and f.kind == "free"
            and f.cavity == "none"
            and len(set(f.size)) == 1
            and m.get("profile") == "volume"
            and m.get("joint") == "touch"
            and (m.get("count") or 1) == 1
            and not m.get("continuous")
            and loads.get(child) == e["parent"] == m.get("parent")
            and not e.get("via")
            and e["end"] in ("start", "end")
            and sum(j["child"] == child for j in plan["joints"]) == 1
        ):
            changes.append(
                {"child": child, "parent": e["parent"], "before": e["end"], "after": "body"}
            )
            e = {**e, "end": "body"}
        joints.append(e)
    if not changes:
        return plan, []
    return validated_plan({**plan, "joints": joints}), changes


def _measure(
    shaft: list[float],
    heads: list[list[float]],
    j: int,
    sign: int,
    ends: dict[str, str],
    depths: list[float],
) -> Record:
    centers = [
        sign * side * ((shaft[j] + head[j]) / 2 - depth)
        for head, side, depth in zip(heads, (-1, 1), depths, strict=True)
    ]
    return {
        "端件中心": dict(zip((ends["start"], ends["end"]), centers, strict=True)),
        "中心距": abs(centers[1] - centers[0]),
        "外包络全长": shaft[j] + sum(h[j] for h in heads) - sum(depths),
        "两端间净距": shaft[j] - sum(depths),
    }


def axial_layout(plan: Record, targets: Structure) -> Record:
    """为独立审查与修订提供可复算的双端尺寸，不对材质、端部造型或审核结果作推断。"""
    forms = {f.id: f for f in targets.forms}
    rows = []
    for member in plan["members"]:
        key = member["id"]
        if key not in forms or member.get("profile") != "rod" or forms[key].kind != "long":
            continue
        links = [e for e in plan.get("joints", []) if e["child"] == key]
        ends = {e["end"]: e["parent"] for e in links if not e.get("via") and e["parent"] in forms}
        axis = [i for i, v in enumerate(forms[key].axis) if v]
        if (
            len(axis) != 1
            or len(links) != 2
            or set(ends) != {"start", "end"}
            or len(set(ends.values())) != 2
        ):
            continue
        j = axis[0]
        shaft = forms[key].size
        heads = [forms[ends[which]].size for which in ("start", "end")]
        sign = 1 if forms[key].axis[j] > 0 else -1

        row: Record = {
            "轴件": key,
            "正向世界坐标轴": "xyz"[j],
            "轴件中心": 0,
            "外接面相切": _measure(shaft, heads, j, sign, ends, [0.0, 0.0]),
        }
        try:
            depths = [seat_depth(shaft, h, j) for h in heads]
        except ValueError:
            depths = []
        if depths and max(depths) < shaft[j] / 2:
            row["仅在直圆柱与椭球同轴嵌合时"] = {
                **_measure(shaft, heads, j, sign, ends, depths),
                "起末端嵌入深度": depths,
            }
        if fit := member.get("endFit"):
            which = "外接面相切" if fit == "face" else "仅在直圆柱与椭球同轴嵌合时"
            if which in row:
                row = {
                    "轴件": key,
                    "端面安装": fit,
                    "世界轴": "xyz"[j],
                    "轴件中心": 0,
                    "按装配约束实际执行，取代原绝对位置估计": row[which],
                }
        rows.append(row)
    return (
        {"按以上尺寸推导的同轴装配选项，按实际端面形状核对，局部嵌合用touch": rows} if rows else {}
    )


def _edges(plan: Blueprint, targets: Structure, parts: dict[str, Piece]) -> dict[str, Record]:
    forms = {f.id: f for f in targets.forms}
    pairs = {frozenset((e.child, e.parent)) for e in plan.joints}
    if any(e.via or e.end == "auto" for e in plan.joints) or len(pairs) != len(plan.joints):
        return {}
    if any(
        m.count not in (None, 1)
        or m.joint not in {"free", "touch"}
        or (m.parent and frozenset((m.id, m.parent)) not in pairs)
        for m in plan.members
    ):
        return {}
    mounts: dict[str, Record] = {}
    # 只从明示的承托与本体接点推断向上。圆弧支面或多脚同时承重需显式指定。
    for rel in targets.supports:
        if len(rel.bases) != 1 or rel.load in mounts or parts[rel.bases[0]].kind != "box":
            return {}
        if not any(
            e.child == rel.load and e.parent == rel.bases[0] and e.end == "body"
            for e in plan.joints
        ):
            return {}
        mounts[rel.load] = dict(parent=rel.bases[0], side="y+")
    # 成对的直轴端点有明确的正负方向。固定中间件，将两端依次装到对应端面。
    for e in plan.joints:
        if e.end == "body":
            continue
        f = forms[e.child]
        if e.parent in mounts or f.kind != "long" or parts[e.child].kind not in {"box", "cylinder"}:
            return {}
        ends = [s.end for s in plan.joints if s.child == e.child]
        if sorted(ends) != ["end", "start"]:
            return {}
        j = next(i for i, v in enumerate(f.axis) if v)
        positive = (e.end == "end") == (f.axis[j] > 0)
        mounts[e.parent] = dict(parent=e.child, side="xyz"[j] + ("+" if positive else "-"))
        if parts[e.child].kind == "cylinder" and parts[e.parent].kind == "sphere":
            mounts[e.parent]["seat"] = True
    if len(mounts) != len(plan.joints) or len(mounts) != len(parts) - 1:
        return {}
    for key in mounts:
        seen = set()
        while key in mounts:
            if key in seen:
                return {}
            seen.add(key)
            key = mounts[key]["parent"]
    return mounts


def infer_mounts(
    rows: list[Record], targets: Structure, plan: Record, plane: Projection
) -> list[Record]:
    """只升级单组、等比例、无旋转歧义的旧稿，不跨越空腔、分支、阵列或嵌套关系。"""
    if targets.branches or len(rows) < 2 or len(rows) != len(targets.forms):
        return []
    if any(
        not isinstance(r, dict) or r.get("kind") not in ("sphere", "box", "cylinder") for r in rows
    ):
        return []
    try:
        design = Blueprint.model_validate(plan)
        parts = {p.id: p for p in map(Piece.model_validate, rows)}
    except ValueError:
        return []
    forms = {f.id: f for f in targets.forms}
    if (
        len(parts) != len(rows)
        or parts.keys() != forms.keys()
        or parts.keys() != {m.id for m in design.members}
    ):
        return []
    coords: dict[str, list[float]] = {}
    for key, p in parts.items():
        f = forms[key]
        if f.cavity != "none" or sum(v != 0 for v in f.axis) != 1 or p.count != 1:
            return []
        if p.kind != "cylinder" and p.rotation and any(p.rotation):
            return []
        if p.kind == "box" and p.segments is not None:
            return []
        assert p.size and p.at
        x, y, z = p.at
        if z >= plane.focal:
            return []
        scale = 1 - z / plane.focal
        actual = [v * scale for v in p.size]
        if p.kind == "cylinder":
            j = next(i for i, v in enumerate(f.axis) if v)
            actual[1], actual[j] = actual[j], actual[1]
        if any(abs(a - b) > 1e-5 * b for a, b in zip(actual, f.size, strict=True)):
            return []
        coords[key] = (plane.axes @ [(x - 600) * scale, (350 - y) * scale, -z]).tolist()
    links = _edges(design, targets, parts)
    if not links:
        return []
    result = []
    for key, p in parts.items():
        item: Record = dict(id=key, kind="param", shape=p.kind, material=p.material)
        if p.segments is not None:
            item["segments"] = p.segments
        if edge := links.get(key):
            parent = edge["parent"]
            axis = "xyz".index(edge["side"][0])
            offset = [
                0.0
                if i == axis
                else 2 * (coords[key][i] - coords[parent][i]) / forms[parent].size[i]
                for i in range(3)
            ]
            if max(map(abs, offset)) >= 1 or (
                parts[parent].kind != "box" and max(map(abs, offset)) > 1e-6
            ):
                return []
            if edge.get("seat"):
                # 只吸收投影逆变换舍入产生的微量离轴误差，不自动拉直有明确偏置的构造。
                if max(map(abs, offset)) > 1e-6:
                    return []
                offset = [0.0, 0.0, 0.0]
            item["mount"] = [{**edge, "offset": offset}]
        else:
            item["at"] = p.at
        result.append(item)
    return result
