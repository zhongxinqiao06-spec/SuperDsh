"""从明确的双侧分叉描述生成两件候选。只有方向无歧义的末端薄片可以拆开。"""

import re

from toolkits.studio_chat.craft_plan_checks import plan_issues
from toolkits.studio_chat.craft_plan_repair import DesignEdit, apply_design_edit
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record


def _coordinate(form: FormTarget) -> int | None:
    nonzero = [i for i, v in enumerate(form.axis) if v != 0]
    return nonzero[0] if len(nonzero) == 1 else None


def _transverse(
    items: dict[str, Record], forms: dict[str, FormTarget], parent: str, normal: int
) -> int | None:
    # 沿有实接触的装配链查最近的长轴，与法向正交时才有唯一的侧向坐标。
    visited: set[str] = set()
    while parent in items and parent not in visited:
        visited.add(parent)
        if parent in forms:
            main = forms[parent]
            along = _coordinate(main)
            if main.kind != "long" or along is None or along == normal:
                return None
            if main.size[along] <= 1.5 * max(s for j, s in enumerate(main.size) if j != along):
                return None
            return 3 - along - normal
        if items[parent].get("joint") != "touch":
            return None
        parent = items[parent]["parent"]
    return None


def _split(plan: Record, targets: Structure, key: str) -> DesignEdit | None:
    items = {m["id"]: m for m in plan["members"]}
    forms = {f.id: f for f in targets.forms}
    if key not in forms or len(items) >= 26 or len(forms) >= 18 or len(targets.branches) >= 12:
        return None
    item = items[key]
    parent = item.get("parent")
    if (
        item.get("joint") != "touch"
        or parent is None
        or parent not in items
        or item.get("profile") != "sheet"
        or (item.get("count") or 1) != 1
        or (items[parent].get("count") or 1) != 1
        or item["faces"] < 8
    ):
        return None
    if not re.search(r"对称|镜像|左右两侧|两侧展开", item["shape"]) or re.search(
        r"不对称|非对称|不等|一长一短", item["shape"]
    ):
        return None
    if any(m.get("parent") == key for m in items.values()) or any(
        key in {j["child"], j["parent"], j.get("via")} for j in plan.get("joints", [])
    ):
        return None
    if any(key in {b.root, *b.arms} or parent == b.root for b in targets.branches) or any(
        key in {s.load, *s.bases} for s in targets.supports
    ):
        return None
    form = forms[key]
    normal = _coordinate(form)
    if form.kind != "normal" or form.cavity != "none" or normal is None:
        return None
    side = _transverse(items, forms, parent, normal)
    if side is None:
        return None
    size = form.size.copy()
    size[side] *= 0.5
    if size[side] < 1.5 * size[normal]:
        return None
    new_id = key[:31] + "_pair"
    if new_id in items:
        return None
    total = item["faces"]
    parts = []
    shapes = []
    for name, sign, faces in ((key, "负", total // 2), (new_id, "正", total - total // 2)):
        axis = "XYZ"[side]
        # 原件是两侧合计的包络，保持法向厚度和轴向跨度。上下游仍必须分别验证新枝。
        instruction = (
            f"仅制作成对结构的{axis}{sign}向一侧，自 {parent} 同根向外展开。"
            "两侧分别用独立控制点，根部接触，远端分离。原组描述适用于整对，单件尺寸按 forms。"
        )
        parts.append(
            {**item, "id": name, "faces": faces, "shape": (instruction + item["shape"])[:230]}
        )
        shapes.append({**form.model_dump(), "id": name, "size": size})
    return DesignEdit.model_validate(
        {
            "members": parts,
            "forms": shapes,
            "branches": [
                *[b.model_dump() for b in targets.branches],
                {"root": parent, "arms": [key, new_id], "count": 2, "opposedAxis": "xyz"[side]},
            ],
        }
    )


def propose_forks(
    plan: Record, targets: Structure, claims: list[Record]
) -> tuple[Record, Structure, list[Record]]:
    """只接受消除原矛盾且不增加其他静态问题的候选。其语义仍必须经独立审核。"""
    changes = []
    for claim in claims:
        key = claim["id"]
        if claim["kind"] != "fork" or not key or claim["count"] != 2:
            continue
        before = plan_issues(plan, targets, claims)
        if not any(r["id"] == key and r["code"] == "missing_fork" for r in before):
            continue
        try:
            edit = _split(plan, targets, key)
            if not edit:
                continue
            candidate, shape = apply_design_edit(plan, targets, edit)
            remaining = plan_issues(candidate, shape, claims)
        except ValueError:
            continue
        if len(remaining) >= len(before) or any(row not in before for row in remaining):
            continue
        changes.append(
            {
                "source": key,
                "proposed": shape.branches[-1].model_dump(),
                "members": [m.model_dump() for m in edit.members],
            }
        )
        plan, targets = candidate, shape
    return plan, targets, changes
