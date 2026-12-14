"""对不相容的薄片轴生成可复验的面内投影候选，保留原始草案和锁定端点。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.craft_rig_sheet import _fit, _unit
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record

type _Vec = NDArray[np.float64]


def _tangent(normal: _Vec, axis: _Vec) -> _Vec:
    tangent = axis - normal * float(axis @ normal)
    if np.linalg.norm(tangent) < 1e-5:
        raise ValueError("薄片 chord 必须垂直于法向，无法推断平行向量的面内朝向")
    return tangent / np.linalg.norm(tangent)


def _compatible(axis: _Vec, normal: _Vec, size: _Vec) -> bool:
    try:
        dims = _fit(size, axis, normal)
    except ValueError:
        return False
    width = np.hypot(np.cross(normal, axis) * dims[1], normal * dims[2])
    span = np.abs(axis) * dims[0] + width
    return bool(np.max(abs(span / size - 1)) <= 0.1)


def project_chords(targets: Structure, anchors: Record) -> list[Record]:
    """只修订候选结构和锚点副本，记录偏离的法向、原展开意图与更正方向。"""
    forms = {f.id: f for f in targets.forms}
    changes: list[Record] = []
    locked = {k for k, row in anchors.items() if {"start", "end", "radius"} & row.keys()}
    # 未指定弦向的共根薄片也必须执行反插检测。展开轴与母轴重合时，
    # 先把隐含弦向显式化，以独立厚度与主轴的切面确定两个末端。
    for branch in targets.branches:
        if not branch.fused or not branch.opposedAxis or len(branch.arms) != 2:
            continue
        old = "xyz".index(branch.opposedAxis)
        if abs(_unit(forms[branch.root].axis)[old]) < 0.95:
            continue
        for index, key in enumerate(branch.arms):
            if key not in anchors or key in locked or forms[key].kind != "normal":
                continue
            form = forms[key]
            row = anchors[key]
            if "chord" not in row:
                row["chord"] = (np.eye(3)[old] * (index * 2 - 1)).tolist()
            n = _unit(form.axis)
            size = np.array(form.size)
            smallest = int(np.argmin(size))
            if smallest == old or np.sort(size)[1] <= 1.5 * size[smallest]:
                continue
            basis = np.cross(np.eye(3)[old], np.eye(3)[smallest])
            if (
                abs(n @ basis) < 0.99
                and _compatible(_tangent(n, basis), n, size)
                and abs(n[smallest]) >= 0.95
            ):
                continue
            normal = np.eye(3)[smallest] * np.copysign(1.0, n[smallest])
            changes.append(
                dict(
                    sheet=key,
                    normal=normal.tolist(),
                    before=form.axis,
                    reason="反插共根法向无可用横截面",
                )
            )
            form.axis = normal.tolist()
    sheets = {
        k
        for k, row in anchors.items()
        if "chord" in row and k not in locked and forms[k].kind == "normal"
    }
    projections = {}
    for k in sorted(sheets):
        f = forms[k]
        n = _unit(f.axis)
        chord = _unit(anchors[k]["chord"])
        projected = _tangent(n, chord)
        dims = np.array(f.size)
        shortest = int(np.argmin(dims))
        if (
            not _compatible(projected, n, dims)
            and np.sort(dims)[1] > 1.5 * dims[shortest]
            and abs(chord[shortest]) < 0.98
        ):
            # 倾斜的法向若在任何弦向都不能容纳包络，按独立厚度轴再次试算。
            possible = any(
                abs(n[j]) < 0.95 and _compatible(_tangent(n, a), n, dims)
                for j, a in enumerate(np.eye(3))
            )
            if not possible:
                normal = np.eye(3)[shortest] * np.copysign(1.0, n[shortest])
                projected = _tangent(normal, chord)
                changes.append(
                    dict(
                        sheet=k,
                        normal=normal.tolist(),
                        before=f.axis,
                        reason="倾斜厚度与世界包络冲突",
                    )
                )
                f.axis = normal.tolist()
        projections[k] = projected
    switched: set[str] = set()
    for branch in targets.branches:
        if (
            not branch.fused
            or not branch.opposedAxis
            or len(branch.arms) != 2
            or not set(branch.arms) <= sheets
        ):
            continue
        parent = _unit(forms[branch.root].axis)
        old = "xyz".index(branch.opposedAxis)
        if abs(parent[old]) < 0.95 or min(projections[k] @ parent for k in branch.arms) > -0.5:
            continue
        # 原指定轴与母件主轴重合且至少一片回插，按共同切面和包络选择双方可用的横向。
        options = []
        for j, basis in enumerate(np.eye(3)):
            if j == old:
                continue
            proposal = {}
            for index, k in enumerate(branch.arms):
                normal = _unit(forms[k].axis)
                size = np.array(forms[k].size)
                if abs(normal[j]) > 0.95:
                    break
                axis = _tangent(normal, basis * (index * 2 - 1))
                if axis @ parent < -0.2 or not _compatible(axis, normal, size):
                    break
                proposal[k] = axis
            if len(proposal) == 2:
                score = min(forms[k].size[j] * abs(proposal[k][j]) for k in branch.arms)
                options.append((score, j, proposal))
        if not options:
            raise ValueError(f"{branch.root} 分叉展开轴沿主轴回插，缺乏可用的面内横向")
        _, chosen, proposal = max(options, key=lambda item: item[0])
        before = branch.opposedAxis
        branch.opposedAxis = ("x", "y", "z")[chosen]
        changes.append(
            dict(
                root=branch.root,
                before=before,
                opposedAxis=branch.opposedAxis,
                reason="原展开方向沿母件主轴回插",
            )
        )
        projections.update(proposal)
        switched.update(branch.arms)
    directed = {
        k: ("xyz".index(b.opposedAxis), 2 * i - 1)
        for b in targets.branches
        if b.opposedAxis
        for i, k in enumerate(b.arms)
    }
    for k in sorted(projections):
        axis = projections[k]
        if "intrinsic" in anchors[k]:
            continue
        original = _unit(anchors[k]["chord"])
        normal = _unit(forms[k].axis)
        size = np.array(forms[k].size)
        if not _compatible(axis, normal, size):
            # 逆算欠定时优先检验与原有方向偏转最少的三条世界轴投影。
            choices = []
            for j, basis in enumerate(np.eye(3)):
                if abs(normal[j]) > 0.95:
                    continue
                choice = _tangent(normal, basis)
                if choice @ axis < 0:
                    choice = -choice
                if k in directed and choice[directed[k][0]] * directed[k][1] <= 1e-5:
                    continue
                if _compatible(choice, normal, size):
                    choices.append(choice)
            if not choices:
                raise ValueError(f"{k} 薄片包络与法向不兼容，请重新指定 normal 与弦向")
            axis = max(choices, key=lambda v: float(v @ axis))
        if np.linalg.norm(axis - original) > 1e-5:
            anchors[k]["chord"] = axis.tolist()
            changes.append(
                dict(
                    id=k,
                    before=original.tolist(),
                    chord=axis.tolist(),
                    reason="消除反插" if k in switched else "按切平面和世界包络重算弦向",
                )
            )
    return changes
