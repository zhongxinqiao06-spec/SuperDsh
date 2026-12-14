"""把附着分枝和轴对称凹面编译成已有的可编辑曲面，不引入新的渲染协议。"""

from math import comb
from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_shell import surface_anchor
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Scene, _build

type Point = Annotated[
    list[Annotated[float, Field(ge=-10000, le=10000)]], Field(min_length=3, max_length=3)
]


class Blade(Contract):
    """根部近似坐标、弧线控制点及尖端，宽度与厚度均为最大直径。"""

    id: str
    material: str
    kind: Literal["blade"]
    parent: str
    points: list[Point] = Field(min_length=3, max_length=4)
    width: float = Field(gt=0, le=2000)
    thickness: float = Field(gt=0, le=2000)
    twist: float = Field(default=0, ge=-180, le=180)


def attached_blade(
    part: Record, base: Record, parent: Record, *, root_axis: list[float] | None = None
) -> Record:
    """在母体实际世界网格选取同侧锚点。可选输出首环的世界方向，不写入画板协议。"""
    blade = Blade.model_validate(part)
    source = Scene.model_validate({**base, **parent, "materials": base["materials"]})
    if len(source.objects) != 1 or source.objects[0].id != blade.parent:
        raise ValueError("分枝只可附着到单独的母体放样")
    subject = source.objects[0]
    mesh = next(m for m in source.meshes if m.id == subject.mesh)
    if mesh.type != "loft":
        raise ValueError("分枝须指向有效的放样母体")
    plane = Projection(source.camera)
    pitch = 20 / plane.focal
    controls = np.asarray(blade.points, dtype=float)
    path = np.array([plane.world([x, y, 20 - z * pitch]) for x, y, z in controls])
    vertices, normals = _build(mesh)
    length = float(np.linalg.norm(path[-1] - path[0]))
    if length < 1e-4 or max(blade.width, blade.thickness) * pitch > 2.5 * length:
        raise ValueError("分枝长度不足，检查根部、端点及宽厚")
    # 在三角面内部连续定位，厚度方向沿曲面法线，防止低细分时根部吸到相邻截面。
    growth = (path[-1] - path[0]) / length
    anchor, normal = surface_anchor(
        vertices + subject.position, normals, path[0], growth, min(length, blade.width * pitch)
    )
    if np.linalg.norm(anchor - path[0]) > max(length, blade.width * pitch):
        raise ValueError("分枝根部与母体相距过远")
    extent = float(np.linalg.norm(path[-1] - anchor))
    if extent < length * 0.2:
        raise ValueError("分枝尖端应明显伸出母体")
    path[0] = anchor
    # 根部控制柄先顺母体切平面展开，法向保留出壳余量。正向生长时不强制折弯。
    lift = min(extent * 0.22, blade.width * pitch * 0.45)
    height = (path[1] - anchor) @ normal
    tangent = path[1] - anchor - height * normal
    blend = min(1.0, np.linalg.norm(tangent) / max(lift, 1e-8))
    path[1] += normal * (max(lift, height * (1 - 0.35 * blend)) - height)
    t = np.linspace(0, 1, 8)
    n = len(path) - 1
    curve = np.stack([comb(n, i) * t**i * (1 - t) ** (n - i) for i in range(n + 1)], axis=1) @ path
    # 厚截面在根部前段达峰，外缘沿不同的幂律收薄，保留一个封闭的椭圆环带。
    span = (1 - t) ** 1.15 * (0.48 + 2.2 * t)
    span /= span.max()
    depth = span * (1 - t) ** 0.45
    depth /= depth.max()
    # 用母体局部截面宽厚限制根环，不能把整片最宽处外推到细小的支承上。
    # 投影到最近一段中轴而非取最近控制点，跨区间时保持截面连续。
    trunk = np.asarray(mesh.sections, float)
    center = trunk[:, :3] + subject.position
    edge = np.diff(center, axis=0)
    u = np.clip(((anchor - center[:-1]) * edge).sum(axis=1) / (edge * edge).sum(axis=1), 0, 1)
    k = np.argmin(np.linalg.norm(center[:-1] + u[:, None] * edge - anchor, axis=1))
    radii = (1 - u[k]) * trunk[k, 3:] + u[k] * trunk[k + 1, 3:]
    parent_radius = max(
        float(np.sqrt(radii.prod())), np.linalg.norm(anchor - center[k] - u[k] * edge[k])
    )
    collar = min(1.0, max(parent_radius, 1e-5) / (span[0] * blade.width * pitch * 0.5))
    blend_t = np.clip(t / max(t[int(np.argmax(span))], 1e-6), 0, 1)
    transition = collar + (1 - collar) * blend_t**2 * (3 - 2 * blend_t)
    span *= transition
    depth *= np.sqrt(transition)
    depth /= depth.max()
    inset = min(lift * 0.65, extent * 0.08, blade.thickness * pitch * 0.75)
    # 沿首个切向内推极点，避免小半径位移配上急转角导致第一圈法线倒置。
    first = curve[1] - anchor
    if np.linalg.norm(first) < 1e-6:
        raise ValueError("分枝根部路径退化")
    # 展开方向沿母体切平面。沿法线正向生长时切向不唯一，保留画板定义的截面轴。
    axis_hint = np.cross(normal, first)
    axis_hint /= max(float(np.linalg.norm(axis_hint)), 1e-9)
    side = np.cross(plane.axes[:, 2], first)
    side /= max(float(np.linalg.norm(side)), 1e-9)
    if side @ axis_hint < 0:
        axis_hint *= -1
    weight = min(1.0, np.linalg.norm(tangent) / max(extent * 0.35, 1e-8))
    axis_hint = (1 - 0.7 * weight) * side + 0.7 * weight * axis_hint
    if root_axis is not None and np.linalg.norm(axis_hint) > 1e-6:
        root_axis[:] = axis_hint.tolist()
    curve = np.vstack((anchor - inset * first / np.linalg.norm(first), curve))
    camera = (curve - plane.eye) @ plane.axes
    x, y, d = camera.T
    if min(d) <= 0:
        raise ValueError("分枝越过镜头")
    sections = np.column_stack(
        (
            600 + x * plane.focal / d,
            350 - y * plane.focal / d,
            (20 - d) / pitch,
            np.r_[0, span] * blade.width / 2,
            np.r_[0, depth] * blade.thickness / 2,
        )
    )
    return {
        "id": blade.id,
        "material": blade.material,
        "kind": "loft",
        "points": sections.round(5).tolist(),
        "steps": 3,
        "segments": 16,
        "twist": blade.twist,
    }


class Basin(Contract):
    """圆口中心与深度定义的连续抛物面，局部开口朝 +Y。"""

    id: str
    material: str
    kind: Literal["basin"]
    at: Point
    radius: float = Field(gt=0, le=4000)
    depth: float = Field(gt=0, le=4000)
    rotation: Point = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    segments: int = Field(default=32, ge=8, le=48)


def open_basin(part: Record) -> Record:
    """保留口沿中心作为旋转原点，曲线由轴心到开口，不填盖也不重叠。"""
    basin = Basin.model_validate(part)
    steps = max(8, basin.segments // 2)
    profile = [
        [basin.radius * t, basin.depth * (t * t - 1)] for t in np.linspace(0, 1, steps + 1).tolist()
    ]
    return {**basin.model_dump(exclude={"radius", "depth"}), "kind": "lathe", "profile": profile}
