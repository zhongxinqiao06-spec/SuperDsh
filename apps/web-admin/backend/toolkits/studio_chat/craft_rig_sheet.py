"""薄片的面法向负责验形，面内弦向只供骨架展开。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record

type _Vec = NDArray[np.float64]


def _unit(value: object) -> _Vec:
    if (
        not isinstance(value, list)
        or len(value) != 3
        or any(type(v) not in (float, int) or not -1e7 <= v <= 1e7 for v in value)
    ):
        raise ValueError("chord 须为三个有限坐标")
    raw = np.asarray(value, float)
    if np.linalg.norm(raw) < 1e-8:
        raise ValueError("chord 不得为零向量")
    return raw / np.linalg.norm(raw)


def _orient(n: _Vec, size: _Vec, chord: object, side: tuple[int, int] | None, hint: _Vec) -> _Vec:
    if chord is not None:
        u = _unit(chord)
        if abs(u @ n) > 1e-4:
            raise ValueError("薄片 chord 必须垂直于原设计 normal 法向")
        if side and u[side[0]] * side[1] <= 1e-5:
            raise ValueError("薄片 chord 未按 opposedAxis 负、正顺序展开")
        basis = u
    elif side:
        basis = np.eye(3)[side[0]] * side[1]
    else:
        # 在切平面内取包络长轴的主方向。中心偏移仅用于选择符号，不让法向泄漏到弦线。
        plane = np.eye(3) - np.outer(n, n)
        _, vectors = np.linalg.eigh(plane @ np.diag(size**2) @ plane)
        basis = vectors[:, -1]
        if basis @ hint < 0:
            basis = -basis
    projected = basis - n * (basis @ n)
    if np.linalg.norm(projected) < 1e-5:
        raise ValueError("分叉展开轴与薄片法向重合，无法形成有向薄片")
    return projected / np.linalg.norm(projected)


def _fit(size: _Vec, u: _Vec, n: _Vec) -> _Vec:
    # 直放样各轴包络为弦长投影与椭圆支撑直径之和。以给定世界尺寸归一，
    # 用三元阻尼最小二乘反算长度和截面，退化姿态时不伪造零厚薄片。
    v = np.cross(n, u)
    frame = np.abs(np.stack((u, v, n), axis=1)) / size[:, None]
    limits = 1 / frame.max(axis=0)
    dims = 1 / np.linalg.norm(frame, axis=0)
    for _ in range(8):
        span = frame * dims
        width = np.linalg.norm(span[:, 1:], axis=1)
        jac = frame.copy()
        jac[:, 1:] *= span[:, 1:] / np.maximum(width[:, None], 1e-10)
        residual = 1 - span[:, 0] - width
        # 相对步长约束，避免一条无法匹配的世界边压垮其余两个方向。
        derivative = jac * limits
        step = np.linalg.solve(
            derivative.T @ derivative + np.eye(3) * 1e-4, derivative.T @ residual
        )
        candidate = np.clip(dims + limits * step, dims / 2, limits)
        if candidate[2] > min(candidate[:2]):
            break
        dims = candidate
    if dims[2] > min(dims[:2]) * (1 + 1e-6):
        raise ValueError("薄片法向与包络不相容，法向厚度超过切面跨度")
    return dims


def sheet_axes(plan: Record, targets: Structure, anchors: Record) -> Structure:
    """返回只用于求解的结构副本。成功时原子消费 chord，在锚点表给出弦长及截面半径。"""
    original = {m["id"]: m for m in plan["members"]}
    result = targets.model_copy(deep=True)
    directed = {
        k: ("xyz".index(b.opposedAxis), 2 * i - 1)
        for b in targets.branches
        if b.opposedAxis
        for i, k in enumerate(b.arms)
    }
    updated = {}
    for f in result.forms:
        k = f.id
        if k not in anchors:
            continue
        row = dict(anchors[k])
        chord = row.pop("chord", None)
        m = original[k]
        if f.kind != "normal" or f.cavity != "none" or m.get("profile") != "sheet":
            if chord is not None:
                raise ValueError(f"{k} 非实心薄片，不能指定 chord")
            continue
        try:
            normal = _unit(f.axis)
            size = np.asarray(f.size, float)
            parent = anchors.get(m.get("parent"), {})
            hint = np.asarray(row["center"], float) - parent.get("center", row["center"])
            axis = _orient(normal, size, chord, directed.get(k), hint)
            intrinsic = row.pop("intrinsic", None)
            dimensions = np.array(intrinsic) if intrinsic is not None else _fit(size, axis, normal)
        except ValueError as e:
            raise ValueError(f"{k} {e}") from e
        f.kind = "long"
        f.axis = axis.tolist()
        row.setdefault("radius", (dimensions[1:] / 2).tolist())
        row["length"] = float(dimensions[0])
        updated[k] = row
    anchors.update(updated)
    return result


def separate_chords(
    targets: Structure,
    solved: Structure,
    anchors: Record,
    originals: Record,
) -> list[Record]:
    """只处理两个面内伸展的共根片。出现远端穿插时，在原法向各自的切面内等角外展。"""
    forms = {f.id: f for f in targets.forms}
    axes = {f.id: f for f in solved.forms}
    records = []
    for branch in targets.branches:
        keys = branch.arms
        if not branch.fused or len(keys) != 2 or not branch.opposedAxis:
            continue
        if any(
            k not in anchors
            or forms[k].kind != "normal"
            or axes[k].kind != "long"
            or {"start", "end", "radius"} & originals[k].keys()
            for k in keys
        ):
            continue
        u = np.stack([_unit(axes[k].axis) for k in keys])
        normal = np.stack([_unit(forms[k].axis) for k in keys])
        direction = u[0] - u[1]
        if np.linalg.norm(direction) < 1e-5:
            continue
        direction /= np.linalg.norm(direction)
        radii = np.array([anchors[k]["radius"] for k in keys])
        length = np.array([anchors[k]["length"] for k in keys])
        tangent = np.cross(normal, u)
        reach = np.hypot((normal @ direction) * radii[:, 1], (tangent @ direction) * radii[:, 0])
        # 两个末端的椭圆在分离轴上已有净空时保留原稿。近根相交由焊口处理。
        if np.sum(reach) <= float((length[0] * u[0] - length[1] * u[1]) @ direction):
            continue
        tangent *= np.sign((tangent @ direction) * np.array([1, -1]))[:, None]
        if np.min(np.linalg.norm(tangent, axis=1)) < 0.99:
            continue
        coord = "xyz".index(branch.opposedAxis)
        for degrees in range(2, 73, 2):
            angle = np.radians(degrees)
            candidate = u * np.cos(angle) + tangent * np.sin(angle)
            if candidate[0, coord] >= -1e-5 or candidate[1, coord] <= 1e-5:
                continue
            separation = float(np.arccos(np.clip(candidate[0] @ candidate[1], -1, 1)))
            if separation < 0.15 / 0.43:
                continue
            try:
                dims = np.stack(
                    [
                        _fit(np.array(forms[k].size), candidate[i], normal[i])
                        for i, k in enumerate(keys)
                    ]
                )
            except ValueError:
                continue
            # 必须在近端四分之一长度内退出枝间交叠，且不能靠压扁原截面或缩短弦来腾空间。
            balance = dims / np.column_stack((length, 2 * radii))
            if np.any((balance < 2 / 3) | (balance > 1.5)):
                continue
            if np.any(dims[:, 1] * 0.5 > 0.25 * dims[:, 0] * np.tan(separation / 2) * 0.9):
                continue
            spans = abs(candidate) * dims[:, :1] + np.hypot(
                np.cross(normal, candidate) * dims[:, 1:2], normal * dims[:, 2:]
            )
            if np.max(abs(spans / np.array([forms[k].size for k in keys]) - 1)) > 0.1:
                continue
            for i, k in enumerate(keys):
                axes[k].axis = candidate[i].tolist()
                anchors[k].update(radius=(dims[i, 1:] / 2).tolist(), length=float(dims[i, 0]))
                records.append(
                    dict(
                        id=k,
                        before=u[i].tolist(),
                        chord=axes[k].axis,
                        angle=degrees,
                        reason="末端截面相交，保持法向在切面内外展",
                    )
                )
            break
    return records
