"""冻结设计在实际装配体上的测量。只使用三角形、实例身份和设计要求。"""

from statistics import median

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_joint_probe import joint_report
from toolkits.studio_chat.craft_load_probe import probe_load
from toolkits.studio_chat.craft_section_probe import probe_shape
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.craft_shell_fit import shell_report
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _proportions(rows: list[Record]) -> tuple[float, list[str]]:
    # 允许相机和构图产生一次全局等比缩放。各设计件一票，阵列不能靠重复数支配拟合。
    votes: dict[str, list[float]] = {}
    for row in rows:
        observed, desired = row["size"], row["target"]
        votes.setdefault(row["id"], []).append(max(observed) / max(desired))
    if not votes:
        return 0.0, ["没有可用的核心件比例证据"]
    scale = median(median(v) for v in votes.values())
    if scale < 1e-9:
        return 0.0, ["主体跨度退化"]
    issues = []
    for row in rows:
        observed, desired = row["size"], row["target"]
        ratios = [a / (b * scale) for a, b in zip(observed, desired, strict=True)]
        row["sizeRatio"] = [round(v, 4) for v in ratios]
        # 空间包络并非工程公差。限制相对主尺度和三边相互比例，避免整体缩小掩盖单件变形。
        if min(ratios) < 1 / 1.5 or max(ratios) > 1.5 or max(ratios) > 1.5 * min(ratios):
            issues.append(
                f"{row['instance']} 的宽高深相对设计为 {row['sizeRatio']}，请按统一单位重算三边"
            )
    return scale, issues


def measure_core(spec: Record, plan: Record, targets: Structure) -> Record:
    """复验各实例而非设计原型。对径向副本先消除公转，再复用首件的有向切片。"""
    targets.bind(plan)
    if "identity" in plan:
        # 缺失的冻结记录不能按相同名称重新推断，否则删除身份表可能令缺件复活。
        stored = {m["id"] for m in plan["identity"]}
        missing = [
            {"id": m["id"], "status": "removed", "instances": []}
            for m in plan["members"]
            if m["id"] not in stored
        ]
        if missing:
            plan = {**plan, "identity": [*plan["identity"], *missing]}
    identity = identity_report(plan, spec)
    groups = {m["id"]: m["instances"] for m in identity["members"]}
    core = {f.id: groups.get(f.id, []) for f in targets.forms}
    scene, mesh = prepare_rest(spec)
    objects = {o.id: (i, o) for i, o in enumerate(scene.objects)}
    members = {m["id"]: m for m in plan["members"]}
    issues = []
    rows = []
    claimed: set[str] = set()
    for form in targets.forms:
        key = form.id
        ids = core[key]
        if not ids or any(k not in objects for k in ids):
            issues.append(f"{key} 缺少独立的核心实例")
            continue
        if len(set(ids)) != len(ids) or claimed.intersection(ids):
            issues.append(f"{key} 的核心实例身份重复")
            continue
        claimed.update(ids)
        expected = members[key].get("count") or 1
        if len(ids) != expected:
            issues.append(f"{key} 核心件数量应为 {expected}，实有 {len(ids)}")
        first = objects[ids[0]][1]
        for instance in ids:
            i, obj = objects[instance]
            faces = mesh.triangles[mesh.owner == i].astype(float)
            if instance.startswith(first.id + ".radial.") and obj.mesh == first.mesh:
                faces = (
                    (faces - np.asarray(obj.position))
                    @ _rotation(obj.rotation)
                    @ _rotation(first.rotation).T
                )
            try:
                details = probe_shape(faces, form.axis, form.kind, form.sections, form.cavity)
            except ValueError as error:
                issues.append(f"{instance} 无法测量 · {str(error)[:120]}")
                continue
            issues.extend(f"{instance} · {msg}" for msg in details["issues"])
            rows.append(
                {
                    "id": key,
                    "instance": instance,
                    "target": form.size,
                    "size": np.ptp(faces.reshape(-1, 3), axis=0).tolist(),
                    **details,
                }
            )
    scale, errors = _proportions(rows)
    issues.extend(errors)
    contract = targets.model_dump()
    load = probe_load(spec, groups, contract["branches"], contract["supports"])
    issues.extend(load["issues"])
    articulation: Record = {}
    if plan.get("chains"):
        from toolkits.studio_chat.craft_articulation import chain_report

        articulation = chain_report(spec, plan, targets)
        issues.extend(articulation["issues"])
    shell = {}
    if any(f.cavity == "open" for f in targets.forms):
        shell = shell_report(spec, plan, targets)
        issues.extend(shell["issues"])
    # 复用原有的形态、穿插与接点证据，不把推断接点当成模型明示的物理约束。
    semantic = semantic_report(plan, spec)
    contacts = joint_report(plan, spec)
    relevant = claimed | set(core)
    for item in semantic["issues"]:
        if item["blocking"] or item["id"] in relevant:
            issues.append(f"{item['id']} · {item['reason']}")
    for item in contacts["issues"]:
        if item.get("source") == "plan" and (item["id"] in relevant or item["parent"] in relevant):
            issues.append(f"{item['id']} {item['end']} → {item['parent']} · {item['reason']}")
    return {
        "core": core,
        "forms": rows,
        "scale": scale,
        "load": load,
        "semantic": semantic,
        "joints": contacts,
        "identity": identity,
        **({"articulation": articulation} if articulation else {}),
        **({"shell": shell} if shell else {}),
        "issues": list(dict.fromkeys(issues)),
    }
