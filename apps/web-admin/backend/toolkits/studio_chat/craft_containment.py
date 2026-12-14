"""校验透明放样体内的独立薄壳。用内切圆近似逐段截面，保守估计露出量。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_inspection import guard_form, inspect_form
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest


def _offset(points: np.ndarray, path: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    starts = path[:-1, :3]
    length = path[1:, :3] - starts
    offsets = points[:, None, :] - starts
    t = np.clip(
        np.einsum("ijk,jk->ij", offsets, length) / np.maximum((length**2).sum(axis=1), 1e-9), 0, 1
    )
    errors = offsets - t[:, :, None] * length
    squared = np.sum(errors**2, axis=2)
    pick = (np.arange(len(points)), np.argmin(squared, axis=1))
    radii = np.min(path[:, 3:5], axis=1)
    radius = (radii[:-1] + np.diff(radii) * t)[pick]
    return errors[pick], np.sqrt(squared[pick]) / np.maximum(radius, 1e-7)


def _nest(spec: Record, child: str, parent: str) -> tuple[Record, Record]:
    scene, mesh = prepare_rest(spec)
    ids = {o.id: i for i, o in enumerate(scene.objects)}
    elements = {m["id"]: m for m in spec["meshes"]}
    objects = {o["id"]: o for o in spec["objects"]}
    if child not in objects or parent not in objects:
        return spec, {}
    outer = objects[parent]
    surface = elements[outer["mesh"]]
    if surface["type"] != "loft" or elements[objects[child]["mesh"]]["type"] != "patch":
        return spec, {}
    if any(o["id"].startswith(child + ".radial.") for o in spec["objects"]) or ".radial." in child:
        return spec, {}
    material = next(m for m in spec["materials"] if m["id"] == outer["material"])
    if material.get("opacity", 1) >= 1:
        return spec, {}
    section = np.array(surface["sections"], float)
    rot = _rotation(outer.get("rotation", [0.0, 0.0, 0.0]))
    scale = np.asarray(outer.get("scale", [1, 1, 1]))
    points = mesh.triangles[mesh.owner == ids[child]].reshape(-1, 3)
    xyz = (points - outer["position"]) @ rot / scale
    shift, ratio = _offset(xyz, section)
    seen = float((ratio > 1).mean())
    if seen < 0.15 or np.median(ratio) > 2.4:
        return spec, {}
    # 仅作统一刚性位移和等比缩放，不将网格投影到平面。两档余量均按真实顶点复核。
    center = xyz.mean(axis=0)
    destination = center - np.median(shift, axis=0)
    log: Record = {"child": child, "parent": parent, "outsideBefore": seen, "changed": False}
    for shrink in (1.0, 0.88, 0.74):
        for amount in (0.45, 0.72, 1.0):
            moved = center + amount * (destination - center)
            moved_ratio = _offset(moved + (xyz - center) * shrink, section)[1]
            if float((moved_ratio > 1).mean()) > 0.025:
                continue
            updated = deepcopy(spec)
            piece = next(o for o in updated["objects"] if o["id"] == child)
            offset = (np.asarray(piece["position"]) - outer["position"]) @ rot / scale
            piece["position"] = (
                ((offset - center) * shrink + moved) * scale @ rot.T + outer["position"]
            ).tolist()
            piece["scale"] = (np.array(piece.get("scale", [1, 1, 1])) * shrink).tolist()
            prepare_rest(updated)
            return updated, {
                **log,
                "outsideAfter": float((moved_ratio > 1).mean()),
                "changed": True,
                "scale": shrink,
            }
    return spec, log


def contain(task: CreativeSession, plan: Record, spec: Record, rect: list[float]) -> Record:
    """仅修复设计为内含、没有其他硬接触关系的薄壳，合并的父件必须有可核对映射。"""
    if not task.reference or not plan.get("identity"):
        return spec
    state = identity_report(plan, spec)
    names = {m["id"]: m for m in state["members"]}
    linked = {k for pair in state["pairs"] for k in pair}
    current = spec
    for part in plan["members"]:
        if part["joint"] != "inside":
            continue
        children = names[part["id"]]["instances"]
        parent = names[part["parent"]]
        roots = parent["instances"] or (
            [parent["containedIn"]] if parent.get("containedIn") else []
        )
        if len(children) != 1 or len(roots) != 1 or children[0] in linked:
            continue
        try:
            revised, evidence = _nest(current, children[0], roots[0])
            if not evidence:
                continue
            if revised is not current:
                before = inspect_form(current, plan, task.reference, rect)
                after = inspect_form(revised, plan, task.reference, rect)
                problems = guard_form(before, after)
                if before["silhouette"] and (
                    not after["silhouette"]
                    or after["silhouette"]["error"] > before["silhouette"]["error"] + 0.004
                ):
                    problems.append("内层回收损伤外轮廓")
                evidence.update(changed=not problems, blockers=problems)
                if not problems:
                    current = revised
        except ValueError as exc:
            evidence = {"child": children[0], "changed": False, "reason": str(exc)[:140]}
        task.save("interior-" + str(plan["members"].index(part)), evidence)
    return current
