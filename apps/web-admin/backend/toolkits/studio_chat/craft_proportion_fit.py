"""重做时按实际包络反解局部三轴比例。保留装配支点并对整组重新验算。"""

from copy import deepcopy
from typing import Any

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_reference import contour_window
from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare_rest
from toolkits.studio_chat.workspace import encode, sha

type _Points = np.ndarray[Any, Any]


def _solve(vertices: _Points, rotation: _Points, desired: _Points) -> _Points:
    """旋转件世界包围盒的极值顶点随比例变化。每步更新支撑点，奇异时取最小范数修正。"""
    local = vertices @ rotation
    scale = np.ones(3)
    for _ in range(4):
        actual = (local * scale) @ rotation.T
        spans = np.ptp(actual, axis=0)
        if min(spans) < 1e-7:
            return np.ones(3)
        support = local[np.argmax(actual, axis=0)] - local[np.argmin(actual, axis=0)]
        jacobian = (support * rotation) / desired[:, None]
        delta = np.linalg.lstsq(jacobian, 1 - spans / desired, rcond=1e-4)[0]
        proposed = np.clip(scale + delta, 0.5, 2)
        prior = np.linalg.norm(spans / desired - 1)
        if (
            np.linalg.norm(np.ptp((local * proposed) @ rotation.T, axis=0) / desired - 1)
            >= prior - 1e-6
        ):
            break
        scale = proposed
    return scale


def _pivot(a: _Points, b: _Points) -> _Points:
    # 采样只用于估算铰点，最终接合仍然以完整的两组实际三角面复验。
    left = a[:: max(1, (len(a) + 255) // 256)]
    right = b[:: max(1, (len(b) + 255) // 256)]
    ids = np.argmin(np.sum((left[:, None] - right[None, :]) ** 2, axis=-1))
    i, j = divmod(int(ids), len(right))
    return (left[i] + right[j]) / 2


def _propose(spec: Record, before: Record, skip: set[str]) -> tuple[Record, list[str]]:
    scene, mesh = prepare_rest(spec)
    vertices = {
        obj.id: mesh.triangles[mesh.owner == i].reshape(-1, 3).astype(float)
        for i, obj in enumerate(scene.objects)
    }
    parents = {
        child: parent for row in before["identity"]["links"] for child, parent in row["instances"]
    }
    candidate = deepcopy(spec)
    items = {o["id"]: o for o in candidate["objects"]}
    transforms: dict[str, _Points] = {}
    changed = []
    for row in before["forms"]:
        key = row["instance"]
        ratios = row.get("sizeRatio")
        if (
            key not in items
            or key in skip
            or len(before["core"][row["id"]]) != 1
            or not ratios
            or min(ratios) <= 0
            or max(max(ratios), 1 / min(ratios), max(ratios) / min(ratios)) <= 1.5
        ):
            continue
        item = items[key]
        rot = _rotation(item.get("rotation", [0, 0, 0])).astype(float)
        desired = np.asarray(row["target"]) * before["scale"]
        factor = _solve(vertices[key] - item["position"], rot, desired)
        if np.allclose(factor, 1):
            continue
        item["scale"] = (np.asarray(item.get("scale", [1, 1, 1])) * factor).tolist()
        transforms[key] = (rot * factor) @ rot.T
        changed.append(key)
    if not changed:
        return spec, []
    # 按父件先行的顺序传播平移，避免子件随父件一起被压扁。未参与修订的零件只作刚移。
    offset: dict[str, _Points] = {}
    pending = list(items)
    while pending:
        ready = [k for k in pending if parents.get(k) not in pending]
        if not ready:
            raise ValueError("装配传递存在回路")
        for key in ready:
            pending.remove(key)
            parent = parents.get(key)
            own = transforms.get(key, np.eye(3))
            if (
                parent is not None
                and parent in items
                and (key in transforms or parent in transforms or parent in offset)
            ):
                pivot = _pivot(vertices[key], vertices[parent])
                shift = pivot @ (transforms.get(parent, np.eye(3)) - own) + offset.get(
                    parent, np.zeros(3)
                )
            elif key in transforms:
                v = vertices[key]
                shift = ((v.max(0) + v.min(0)) * 0.5) @ (np.eye(3) - own)
            else:
                continue
            offset[key] = shift
            items[key]["position"] = (np.asarray(items[key]["position"]) @ own + shift).tolist()
    return candidate, changed


def _regressions(old: Record, new: Record) -> set[str]:
    """比较每站超出公差的实际残差，避免把数值变化直接当成新的缺陷。"""
    rows = {r["instance"]: r for r in new["forms"]}
    failed = set()
    for a in old["forms"]:
        key = a["instance"]
        b = rows.get(key)
        if not b or len(a["sections"]) != len(b["sections"]):
            failed.add(key)
            continue
        if (b["axis"]["angle"] or 0) > max(30, a["axis"]["angle"] or 0) + 0.001:
            failed.add(key)
        for x, y in zip(a["sections"], b["sections"], strict=True):
            if (
                abs(y["actual"] - y["expected"])
                > max(0.23, abs(x["actual"] - x["expected"])) + 1e-5
            ):
                failed.add(key)
    return failed


def _protected(old: Record, new: Record) -> bool:
    if old["identity"] != new["identity"] or old["core"] != new["core"]:
        return False

    def other(report: Record) -> set[str]:
        return {
            s
            for s in report["issues"]
            if not any(
                m in s
                for m in ("的宽高深相对设计为", " · 截面宽度偏差", " · 扁面法向偏转", " · 长轴偏转")
            )
        }

    if (
        _regressions(old, new)
        or not other(new) <= other(old)
        or len(new["issues"]) >= len(old["issues"])
    ):
        return False

    def affected(report: Record) -> set[str]:
        return {v.split(" 的宽高深")[0] for v in report["issues"] if "的宽高深相对设计为" in v}

    if not affected(new) < affected(old):
        return False
    # 任何原已成立的机械接点和分叉承重证据均不得被其他尺寸上的收益抵消。
    for key in ("semantic", "joints", "load"):
        if not set(map(encode, new[key]["issues"])) <= set(map(encode, old[key]["issues"])):
            return False
    return True


def fit_proportions(
    task: CreativeSession, rect: list[float], spec: Record, plan: Record, targets: Structure
) -> Record:
    """尝试整组反解，若部分恶化最多再排除一次。新稿必须消除比例问题且不损害其他证据。"""
    if spec.get("motions"):
        return spec
    note: Record = {"adopted": False, "original": sha(encode(spec))}
    selected = spec
    try:
        before = measure_core(spec, plan, targets)
        trial, changed = _propose(spec, before, set())
        if not changed:
            return spec
        after = measure_core(trial, plan, targets)
        skip = _regressions(before, after).intersection(changed)
        if skip and skip != set(changed):
            note["excluded"] = sorted(skip)
            trial, changed = _propose(spec, before, skip)
            after = measure_core(trial, plan, targets)
        note.update(instances=changed, trial=sha(encode(trial)), before=len(before["issues"]))
        note["after"] = len(after["issues"])
        safe = _protected(before, after)
        if not safe:
            note["reason"] = "尺寸问题未减少或产生其他几何退步"
        if safe and task.reference:
            rect = contour_window(task.reference, rect)
            original = silhouette(task.reference, rect, spec)
            updated = silhouette(task.reference, rect, trial)
            if original:
                safe = bool(updated and updated["error"] <= original["error"])
                if not safe:
                    note["reason"] = "参考剪影恶化或无法确认"
                note.update(referenceBefore=original["error"], referenceAfter=updated.get("error"))
        if safe:
            selected = trial
            note["adopted"] = True
    except (ValueError, np.linalg.LinAlgError) as error:
        note["reason"] = str(error)[:200]
    task.save("proportion-original", spec)
    task.save("proportion-fit", note)
    return selected
