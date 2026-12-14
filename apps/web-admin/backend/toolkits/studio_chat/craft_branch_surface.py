"""将经设计批准的共根连续体编译为受约束的局部曲面，验收失败原样退回。"""

from itertools import product

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_joint_probe import joint_regressions
from toolkits.studio_chat.craft_seam_fusion import _members, _summary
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


def _forks(spec: Record, plan: Record, targets: Structure) -> list[Record]:
    targets.bind(plan)
    scene = Scene.model_validate(spec)
    ids = _members(spec, plan)
    meshes = {m.id: m for m in scene.meshes}
    objects = {o.id: o for o in scene.objects}
    result: list[Record] = []
    for branch in targets.branches:
        if not branch.fused:
            continue
        names = [ids.get(k, "") for k in (branch.root, *branch.arms)]
        options = []
        for name in names:
            obj = objects.get(name)
            if not obj or not isinstance(mesh := meshes[obj.mesh], _Loft):
                raise ValueError(f"{branch.root} 的根与各枝须能逐一定位到独立实心放样")
            # 同一只读网格允许多次实例化，各自按实际姿态选端。近似定位后由真实端环复核。
            ends = []
            for side, node, rounded in (
                ("start", mesh.sections[0], mesh.roundStart),
                ("end", mesh.sections[-1], mesh.roundEnd),
            ):
                if not rounded and min(node[3:]) > 0:
                    center = (
                        _rotation(obj.rotation) @ (np.array(node[:3]) * obj.scale) + obj.position
                    )
                    ends.append((side, center, min(node[3:]) * min(obj.scale)))
            options.append(ends)
        matches = []
        for choice in product(*options):
            points = np.stack([p for _, p, _ in choice])
            radius = min(r for _, _, r in choice)
            if np.linalg.norm(points - points.mean(axis=0), axis=1).max() <= 0.1 * radius:
                matches.append([{"id": k, "end": c[0]} for k, c in zip(names, choice, strict=True)])
        if len(matches) != 1:
            raise ValueError(f"{branch.root} 未找到唯一同心的非收尖共根端，请共同对齐各端")
        result.append({"ports": matches[0]})
    return result


def preview_forks(spec: Record, plan: Record, targets: Structure) -> Record:
    """只构造粗模的待验端口，不写入正式装配或签发融合成功的收据。"""
    return {**spec, "forks": _forks(spec, plan, targets)}


def missing_branch_surfaces(spec: Record, plan: Record, targets: Structure) -> list[str]:
    """核对声明和实际端口一一对应。普通共根、独立件或未授权端口不能获得隐式融合。"""
    if not spec.get("forks") and not any(b.fused for b in targets.branches):
        return []
    try:
        expected = _forks(spec, plan, targets)
    except ValueError as exc:
        return [str(exc)[:200]]
    if spec.get("forks", []) == expected:
        return []
    return ["共根连续体融合与设计不符，请核对实心放样端点、展开方向、直段长度和各枝截面"]


def _guard(old: Record, new: Record, targets: Structure) -> None:
    for branch, row in zip(targets.branches, new["load"]["branches"], strict=True):
        if branch.fused and (
            row["issues"]
            or not row.get("junction", {}).get("verified")
            or not row["junction"].get("fused")
        ):
            raise ValueError(f"{branch.root} 融合后未通过共根、实测共享边与分枝方向核验")
    if (
        old["identity"] != new["identity"]
        or old["core"] != new["core"]
        or not set(new["issues"]) <= set(old["issues"])
        or joint_regressions(old["joints"], new["joints"])
        or [r["instance"] for r in old["forms"]] != [r["instance"] for r in new["forms"]]
    ):
        raise ValueError("分叉融合导致身份、形态或接点退步")
    for a, b in zip(old["forms"], new["forms"], strict=True):
        # 各支在分水岭处重新分配小片表面。限制每个轴相对目标尺寸的误差增量，
        # 不允许整体跨度掩盖薄轴膨胀，也不允许牺牲某一个截面来降低平均误差。
        desired = np.asarray(a["target"]) * old["scale"]
        if np.any(
            np.abs(b["size"] - desired) > np.abs(a["size"] - desired) + 0.08 * desired
        ) or len(a["sections"]) != len(b["sections"]):
            raise ValueError(f"{a['id']} 分叉融合导致尺寸变化过大")
        for u, v in zip(a["sections"], b["sections"], strict=True):
            if abs(v["actual"] - v["expected"]) > abs(u["actual"] - u["expected"]) + 0.08:
                raise ValueError(f"{a['id']} 分叉融合导致截面误差增加过多")


@geometry_cache()
def fuse_branches(
    task: CreativeSession,
    spec: Record,
    plan: Record,
    targets: Structure,
    *,
    diagnostics: list[str] | None = None,
) -> Record:
    """所有授权分叉作为一笔候选原子验收。失败保留原件和原因，由主体闸门决定是否退回设计。"""
    if spec.get("forks") or not any(b.fused for b in targets.branches):
        return spec
    evidence: Record = {"adopted": False, "original": sha(encode(spec))}
    result = spec
    try:
        forks = _forks(spec, plan, targets)
        evidence["forks"] = forks
        candidate = {**spec, "forks": forks}
        before = prepare_rest(spec)[1]
        after = prepare_rest(candidate)[1]
        old, new = measure_core(spec, plan, targets), measure_core(candidate, plan, targets)
        evidence.update(
            before={**_summary(old), "faces": len(before.owner)},
            after={**_summary(new), "faces": len(after.owner)},
        )
        _guard(old, new, targets)
        evidence.update(adopted=True, trial=sha(encode(candidate)))
        result = candidate
    except ValueError as exc:
        evidence["reason"] = str(exc)[:200]
        if diagnostics is not None:
            diagnostics.append(evidence["reason"])
    task.save("branch-surface", evidence)
    return result
