"""世界空间的装配体运动。只从静止三角形和绝对秒数求值，不依赖上一帧或相机。"""

from dataclasses import replace
from math import isfinite, radians, sin, tau
from typing import TYPE_CHECKING, Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from toolkits.studio_chat.scene_geometry import Geometry, Scene

type _Id = Annotated[str, Field(pattern=r"^[\w.-]{1,64}$")]
type _Vector = Annotated[
    list[Annotated[float, Field(ge=-10000, le=10000)]],
    Field(min_length=3, max_length=3, fail_fast=True),
]
_BINS = 128


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Follower(_Strict):
    """刚性附件以接合点处的骨架姿态随动，保持附件自身的形状。"""

    id: _Id
    anchor: _Vector


class _Motion(_Strict):
    objects: list[_Id] = Field(min_length=1, max_length=512, fail_fast=True)
    period: float = Field(ge=0.1, le=120)
    phase: float = Field(ge=-36000, le=36000, default=0)
    offset: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    travel: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])


class Rigid(_Motion):
    """围绕共享支点作周期摆动，叠加往复平移以及按秒计的匀速位移。"""

    type: Literal["rigid"]
    pivot: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    axis: _Vector = Field(default_factory=lambda: [0.0, 1.0, 0.0])
    angle: float = Field(ge=-360, le=360, default=0)

    @model_validator(mode="after")
    def validate_rigid(self) -> Self:
        if np.linalg.norm(self.axis) < 1e-6 or not (
            self.angle or any(self.offset) or any(self.travel)
        ):
            raise ValueError("刚体需要有效转轴以及非零运动")
        return self


class Wave(_Motion):
    """所有柔性部件共用一条弧长参数化骨架。angle 表示切线偏转角，单位为度。"""

    type: Literal["wave"]
    start: _Vector
    end: _Vector
    direction: _Vector
    angle: float = Field(ge=1, le=55)
    cycles: float = Field(ge=0, le=3, default=0.8)
    ramp: float = Field(ge=0, le=4, default=1.5)
    followers: list[Follower] = Field(default_factory=list, max_length=128, fail_fast=True)

    def basis(self) -> tuple[np.ndarray, np.ndarray, float]:
        line = np.subtract(self.end, self.start)
        length = float(np.linalg.norm(line))
        if length < 1e-5:
            raise ValueError("骨架首尾不能重合")
        tangent = line / length
        normal = self.direction - tangent * (tangent @ self.direction)
        size = float(np.linalg.norm(normal))
        if size < 1e-6:
            raise ValueError("弯曲方向不能与骨架平行")
        return tangent, normal / size, length


Motion = Annotated[Wave | Rigid, Field(discriminator="type")]


def bound_motions(scene: "Scene") -> list[Motion]:
    """按稳定标识绑定，允许用阵列 ID 引用整组。显式 ID 和阵列前缀冲突时拒绝猜测。"""
    actual = {obj.id for obj in scene.objects}
    groups: dict[str, list[str]] = {}
    for obj in scene.objects:
        parts = obj.id.rsplit(".", 2)
        if len(parts) == 3 and parts[1].isdecimal() and parts[2].isdecimal():
            groups.setdefault(parts[0], []).append(obj.id)
    used: set[str] = set()

    def resolve(name: str) -> list[str]:
        if name in actual and name in groups:
            raise ValueError("动作目标同时匹配阵列及独立物件")
        names = [name] if name in actual else groups.get(name, [])
        if not names or used.intersection(names):
            raise ValueError("动作目标不存在或被重复绑定")
        used.update(names)
        return names

    result: list[Motion] = []
    for motion in scene.motions:
        ids = [name for key in motion.objects for name in resolve(key)]
        if isinstance(motion, Wave):
            motion.basis()
            followers = [
                item.model_copy(update={"id": name})
                for item in motion.followers
                for name in resolve(item.id)
            ]
            result.append(motion.model_copy(update={"objects": ids, "followers": followers}))
        else:
            result.append(motion.model_copy(update={"objects": ids}))
    return result


def _coordinates(
    wave: Wave, points: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    tangent, normal, length = wave.basis()
    u = np.clip((points - wave.start) @ tangent / length, 0, 1)
    return u, tangent, normal, length


def _slope(wave: Wave, u: np.ndarray) -> np.ndarray:
    if not wave.ramp:
        return np.zeros_like(u)
    return wave.ramp * np.maximum(u, 1e-12) ** (wave.ramp - 1)


def _limit(wave: Wave, points: np.ndarray) -> float:
    # 骨架内侧压缩率不超过 85%。按所有部件及整个周期的最坏曲率共同限幅，
    # 不逐帧调整增益，否则粗细不均的截面会产生跳动或翻面。
    u, tangent, normal, length = _coordinates(wave, points)
    depth = (points - wave.start) @ tangent
    half = np.abs((points - wave.start) @ normal)
    curvature = np.hypot(_slope(wave, u), tau * wave.cycles * u**wave.ramp) / length
    peak = float(np.max(np.where((depth >= 0) & (depth <= length), half * curvature, 0)))
    return min(wave.angle, float(np.rad2deg(0.85 / max(peak, 1e-12))))


def _bindings(scene: "Scene", rest: "Geometry") -> list[tuple[Motion, np.ndarray]]:
    index = {obj.id: i for i, obj in enumerate(scene.objects)}
    out: list[tuple[Motion, np.ndarray]] = []
    for motion in bound_motions(scene):
        mask = np.isin(rest.owner, [index[name] for name in motion.objects])
        if isinstance(motion, Wave):
            angle = _limit(motion, rest.triangles[mask].reshape(-1, 3).astype(np.float64))
            motion = motion.model_copy(update={"angle": angle})
        out.append((motion, mask))
    return out


def effective_motions(scene: "Scene", rest: "Geometry") -> list[dict[str, object]]:
    """导出展开后的实际目标和防翻折角度，供离线查看器复现同一运动。"""
    return [motion.model_dump(mode="json") for motion, _ in _bindings(scene, rest)]


def _wave(
    wave: Wave, points: np.ndarray, normals: np.ndarray, phase: float, anchors: np.ndarray | None
) -> tuple[np.ndarray, np.ndarray]:
    u, tangent, normal, length = _coordinates(wave, points if anchors is None else anchors)
    omega = tau * wave.cycles
    amplitude = radians(wave.angle)
    # 对中心线的单位切向量做定长区间中点积分，再插值到顶点。
    # 与直接按正弦搬动顶点相比，中心线弧长在弯曲过程中保持不变。
    middle = (np.arange(_BINS) + 0.5) / _BINS
    theta = amplitude * middle**wave.ramp * np.sin(phase - omega * middle)
    progress = u * _BINS
    ix = np.minimum(progress.astype(int), _BINS - 1)

    def integrate(values: np.ndarray) -> np.ndarray:
        return (np.r_[0.0, np.cumsum(values)][ix] + (progress - ix) * values[ix]) * length / _BINS

    along = integrate(np.cos(theta))
    side = integrate(np.sin(theta))
    angle = amplitude * u**wave.ramp * np.sin(phase - omega * u)
    c, s = np.cos(angle), np.sin(angle)

    def rotate(values: np.ndarray) -> np.ndarray:
        x, y = values @ tangent, values @ normal
        return (
            values + np.outer((c - 1) * x - s * y, tangent) + np.outer(s * x + (c - 1) * y, normal)
        )

    center = np.outer(along, tangent) + np.outer(side, normal)
    moved = wave.start + center + rotate(points - wave.start - np.outer(u * length, tangent))
    if anchors is None:
        # 取连续骨架的解析切线，避免积分区间边缘出现可见法线折痕。
        # 弯曲在切向的缩放为 1 - 曲率 × 法向偏移，按其逆转置修正斜面法线。
        derivative = (
            amplitude
            * (
                _slope(wave, u) * np.sin(phase - omega * u)
                - omega * u**wave.ramp * np.cos(phase - omega * u)
            )
            / length
        )
        scale = 1 - derivative * ((points - wave.start) @ normal)
        nx = normals @ tangent
        correction = nx / np.maximum(scale, 1e-6) - nx
        normals = normals + np.outer(np.where((u > 0) & (u < 1), correction, 0), tangent)
    return moved, rotate(normals)


def _apply(
    rest: "Geometry",
    motion: Motion,
    phase: float,
    offset: np.ndarray,
    which: np.ndarray,
    vertices: np.ndarray,
    normals: np.ndarray,
    anchors: np.ndarray | None = None,
) -> None:
    p = rest.triangles[which].reshape(-1, 3).astype(np.float64)
    n = rest.normals[which].reshape(-1, 3).astype(np.float64)
    if isinstance(motion, Wave):
        p, n = _wave(motion, p, n, phase, anchors)
    else:
        axis = np.asarray(motion.axis) / np.linalg.norm(motion.axis)
        x, y, z = axis
        cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
        angle = radians(motion.angle) * sin(phase)
        matrix = np.eye(3) + np.sin(angle) * cross + (1 - np.cos(angle)) * (cross @ cross)
        p = (p - motion.pivot) @ matrix.T + motion.pivot
        n = n @ matrix.T
    vertices[which] = (p + offset).reshape(-1, 3, 3)
    normals[which] = (n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)).reshape(
        -1, 3, 3
    )


def deform_geometry(scene: "Scene", rest: "Geometry", time: float) -> "Geometry":
    """按绝对秒数随机访问任意姿态。不修改静止几何、对象归属、拓扑和源场景。"""
    if type(time) not in (float, int) or not isfinite(time) or not 0 <= time <= 3600:
        raise ValueError("场景时间超限")
    if not scene.motions:
        return rest
    vertices, normals = rest.triangles.copy(), rest.normals.copy()
    for motion, mask in _bindings(scene, rest):
        phase = tau * time / motion.period + radians(motion.phase)
        offset = np.asarray(motion.offset) * sin(phase) + np.asarray(motion.travel) * time
        if np.max(np.abs(offset)) > 10000:
            raise ValueError("装配体累计位移超限")

        _apply(rest, motion, phase, offset, mask, vertices, normals)
        if isinstance(motion, Wave) and motion.followers:
            by_id = {f.id: f.anchor for f in motion.followers}
            lookup = np.array([by_id.get(o.id, [np.nan] * 3) for o in scene.objects])
            selected = np.isfinite(lookup[rest.owner, 0])
            _apply(
                rest,
                motion,
                phase,
                offset,
                selected,
                vertices,
                normals,
                np.repeat(lookup[rest.owner[selected]], 3, axis=0),
            )
    return replace(rest, triangles=vertices, normals=normals)
