"""成人基础网格的语义姿态、层级前向运动学和双四元数蒙皮。仅使用 CC0 骨架数据。

坐标轴为人物左、上、前。参考 libigl 的 forward_kinematics.cpp、dqs.cpp 与 Kavan 等
的近似双四元数混合方法。这里独立构建人体解剖坐标系，在 NumPy 中按稀疏权重批处理。
"""

from collections.abc import Callable, Mapping
from functools import lru_cache
from math import atan2, cos, degrees, hypot, radians, sin

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.humanmake_grasp import finger_frames, fingertips

type _Array = NDArray[np.float64]
type _Rig = Mapping[str, object]


class SidePose(Contract):
    """单侧关节角度，度数相对自然垂直方向，左右同义。省略时手臂留出身体外侧间隙。"""

    raiseSide: float = Field(default=9, ge=0, le=175)
    forward: float = Field(default=0, ge=-55, le=160)
    elbow: float = Field(default=7, ge=0, le=155)
    swivel: float = Field(default=0, ge=-150, le=150)
    palm: float = Field(default=0, ge=-150, le=150)
    wrist: float = Field(default=0, ge=-70, le=70)
    pinch: float = Field(default=0, ge=0, le=1)
    hip: float = Field(default=0, ge=-40, le=130)
    spread: float = Field(default=0, ge=-15, le=70)
    knee: float = Field(default=0, ge=0, le=155)
    ankle: float = Field(default=0, ge=-50, le=50)


class Pose(Contract):
    """正值依次代表前倾、向本人左侧倾斜、左转、低头、向左看。无按题意选择的姿势。"""

    bend: float = Field(default=0, ge=-25, le=90)
    lean: float = Field(default=0, ge=-35, le=35)
    turn: float = Field(default=0, ge=-65, le=65)
    nod: float = Field(default=0, ge=-50, le=60)
    look: float = Field(default=0, ge=-85, le=85)
    left: SidePose = Field(default_factory=SidePose)
    right: SidePose = Field(default_factory=SidePose)


def _rotation(axis: int, angle: float) -> _Array:
    out = np.eye(3)
    a, b = (axis + 1) % 3, (axis + 2) % 3
    c, s = cos(radians(angle)), sin(radians(angle))
    out[a, a] = out[b, b] = c
    out[a, b], out[b, a] = -s, s
    return out


def _unit(v: _Array) -> _Array:
    n = float(np.linalg.norm(v))
    if n < 1e-8:
        raise ValueError("人体骨段长度退化或无法确定屈曲平面")
    return v / n


def _basis(direction: _Array, front: _Array) -> _Array:
    # 把默认网格中弯曲的骨段还原至局部下垂方向，消除默认姿态对角度参数的偏差。
    y = -_unit(direction)
    x = _unit(np.cross(y, front))
    return np.stack([x, y, np.cross(x, y)])


@lru_cache(maxsize=32)
def _arm_calibration(upper_key: bytes, lower_key: bytes) -> tuple[_Array, _Array]:
    # 绑定骨架在同一批 IK 扰动中不变，缓存小矩阵，不保留网格、姿态或角色身份。
    upper, lower = np.frombuffer(upper_key), np.frombuffer(lower_key)
    hinge = _unit(np.cross(upper, lower))
    return _basis(upper, np.cross(hinge, upper)), _basis(lower, np.cross(hinge, lower))


@lru_cache(maxsize=32)
def _leg_calibration(key: bytes) -> _Array:
    return _basis(np.frombuffer(key), np.array([0.0, 0.0, 1.0]))


def _orientations(heads: dict[str, _Array], pose: Pose) -> dict[str, _Array]:
    goals = {}
    # 胸廓和颈椎逐段吸收转角，保留骨长及各个脊椎关节的位置约束。
    for n in range(5, 0, -1):
        k = (6 - n) / 5
        # 屈身的前段来自髋部折叠，余量分布给各腰背节段，避免误把整个角度都压到颈椎附近。
        chest = (
            _rotation(2, -pose.lean * k)
            @ _rotation(1, pose.turn * k)
            @ _rotation(0, pose.bend * (0.48 + 0.52 * k))
        )
        goals[f"spine0{n}"] = chest
    for n in range(1, 4):
        goals[f"neck0{n}"] = (
            chest @ _rotation(1, pose.look * n / 3) @ _rotation(0, pose.nod * n / 3)
        )
    for suffix, sign, side in ((".L", 1, pose.left), (".R", -1, pose.right)):
        # 肩带随抬举上旋。上臂目标使用胸部坐标，防止重复叠加锁骨贡献。
        lift = min(38.0, max(0.0, hypot(side.raiseSide, side.forward) - 35.0) * 0.28)
        goals["clavicle" + suffix] = chest @ _rotation(2, sign * lift)
        shoulder, elbow, wrist, knuckle = [
            heads[k + suffix] for k in ("upperarm01", "lowerarm01", "wrist", "finger3-1")
        ]
        upper, lower = elbow - shoulder, wrist - elbow
        upper_rest, lower_rest = _arm_calibration(upper.tobytes(), lower.tobytes())
        # 旋臂以肘的屈曲平面为准。左右仅在外展和旋转时变号，屈伸均沿同一方向。
        arm = (
            chest
            @ _rotation(2, sign * side.raiseSide)
            @ _rotation(0, -side.forward)
            @ _rotation(1, -sign * side.swivel)
        )
        forearm = arm @ _rotation(0, -side.elbow)
        for i in (1, 2):
            goals[f"upperarm0{i}" + suffix] = arm @ upper_rest
            goals[f"lowerarm0{i}" + suffix] = (
                forearm @ _rotation(1, sign * side.palm * (i - 0.5) / 2) @ lower_rest
            )
        hand = lower_rest @ (knuckle - wrist)
        natural = degrees(atan2(hand[0], -hand[1]))
        goals["wrist" + suffix] = (
            forearm
            @ _rotation(1, sign * side.palm)
            @ _rotation(2, -natural - sign * side.wrist)
            @ lower_rest
        )
        hip, knee, ankle = [heads[k + suffix] for k in ("upperleg01", "lowerleg01", "foot")]
        # 骨盆与脊柱分别沿根节点展开，屈身不会牵动双脚产生不受控的漂移。
        thigh = _rotation(2, sign * side.spread) @ _rotation(0, -side.hip)
        shin = thigh @ _rotation(0, side.knee)
        for i in (1, 2):
            goals[f"upperleg0{i}" + suffix] = thigh @ _leg_calibration((knee - hip).tobytes())
            goals[f"lowerleg0{i}" + suffix] = shin @ _leg_calibration((ankle - knee).tobytes())
        # 踝内外翻优先抵消小幅外展，避免双脚仅以边缘接地。
        roll = _rotation(2, -sign * min(18.0, side.spread))
        goals["foot" + suffix] = roll @ shin @ _rotation(0, -side.ankle)
    return goals


def _bones(rig: _Rig) -> tuple[list[str], NDArray[np.int64], _Array, _Array]:
    raw = np.asarray(rig["names"])
    parents = np.asarray(rig["parents"])
    heads = np.asarray(rig["bone_heads"], float)
    tails = np.asarray(rig["bone_tails"], float)
    if raw.ndim != 1 or raw.dtype.kind != "U" or not 1 <= len(raw) <= 1024:
        raise ValueError("骨架缺少有效名称表")
    names = raw.tolist()
    n = len(names)
    if (
        len(set(names)) != n
        or parents.shape != (n,)
        or parents.dtype.kind != "i"
        or parents[0] != -1
        or np.any(parents[1:] < 0)
        or np.any(parents >= np.arange(n))
    ):
        raise ValueError("骨架须按单根、父件在前排列且不可重复")
    if (
        heads.shape != (n, 3)
        or tails.shape != (n, 3)
        or not np.isfinite(heads).all()
        or not np.isfinite(tails).all()
    ):
        raise ValueError("人体关节坐标无效")
    return names, parents.astype(np.int64), heads, tails


def pose_probe(rig: _Rig) -> Callable[[Pose], dict[str, _Array]]:
    """只求支撑测点与掌指根节点的父链。指腹在腕部局部空间固定，微分时不必重复蒙皮。"""
    names, parents, heads, _ = _bones(rig)
    starts = dict(zip(names, heads, strict=True))
    wanted = {"head"}
    for suffix in (".L", ".R"):
        wanted.update(k + suffix for k in ("foot", "finger2-1", "finger3-1", "finger5-1"))
    for i in range(len(names) - 1, 0, -1):
        if names[i] in wanted:
            wanted.add(names[parents[i]])
    chain = [
        (k, names[parents[i]] if i else "", heads[i]) for i, k in enumerate(names) if k in wanted
    ]

    def probe(pose: Pose) -> dict[str, _Array]:
        rotations = _orientations(starts, pose)
        frames: dict[str, _Array] = {}
        base = np.eye(4)
        for name, parent_key, head in chain:
            parent = frames.get(parent_key, base)
            rotation = rotations.get(name, parent[:3, :3])
            frame = base.copy()
            frame[:3, :3] = rotation
            frame[:3, 3] = parent[:3, 3] + (parent[:3, :3] - rotation) @ head
            frames[name] = frame
        return frames

    return probe


def pose_frames(rig: _Rig, pose: Pose) -> dict[str, _Array]:
    """返回每个原始骨名对应的 4×4 矩阵，按列向量把绑定姿态的世界坐标映射到目标姿态。"""
    names, parents, heads, tails = _bones(rig)
    try:
        starts = dict(zip(names, heads, strict=True))
        ends = dict(zip(names, tails, strict=True))
        goals = _orientations(starts, pose)
        for suffix, side in ((".L", pose.left), (".R", pose.right)):
            goals.update(finger_frames(starts, ends, suffix, side.pinch, goals["wrist" + suffix]))
    except KeyError as exc:
        raise ValueError(f"人体骨架缺少 {exc.args[0]}") from None
    if goals.keys() - set(names):
        raise ValueError("人体骨架未包含全部活动骨段")
    frames = np.tile(np.eye(4), (len(names), 1, 1))
    for i, name in enumerate(names):
        # 已在世界坐标求得各骨轴的目标朝向，平移由父骨端点传递。
        parent = frames[parents[i]] if i else np.eye(4)
        rotation = goals.get(name, parent[:3, :3])
        frames[i, :3, :3] = rotation
        frames[i, :3, 3] = parent[:3, 3] + (parent[:3, :3] - rotation) @ heads[i]
    return dict(zip(names, frames, strict=True))


def _quaternions(matrices: _Array) -> tuple[_Array, _Array]:
    # 由对称 4×4 矩阵的最大特征向量恢复旋转四元数。180° 附近无需除以很小的实部。
    r = matrices[:, :3, :3]
    qmat = np.empty_like(matrices)
    tr = np.trace(r, axis1=1, axis2=2)
    qmat[:, 0, 0] = tr
    qmat[:, 1:, 1:] = r + r.swapaxes(1, 2) - tr[:, None, None] * np.eye(3)
    qmat[:, 1:, 0] = qmat[:, 0, 1:] = (r - r.swapaxes(1, 2))[:, [2, 0, 1], [1, 2, 0]]
    real = np.linalg.eigh(qmat)[1][:, :, -1]
    v = real[:, 1:]
    t = matrices[:, :3, 3]
    dual = 0.5 * np.column_stack((-np.sum(t * v, axis=1), real[:, :1] * t + np.cross(t, v)))
    return real, dual


def _skin(vertices: _Array, ids: _Array, weights: _Array, matrices: _Array) -> _Array:
    if vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all():
        raise ValueError("人体蒙皮需要有限三维顶点")
    if (
        ids.dtype.kind not in "iu"
        or ids.ndim != 2
        or ids.shape[0] != len(vertices)
        or ids.shape != weights.shape
        or not 1 <= ids.shape[1] <= 64
        or np.any(ids < 0)
        or np.any(ids >= len(matrices))
    ):
        raise ValueError("人体顶点与蒙皮骨索引不匹配")
    if (
        not np.isfinite(weights).all()
        or np.any(weights < 0)
        or not np.allclose(weights.sum(axis=1), 1, atol=1e-5)
    ):
        raise ValueError("每个顶点的蒙皮权重必须非负且归一")
    real, dual = _quaternions(matrices)
    rotations = real[ids]
    # 围绕每顶点最大权重骨骼选择同半球表示，实部和对偶部同步变号，不依赖稀疏列顺序。
    refs = real[ids[np.arange(len(ids)), weights.argmax(axis=1)]]
    signed = np.where(np.einsum("nik,nk->ni", rotations, refs) < 0, -weights, weights)
    q = np.einsum("nik,ni->nk", rotations, signed)
    norm = np.linalg.norm(q, axis=1, keepdims=True)
    if np.any(norm < 1e-10):
        raise ValueError("人体蒙皮旋转退化")
    q /= norm
    d = np.einsum("nik,ni->nk", dual[ids], signed) / norm
    v = q[:, 1:]
    rotated = vertices + 2 * np.cross(v, np.cross(v, vertices) + q[:, :1] * vertices)
    return rotated + 2 * (q[:, :1] * d[:, 1:] - d[:, :1] * v + np.cross(v, d[:, 1:]))


def _strain_limit(vertices: _Array, posed: _Array, faces: _Array, weights: _Array) -> _Array:
    """仅投影过度伸缩的混合顶点。保持单骨实物、原有拓扑和骨骼锚点不变。"""
    if (
        faces.ndim != 2
        or faces.shape[1] != 3
        or faces.dtype.kind not in "iu"
        or np.any(faces < 0)
        or np.any(faces >= len(vertices))
    ):
        raise ValueError("人体蒙皮的三角面索引无效")
    # 边重复一次时两端加权次数也同步增加，不需要在每帧排序去重。
    i, j = faces.ravel(), faces[:, [1, 2, 0]].ravel()

    def squares(points: _Array) -> _Array:
        diff = points[i] - points[j]
        return np.einsum("ij,ij->i", diff, diff)

    reference = squares(vertices)
    if np.any(reference <= 1e-16):
        raise ValueError("人体绑定网格含零长边")
    ratios = squares(posed) / reference
    active = (ratios < 0.35**2) | (ratios > 2**2)
    if not np.any(active):
        return posed
    # 仅复验受影响顶点所在的边，冻结邻域外边界，避免误差向远处传播。
    mobile = np.zeros(len(vertices))
    zone = np.unique(np.concatenate((i[active], j[active])))
    mobile[zone] = np.maximum(0.0, 1 - weights[zone].max(axis=1))
    keep = (mobile[i] + mobile[j]) > 1e-10
    i, j, reference = i[keep], j[keep], reference[keep]
    if not len(i):
        return posed
    work = posed.copy()
    best = posed
    best_loss = float("inf")
    for _ in range(10):
        lens = np.sqrt(squares(work) / reference)
        error = lens - np.clip(lens, 0.35, 2.0)
        loss = float(error @ error)
        if loss >= best_loss:
            break
        best_loss = loss
        best = work.copy()
        mask = abs(error) > 1e-5
        if not np.any(mask):
            break
        a, b = i[mask], j[mask]
        delta = (work[b] - work[a]) * (
            error[mask] / np.maximum(lens[mask], 1e-12) / (mobile[a] + mobile[b])
        )[:, None]
        moves = np.zeros_like(work)
        np.add.at(moves, a, delta)
        np.add.at(moves, b, -delta)
        degree = np.bincount(np.concatenate((a, b)), minlength=len(work))
        work[zone] += moves[zone] * (mobile[zone] / np.maximum(degree[zone], 1))[:, None]
    # 若修正把任一未退化面翻转，退回原始蒙皮。保守检查不替代全身自相交验收。
    affected = faces[(mobile[faces] > 0).any(axis=1)]

    def normals(points: _Array) -> _Array:
        a, b, c = (points[affected[:, i]] for i in range(3))
        return np.cross(b - a, c - a)

    before = normals(posed)
    for _ in range(5):
        if np.all(np.einsum("ij,ij->i", before, normals(best)) >= 0):
            return best
        best = (posed + best) * 0.5
    return posed


def pose_body(vertices: _Array, rig: _Rig, pose: Pose) -> tuple[_Array, dict[str, list[float]]]:
    """按原顶点顺序返回 CPU 蒙皮结果及关节锚点，若有三角面则限制局部过伸。不自动落地。"""
    frames = pose_frames(rig, pose)
    names, _, heads, tails = _bones(rig)
    matrices = np.stack(list(frames.values()))
    rest = np.asarray(vertices, float)
    weights = np.asarray(rig["weights"], float)
    transformed = _skin(rest, np.asarray(rig["ids"]), weights, matrices)
    if "faces" in rig:
        transformed = _strain_limit(rest, transformed, np.asarray(rig["faces"]), weights)
    anchors = np.einsum("nij,nj->ni", matrices[:, :3, :3], heads) + matrices[:, :3, 3]
    joints = {name: p.tolist() for name, p in zip(names, anchors, strict=True)}
    aliases = {
        "shoulder": "upperarm01",
        "elbow": "lowerarm01",
        "hand": "finger3-1",
        "hip": "upperleg01",
        "knee": "lowerleg01",
        "ankle": "foot",
    }
    ends = dict(zip(names, tails, strict=True))
    dominant = np.asarray(names)[
        np.asarray(rig["ids"])[np.arange(len(rest)), weights.argmax(axis=1)]
    ]
    if "lod" in rig:
        # 仅在最终简化网格实际存在的指腹顶点上确认接触。
        lod = np.asarray(rig["lod"])
        if (
            lod.dtype.kind not in "iu"
            or lod.ndim != 2
            or lod.shape[1] != 3
            or np.any(lod < 0)
            or np.any(lod >= len(rest))
        ):
            raise ValueError("人体简化网格索引无效")
        keep = np.zeros(len(rest), dtype=bool)
        keep[lod] = True
        dominant[~keep] = ""
    for suffix in (".L", ".R"):
        points = fingertips(frames, ends, suffix, transformed, dominant)
        for key, point in zip(("grip", "thumbTip", "indexTip"), points, strict=True):
            joints[key + suffix] = point.tolist()
        for key, source in aliases.items():
            joints[key + suffix] = joints[source + suffix].copy()
    for key, source in (("crown", "head"), ("chin", "jaw")):
        if source not in frames:
            raise ValueError(f"人体骨架缺少 {source}")
        frame = frames[source]
        joints[key] = (frame[:3, :3] @ tails[names.index(source)] + frame[:3, 3]).tolist()
    joints["neck"] = joints["neck01"].copy()
    joints["pelvis"] = joints["spine05"].copy()
    return transformed, joints
