"""将设计师的逐件面数目标编译为真实可复算的网格密度。装配身份、材料和骨架不参与简化。"""

from collections import Counter
from copy import deepcopy

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.craft_joint_probe import joint_report
from toolkits.studio_chat.craft_lathe import profile_levels
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import (
    Mesh,
    Scene,
    _Box,
    _build,
    _Custom,
    _Loft,
    _Tube,
    prepare_rest,
)

_LIMIT = 18500
_PRIORITY = {"core": 0, "support": 1, "detail": 2}


def _assign(plan: Record, spec: Record) -> dict[str, tuple[str, str, int]]:
    """把设计总量分到实际展开的每个实例。别名或拆分都只可领到一次配额。"""
    intents = {m["id"]: m for m in plan.get("members", []) if m.get("tier") and m.get("faces")}
    result = {}
    for row in identity_report(plan, spec)["members"]:
        member = intents.get(row["id"])
        kids = row["instances"]
        if not member or not kids:
            continue
        per = max(1, round(member["faces"] / len(kids)))
        for key in kids:
            result[key] = (member["id"], member["tier"], per)
    return result


def _separate(spec: Record, allocations: dict[str, tuple[str, str, int]]) -> None:
    """不同设计件共用曲面模板时分离可调网格。整条阵列保留同一模板，绝不展开改写。"""
    templates = {m["id"]: m for m in spec["meshes"]}
    shared: dict[str, dict[tuple[str, int], str]] = {}
    for o in [*spec["objects"], *spec.get("arrays", [])]:
        mesh = o["mesh"]
        if templates[mesh]["type"] in {"box", "mesh"}:
            continue
        instance = o["id"] + (".0.0" if "count" in o else "")
        _, tier, faces = allocations.get(instance, ("", "", 0))
        key = (tier, faces)
        resolved = shared.setdefault(mesh, {})
        if key not in resolved:
            if not resolved:
                resolved[key] = mesh
            elif len(templates) >= 44:
                raise ValueError("模板上限不足以隔离不同设计件的面数配额")
            else:
                private = next(f"budget.{i}" for i in range(50) if f"budget.{i}" not in templates)
                template = {**templates[mesh], "id": private}
                templates[private] = template
                spec["meshes"].append(template)
                resolved[key] = private
        o["mesh"] = resolved[key]


def _levels(mesh: Mesh, original: int) -> list[tuple[int, Record]]:
    """枚举合法的离散网格，球极点、端盖、厚度包边和圆头使用编译器相同的计数规则。"""
    choices: list[tuple[int, Record]] = [(original, {})]
    if isinstance(mesh, _Box | _Custom):
        return choices
    # 开放端口的两件可能共享环边，单侧再采样会破坏已验证的逐点对应。
    if mesh.type == "loft" and not mesh.caps:
        return choices
    if mesh.type == "patch":
        for t in range(3, 25):
            choices.append((4 * t * t + 8 * t if mesh.thickness else 2 * t * t, {"steps": t}))
    elif isinstance(mesh, _Tube | _Loft):
        rounded = mesh.type == "loft" and (mesh.roundStart or mesh.roundEnd)
        start = max(mesh.steps, 4) if rounded else mesh.steps
        sections = len(mesh.sections if mesh.type == "loft" else mesh.path)
        if mesh.type == "loft":
            sections += int(mesh.roundStart and min(mesh.sections[0][3:]) > 0)
            sections += int(mesh.roundEnd and min(mesh.sections[-1][3:]) > 0)
        for t in range(4 if rounded else 1, 13):
            # 线性二点管增加纵向切片并不增加曲率。
            if mesh.type == "tube" and sections == 2 and t > 1:
                continue
            width = original // mesh.segments + 2 * (sections - 1) * (t - start)
            for n in range(6, 49):
                if width > 0:
                    choices.append((width * n, {"segments": n, "steps": t}))
    else:
        for n in range(8, 65):
            if mesh.type in {"sphere", "torus"}:
                count = 2 * n * (n // 2 - int(mesh.type == "sphere"))
            else:
                count = n * (original // mesh.segments)
            choices.append((count, {"segments": n}))
    return choices


def _distance(mesh: Mesh, level: tuple[int, Record], target: int, old: int) -> float:
    faces, fields = level
    # 面数相近时，优先保持截面和长度方向的采样比例。
    penalty = 0.0
    if set(fields) == {"steps", "segments"} and isinstance(mesh, _Loft | _Tube):
        ratio = fields["segments"] / fields["steps"]
        previous = mesh.segments / mesh.steps
        penalty = 0.08 * abs(ratio - previous) / (ratio + previous)
    return abs(faces - target) / max(1, target) + penalty + (0.00001 if faces != old else 0)


def _nested(mesh: Mesh, fields: Record) -> bool:
    """优先保留原有经线、断面和极点。整数倍采样仍需对真实接点重新测量。"""
    if not fields:
        return True
    if mesh.type == "patch":
        return int(fields["steps"]) % mesh.steps == 0
    if isinstance(mesh, _Tube | _Loft):
        steps = mesh.steps
        if mesh.type == "loft" and (mesh.roundStart or mesh.roundEnd):
            steps = max(steps, 4)
        return int(fields["steps"]) % steps == 0 and int(fields["segments"]) % mesh.segments == 0
    if isinstance(mesh, _Box | _Custom):
        return False
    n = int(fields["segments"])
    if mesh.type in {"sphere", "torus"} and (n // 2) % (mesh.segments // 2):
        return False
    return n % mesh.segments == 0


def allocate(plan: Record, spec: Record, *, nested: bool = False) -> Record:
    """先保留各件可行下限，再按核心、支撑、细节逐层分配。每一层内部按模型要求的缺口比例共享。"""
    assigned = _assign(plan, spec)
    if not assigned or spec.get("motions"):
        return spec
    result = deepcopy(spec)
    _separate(result, assigned)
    parsed = Scene.model_validate(result)
    n = Counter(o.mesh for o in parsed.objects)
    candidates = {m["id"]: m for m in result["meshes"]}
    tasks = []
    spare = _LIMIT
    for mesh in parsed.meshes:
        if not n[mesh.id]:
            continue
        cost = len(_build(mesh)[0])
        bids = [assigned[o.id] for o in parsed.objects if o.mesh == mesh.id and o.id in assigned]
        tier = min((_PRIORITY[v[1]] for v in bids), default=3)
        requested = max((r[2] for r in bids), default=cost)
        if tier == 0:
            requested = max(cost, requested)
        levels = _levels(mesh, cost) if bids else [(cost, {})]
        # 仅加密圆周无法改善纵向折线。核心曲面需求超过原剖面的上限时，才引入保形纵向插值。
        if mesh.type == "lathe" and tier == 0 and requested > max(c for c, _ in levels):
            for profile in profile_levels(mesh.profile):
                strips = cost // mesh.segments + 2 * (len(profile) - len(mesh.profile))
                levels.extend(
                    (n * strips, {"segments": n, "profile": profile})
                    for n in range(mesh.segments, 65)
                )
        if nested:
            levels = [(c, f) for c, f in levels if _nested(mesh, f)]
        floor = min(cost, max(min(c for c, _ in levels), int(cost * (1.0 if tier == 0 else 0.4))))
        levels = [s for s in levels if s[0] >= floor]
        first = min(c for c, _ in levels)
        last = max(c for c, _ in levels)
        demand = max(0, min(requested, last) - first) * n[mesh.id]
        spare -= first * n[mesh.id]
        tasks.append((tier, mesh, cost, levels, first, demand))
    for tier in range(4):
        batch = [t for t in tasks if t[0] == tier]
        pending = sum(t[-1] for t in batch)
        for _, mesh, old, ladder, base, need in sorted(batch, key=lambda t: t[-1], reverse=True):
            quota = min(need, max(0, spare) * need // max(pending, 1))
            target = base + quota // n[mesh.id]
            available = [s for s in ladder if (s[0] - base) * n[mesh.id] <= spare]
            if not available:
                raise ValueError("已超出主体可分配的三角面总量")
            selected = min(available, key=lambda s: _distance(mesh, s, target, old))
            candidates[mesh.id].update(selected[1])
            spare -= (selected[0] - base) * n[mesh.id]
            pending -= need
    if len(prepare_rest(result)[1].triangles) > _LIMIT:
        raise ValueError("实例展开复核超出面数预算")
    return result


def inventory(plan: Record, spec: Record) -> Record:
    """逐设计件记录三角面总量。缺失件保持零面，未映射对象另计。"""
    parsed, geo = prepare_rest(spec)
    mapping = _assign(plan, spec)
    by_design: Counter[str] = Counter()
    counts = Counter(geo.owner.tolist())
    totals: Counter[str] = Counter()
    for i, o in enumerate(parsed.objects):
        name, tier, _ = mapping.get(o.id, ("", "unbound", 0))
        by_design[name] += counts[i]
        totals[tier] += counts[i]
    return {
        "total": len(geo.triangles),
        "byTier": dict(totals),
        "members": [
            {
                "id": m["id"],
                "tier": m.get("tier"),
                "requested": m.get("faces"),
                "actual": by_design[m["id"]],
            }
            for m in plan.get("members", [])
        ],
    }


def refine_budget(task: CreativeSession, lens: Lens, plan: Record, spec: Record) -> Record:
    """仅提交不破坏可靠轮廓、已接合部件和双视角可见性的网格调整。"""
    before = inventory(plan, spec)
    blocks: list[str] = []
    result = spec
    trials: list[Record] = []
    a: Record = {}
    original: set[tuple[str, str, str]] = set()

    def verified(s: Record) -> set[tuple[str, str, str]]:
        return {
            (r["child"], r["parent"], r["end"])
            for r in joint_report(plan, s)["contacts"]
            if r["satisfied"]
        }

    core = [m for m in plan.get("members", []) if m.get("tier") == "core"]
    leading = max(core, key=lambda m: m.get("faces") or 0, default=None)
    for mode in ("all", "core", "nested", "largest"):
        blocks = []
        try:
            # 若简化支撑件导致丢失接点，保留原支撑件，只分配核心件需要的增量。
            focused = {
                **plan,
                "members": [
                    m
                    if m.get("tier") == "core" and (mode != "largest" or m is leading)
                    else {**m, "faces": None}
                    for m in plan.get("members", [])
                ],
            }
            candidate = allocate(
                plan if mode == "all" else focused, spec, nested=mode in {"nested", "largest"}
            )
            if candidate == spec:
                if trials:
                    blocks = trials[-1]["blockers"]
                break
            if not a:
                a = inspect_form(spec, plan, task.reference, lens.rect)
                original = verified(spec)
            b = inspect_form(candidate, plan, task.reference, lens.rect)
            blocks = guard_form(a, b)
            if any(
                i["relative"] <= 0.005 < j["relative"]
                for i, j in zip(a["joints"], b["joints"], strict=True)
            ) or (original and original - verified(candidate)):
                blocks.append("面数调整后失去原接点")
        except ValueError as error:
            blocks.append(str(error)[:210])
        trials.append({"mode": mode, "blockers": blocks})
        if not blocks:
            result = candidate
            break
    task.save(
        "face-budget",
        {
            "limit": _LIMIT,
            "trials": trials,
            "before": before,
            "after": inventory(plan, result),
            "changed": result is not spec,
            "blockers": blocks,
        },
    )
    return result
