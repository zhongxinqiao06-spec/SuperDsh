"""按冻结剖面修复连续放样和旋转曲面。先局部实切筛选，只有有效方案才复核整个装配。"""

from collections import Counter
from copy import deepcopy

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_section_curve import lathe_change, profile_change
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import Scene, _Lathe, _Loft
from toolkits.studio_chat.workspace import encode, sha


def _proposal(spec: Record, before: Record, *, initial: bool = False) -> tuple[Record, list[str]]:
    scene = Scene.model_validate(spec)
    members = {o.id: o for o in scene.objects}
    meshes = {m.id: m for m in scene.meshes if isinstance(m, (_Loft, _Lathe))}
    shared = Counter(o.mesh for o in scene.objects)
    changed = []
    patches: dict[str, Record] = {}
    remaining = 2 if initial else 18
    for row in before["forms"]:
        key = row["instance"]
        obj = members.get(key)
        if not obj or shared[obj.mesh] != 1 or obj.mesh not in meshes or obj.mesh in patches:
            continue
        if row["axis"]["kind"] != "long" or row["cavity"]["kind"] != "none":
            continue
        remaining -= 1
        if remaining < 0:
            break
        samples = [[s["position"], s["expected"]] for s in row["sections"]]
        mesh = meshes[obj.mesh]
        axis = row["axis"]["requested"]
        if isinstance(mesh, _Lathe):
            proposal = lathe_change(mesh, obj, axis, samples)
        else:
            proposal = profile_change(mesh, obj, axis, samples, row["target"], initial=initial)
        if proposal:
            patches[obj.mesh] = proposal
            changed.append(key)
    if not changed:
        return spec, []
    candidate = deepcopy(spec)
    for m in candidate["meshes"]:
        if m["id"] in patches:
            m.update(patches[m["id"]])
    return candidate, changed


def _focus(plan: Record, spec: Record, targets: Structure) -> Record:
    """按冻结身份筛选单件长轴，不猜测合件、阵列、孔道或仅能沿法向验收的薄壳。"""
    groups = {r["id"]: r["instances"] for r in identity_report(plan, spec)["members"]}
    counts = {r["id"]: r.get("count") or 1 for r in plan["members"]}
    return {
        "forms": [
            {
                "instance": groups[t.id][0],
                "target": t.size,
                "axis": {"requested": t.axis, "kind": t.kind},
                "cavity": {"kind": t.cavity},
                "sections": [{"position": u, "expected": w} for u, w in t.sections],
            }
            for t in targets.forms
            if len(groups.get(t.id, [])) == counts.get(t.id) == 1
            and t.kind == "long"
            and t.cavity == "none"
        ]
    }


def _error(report: Record) -> float:
    return sum((s["actual"] - s["expected"]) ** 2 for r in report["forms"] for s in r["sections"])


def _preserved(old: Record, new: Record) -> bool:
    """允许局部剖面偏差数值变化，禁止以其他部位恶化、遮掩接点或丢失实例来换取改善。"""
    if old["core"] != new["core"] or old["identity"] != new["identity"]:
        return False

    def blocked(report: Record) -> set[str]:
        # 比例错误正文中含动态读数，严格比较下面的实际违约量，不能把相同问题的改善当成新错。
        return {
            v.split("截面宽度偏差")[0].split(" 的宽高深相对设计为")[0] for v in report["issues"]
        }

    def excess(row: Record) -> float:
        values = row.get("sizeRatio", [1])
        low = max(min(values), 1e-9)
        return max(1.5, max(values), 1 / low, max(values) / low)

    def contacts(report: Record) -> set[tuple[str, str, str]]:
        return {
            (r["child"], r["parent"], r["end"])
            for r in report["joints"]["contacts"]
            if r["satisfied"]
        }

    if not blocked(new) <= blocked(old) or len(new["issues"]) > len(old["issues"]):
        return False
    if contacts(old) - contacts(new):
        return False
    if [r["instance"] for r in new["forms"]] != [r["instance"] for r in old["forms"]]:
        return False
    for a, b in zip(old["forms"], new["forms"], strict=True):
        if (
            len(a["sections"]) != len(b["sections"])
            or excess(b) > excess(a) + 1e-6
            or any(
                not min(x, 2 / 3) <= y <= max(x, 1.5)
                for x, y in zip(a.get("sizeRatio", []), b.get("sizeRatio", []), strict=True)
            )
            or _error({"forms": [b]}) > _error({"forms": [a]}) + 1e-8
        ):
            return False
    return _error(new) < _error(old) - 1e-8


def _fit(
    task: CreativeSession, spec: Record, plan: Record, targets: Structure, *, initial: bool
) -> Record:
    if not any(m.get("type") in ("loft", "lathe") for m in spec.get("meshes", [])):
        return spec
    evidence: Record = {"adopted": False, "initial": initial}
    selected = spec
    try:
        requested = _focus(plan, spec, targets)
        if not requested["forms"]:
            return spec
        trial, changed = _proposal(spec, requested, initial=initial)
        if not changed:
            return spec
        before = measure_core(spec, plan, targets)
        evidence.update(instances=changed, before=_error(before))
        after = measure_core(trial, plan, targets)
        evidence.update(after=_error(after), trial=sha(encode(trial)))
        if _preserved(before, after):
            selected = trial
            evidence["adopted"] = True
    except ValueError as error:
        evidence["reason"] = str(error)[:200]
    evidence["original"] = sha(encode(spec))
    task.save("section-original", spec)
    task.save("section-fit", evidence)
    return selected


def fit_initial_sections(
    task: CreativeSession, spec: Record, plan: Record, targets: Structure
) -> Record:
    """首稿最多预筛两个独立长轴曲面件，每件只试一个方案，不增加模型调用。"""
    return _fit(task, spec, plan, targets, initial=True)


def fit_sections(task: CreativeSession, spec: Record, plan: Record, targets: Structure) -> Record:
    """重做后比较原环修正、目标站补环。每件最多两个局部方案，整体验收仍只提交一次。"""
    return _fit(task, spec, plan, targets, initial=False)
