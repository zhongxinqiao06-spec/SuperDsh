"""纯数据的三维场景契约、程序化网格和共享实例变换，右手坐标系 Y 朝上。"""

from dataclasses import dataclass
from hashlib import sha256
from struct import pack
from typing import Annotated, Literal, Self

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from toolkits.studio_chat.scene_effects import SceneEffects
from toolkits.studio_chat.scene_fork import Fork, fuse_instances
from toolkits.studio_chat.scene_mesh_cache import current_cache
from toolkits.studio_chat.scene_mesh_cache import geometry_cache as geometry_cache
from toolkits.studio_chat.scene_motion import (
    Motion,
    bound_motions,
    deform_geometry,
)
from toolkits.studio_chat.scene_motion import (
    effective_motions as effective_motions,
)
from toolkits.studio_chat.scene_patch import patch_mesh
from toolkits.studio_chat.scene_sweep import sweep
from toolkits.studio_chat.scene_weld import Seam, weld_instances
from toolkits.studio_chat.surface_types import Surface

Floats = NDArray[np.float32]
Indices = NDArray[np.int32]
_Coord = Annotated[float, Field(ge=-10000, le=10000)]
_Vector = Annotated[list[_Coord], Field(min_length=3, max_length=3, fail_fast=True)]
_Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]
_MAX_TRIANGLES = 40_000
_MAX_OBJECTS = 512


class _Spec(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Camera(_Spec):
    """透视机位，fov 表示垂直视场角，单位为度。"""

    eye: _Vector
    target: _Vector
    fov: float = Field(ge=20, le=95, default=45)


class Light(_Spec):
    """方向从物体指向光源，所有实例共用同一光空间。"""

    direction: _Vector
    intensity: float = Field(ge=0, le=3, default=1.15)
    color: _Color = "#fff1dc"
    shadows: bool = True


class Material(_Spec):
    """颜色为 sRGB，粗糙度与金属度共同影响高光。opacity 为单次穿过表面的不透明度。"""

    id: _Id
    color: _Color
    roughness: float = Field(ge=0, le=1, default=0.45)
    metallic: float = Field(ge=0, le=1, default=0)
    emission: float = Field(ge=0, le=3, default=0)
    surface: Surface | None = None
    gain: float = Field(ge=0.0625, le=32, default=1.0)
    opacity: float = Field(ge=0.05, le=1, default=1.0)


class Instance(_Spec):
    """按缩放、依次绕 XYZ 旋转（度）、平移的顺序放置一份共享网格。"""

    id: _Id
    mesh: _Id
    material: _Id
    position: _Vector
    scale: list[Annotated[float, Field(ge=0.001, le=1000)]] = Field(
        min_length=3, max_length=3, default_factory=lambda: [1.0, 1.0, 1.0]
    )
    rotation: list[Annotated[float, Field(ge=-36000, le=36000)]] = Field(
        min_length=3, max_length=3, default_factory=lambda: [0.0, 0.0, 0.0]
    )


class _Array(Instance):
    """行列增量使用世界坐标，不受实例自身缩放或旋转影响。"""

    count: int = Field(ge=1, le=_MAX_OBJECTS)
    step: _Vector
    rows: int = Field(ge=1, le=_MAX_OBJECTS, default=1)
    rowStep: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])


def expand_arrays(spec: dict[str, object]) -> dict[str, object]:
    """将一维和二维阵列一次展开为可独立修订的对象，保留原顺序并移除阵列声明。"""
    if "arrays" not in spec:
        return spec
    arrays, objects = spec["arrays"], spec.get("objects", [])
    if not isinstance(arrays, list) or len(arrays) > 64 or not isinstance(objects, list):
        raise ValueError("阵列与物件须为列表，阵列最多 64 组")
    if len(objects) > _MAX_OBJECTS:
        raise ValueError("实例数量超限")
    expanded = list(objects)
    seen: set[str] = set()
    for entry in arrays:
        try:
            grid = _Array.model_validate(entry)
        except ValidationError:
            raise ValueError("阵列参数无效") from None
        if grid.id in seen:
            raise ValueError("阵列 ID 不能重复")
        seen.add(grid.id)
        if grid.rows * grid.count > _MAX_OBJECTS - len(expanded):
            raise ValueError("阵列展开后实例数量超限")
        origin, step, shift = (
            np.asarray(grid.position),
            np.asarray(grid.step),
            np.asarray(grid.rowStep),
        )
        if (grid.count > 1 and np.linalg.norm(step) < 1e-6) or (
            grid.rows > 1 and np.linalg.norm(shift) < 1e-6
        ):
            raise ValueError("阵列需要非零增量，多行请指定 rowStep")
        if min(grid.count, grid.rows) > 1 and np.linalg.norm(np.cross(step, shift)) < 1e-12:
            raise ValueError("二维阵列行列方向不能共线")
        for row in range(grid.rows):
            for col in range(grid.count):
                position = origin + col * step + row * shift
                expanded.append(
                    {
                        "id": f"{grid.id}.{row}.{col}",
                        "mesh": grid.mesh,
                        "material": grid.material,
                        "position": position.tolist(),
                        "rotation": list(grid.rotation),
                        "scale": list(grid.scale),
                    }
                )
    return {
        **{name: value for name, value in spec.items() if name != "arrays"},
        "objects": expanded,
    }


class _Box(_Spec):
    id: _Id
    type: Literal["box"]


class _Round(_Spec):
    id: _Id
    type: Literal["sphere", "cylinder", "cone"]
    segments: int = Field(ge=8, le=64, default=24)


class _Torus(_Spec):
    id: _Id
    type: Literal["torus"]
    segments: int = Field(ge=8, le=64, default=24)
    tube: float = Field(ge=0.05, le=0.45, default=0.14)


class _Lathe(_Spec):
    id: _Id
    type: Literal["lathe"]
    segments: int = Field(ge=8, le=64, default=24)
    # 局部高度每增加一单位，整圈中心在 X、Z 方向的偏移量。旧网格不写入该字段。
    lean: list[Annotated[float, Field(ge=-1, le=1)]] | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        exclude_if=lambda value: not value or not any(value),
    )
    profile: list[Annotated[list[_Coord], Field(min_length=2, max_length=2, fail_fast=True)]] = (
        Field(min_length=2, max_length=64, fail_fast=True)
    )


class _Custom(_Spec):
    id: _Id
    type: Literal["mesh"]
    smooth: bool = Field(default=False, exclude_if=lambda value: not value)
    vertices: list[_Vector] = Field(min_length=3, max_length=2048, fail_fast=True)
    faces: list[Annotated[list[int], Field(min_length=3, max_length=3, fail_fast=True)]] = Field(
        min_length=1, max_length=4096, fail_fast=True
    )


class _Sweep(_Spec):
    """steps 为相邻控制点间细分数，segments 为每圈采样数。"""

    id: _Id
    steps: int = Field(ge=1, le=12, default=4)
    segments: int = Field(ge=6, le=48, default=16)
    caps: bool = True


class _Loft(_Sweep):
    """各截面为 [x,y,z,第一半径,第二半径]，axis 提示初始第一半径方向。"""

    type: Literal["loft"]
    sections: list[Annotated[list[_Coord], Field(min_length=5, max_length=5, fail_fast=True)]] = (
        Field(min_length=2, max_length=48, fail_fast=True)
    )
    axis: _Vector | None = None
    twist: float = Field(ge=-3600, le=3600, default=0)
    roundStart: bool = False
    roundEnd: bool = False


class _Tube(_Sweep):
    """等半径曲线管道，共用放样的平滑中心线和最小旋转截面。"""

    type: Literal["tube"]
    path: list[_Vector] = Field(min_length=2, max_length=48, fail_fast=True)
    radius: float = Field(gt=0, le=10000)
    segments: int = Field(ge=6, le=48, default=12)


class _Patch(_Spec):
    """每行、列使用二次或三次贝塞尔控制点，厚度为世界空间单位。"""

    id: _Id
    type: Literal["patch"]
    grid: list[Annotated[list[_Vector], Field(min_length=3, max_length=4)]] = Field(
        min_length=3, max_length=4
    )
    steps: int = Field(ge=3, le=24, default=12)
    thickness: float = Field(ge=0, le=1000, default=0)


Mesh = Annotated[
    _Box | _Round | _Torus | _Lathe | _Custom | _Loft | _Tube | _Patch, Field(discriminator="type")
]


class Scene(_Spec):
    """单次绘制输入。拒绝重复标识、无效引用、退化视角与超额采样。"""

    width: int = Field(ge=64, le=1920)
    height: int = Field(ge=64, le=1920)
    samples: int = 1
    background: _Color = "#111e33"
    horizon: _Color = "#889eb1"
    ambient: float = Field(ge=0, le=1, default=0.38)
    effects: SceneEffects | None = None
    time: float = Field(ge=0, le=3600, default=0)
    motions: list[Motion] = Field(default_factory=list, max_length=12, fail_fast=True)
    seams: list[Seam] = Field(
        default_factory=list, max_length=12, fail_fast=True, exclude_if=lambda items: not items
    )
    forks: list[Fork] = Field(
        default_factory=list, max_length=8, fail_fast=True, exclude_if=lambda items: not items
    )
    camera: Camera
    light: Light = Field(default_factory=lambda: Light(direction=[-0.6, 1.0, 0.6]))
    materials: list[Material] = Field(min_length=1, max_length=64, fail_fast=True)
    meshes: list[Mesh] = Field(min_length=1, max_length=48, fail_fast=True)
    objects: list[Instance] = Field(min_length=1, max_length=_MAX_OBJECTS, fail_fast=True)

    @model_validator(mode="before")
    @classmethod
    def normalize(cls, value: object) -> object:
        return expand_arrays(value) if isinstance(value, dict) else value

    @field_validator("samples")
    @classmethod
    def samples_allowed(cls, value: int) -> int:
        if value not in (1, 4):
            raise ValueError("每像素采样次数必须是 1 或 4")
        return value

    @model_validator(mode="after")
    def check_scene(self) -> Self:
        if (
            self.width * self.height > 2_073_600
            or self.width * self.height * self.samples > 4_194_304
        ):
            raise ValueError("画布或抗锯齿采样总量超限")
        if (
            np.linalg.norm(np.subtract(self.camera.eye, self.camera.target, dtype=np.float32))
            < 1e-5
        ):
            raise ValueError("摄影机位置和目标不能重合")
        if np.linalg.norm(self.light.direction) < 1e-5:
            raise ValueError("光照方向不能为空向量")
        meshes = {mesh.id for mesh in self.meshes}
        materials = {material.id for material in self.materials}
        if self.effects and any(name not in materials for name in self.effects.hologram):
            raise ValueError("全息材质引用不存在")
        if (
            len(meshes) != len(self.meshes)
            or len(materials) != len(self.materials)
            or len({item.id for item in self.objects}) != len(self.objects)
        ):
            raise ValueError("场景内同类 ID 不得重复")
        if any(item.mesh not in meshes or item.material not in materials for item in self.objects):
            raise ValueError("物件引用了不存在的网格或材质")
        if self.motions:
            bound_motions(self)
        return self


@dataclass(frozen=True)
class Geometry:
    """世界空间三角形与顶点法线，owner 为对应的稳定物件序号。"""

    triangles: Floats
    normals: Floats
    owner: Indices


def unit(vectors: Floats) -> Floats:
    """沿最后一维归一化，在插值或视向量相消时避免 NaN。"""
    return np.divide(
        vectors,
        np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-12),
        dtype=np.float32,
    )


def _flat(vertices: Floats, faces: Indices) -> tuple[Floats, Floats]:
    triangles = vertices[faces]
    directions = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    if np.any(np.linalg.norm(directions, axis=1) < 1e-10):
        raise ValueError("自定义网格存在退化三角形")
    return triangles, np.repeat(unit(directions)[:, None, :], 3, axis=1)


def _revolve(mesh: _Torus | _Lathe | _Round) -> tuple[Floats, Floats]:
    # 在相邻截面间生成两条三角带。极点只保留一个三角形，法线压到旋转轴。
    n = mesh.segments
    angle = np.arange(n) * (2 * np.pi / n)
    rings = max(4, n // 2)
    if isinstance(mesh, _Torus):
        phi = np.linspace(0, 2 * np.pi, rings + 1)
        r, y = 0.5 + mesh.tube * np.cos(phi), mesh.tube * np.sin(phi)
        nr, ny = np.cos(phi), np.sin(phi)
    elif isinstance(mesh, _Lathe):
        r, y = np.asarray(mesh.profile).T
        if np.any(r < 0) or np.any((r[1:] + r[:-1]) == 0):
            raise ValueError("旋转截面需要非负半径且相邻点不能同时位于轴上")
        if np.any((np.diff(r) == 0) & (np.diff(y) == 0)):
            raise ValueError("旋转截面不能有相邻重复点")
        nr, ny = np.gradient(y), -np.gradient(r)
        if np.any(np.hypot(nr, ny) < 1e-8):
            raise ValueError("旋转截面切线退化")
    elif mesh.type == "sphere":
        phi = np.linspace(-np.pi / 2, np.pi / 2, rings + 1)
        nr, ny = np.cos(phi), np.sin(phi)
        nr[[0, -1]] = 0
        r, y = nr * 0.5, ny * 0.5
    else:
        r = np.array([0.5, 0.5 if mesh.type == "cylinder" else 0.0])
        y = np.array([-0.5, 0.5])
        nr, ny = np.ones(2), np.full(2, r[0] - r[1])

    def ring(radius: NDArray[np.float64], height: NDArray[np.float64]) -> Floats:
        return (
            np.stack(
                (
                    np.outer(radius, np.cos(angle)),
                    np.broadcast_to(height[:, None], (len(radius), n)),
                    np.outer(radius, np.sin(angle)),
                ),
                axis=-1,
            )
            .reshape(-1, 3)
            .astype(np.float32)
        )

    vertices, normals = ring(r, y), unit(ring(nr, ny))
    if isinstance(mesh, _Lathe) and mesh.lean and any(mesh.lean):
        # 对内外壁和极点施加同一个剪切；法线用其逆转置，不能按顶点方向偏移。
        slope = np.asarray(mesh.lean, np.float32)
        vertices[:, (0, 2)] += vertices[:, 1:2] * slope
        normals[:, 1] -= normals[:, (0, 2)] @ slope
        normals = unit(normals)
    i = np.arange(n * (len(y) - 1)).reshape(-1, n)
    j = np.roll(i, -1, axis=1)
    faces = np.concatenate(
        (
            np.stack((i, i + n, j), axis=-1)[r[:-1] > 0].reshape(-1, 3),
            np.stack((j, i + n, j + n), axis=-1)[r[1:] > 0].reshape(-1, 3),
        )
    )
    tris, norms = vertices[faces], normals[faces]
    if mesh.type in {"cone", "cylinder"}:
        for start, sign in [(0, -1), (n, 1)]:
            if sign > 0 and mesh.type == "cone":
                continue
            edge = vertices[start : start + n]
            centers = np.zeros_like(edge)
            centers[:, 1] = sign * 0.5
            cap = np.stack((centers, edge, np.roll(edge, -1, axis=0)), axis=1)
            cap_normals = np.zeros_like(cap)
            cap_normals[:, :, 1] = sign
            tris = np.concatenate((tris, cap))
            norms = np.concatenate((norms, cap_normals))
    return tris, norms


def _build(mesh: Mesh) -> tuple[Floats, Floats]:
    if isinstance(mesh, _Patch):
        return patch_mesh(mesh.grid, mesh.steps, mesh.thickness)
    if isinstance(mesh, _Box):
        vertices = (
            np.array(
                [
                    [-1, -1, -1],
                    [1, -1, -1],
                    [1, 1, -1],
                    [-1, 1, -1],
                    [-1, -1, 1],
                    [1, -1, 1],
                    [1, 1, 1],
                    [-1, 1, 1],
                ],
                np.float32,
            )
            * 0.5
        )
        faces = np.array(
            [
                [0, 2, 1],
                [0, 3, 2],
                [4, 5, 6],
                [4, 6, 7],
                [0, 1, 5],
                [0, 5, 4],
                [3, 7, 6],
                [3, 6, 2],
                [0, 4, 7],
                [0, 7, 3],
                [1, 2, 6],
                [1, 6, 5],
            ],
            np.int32,
        )
        return _flat(vertices, faces)
    if isinstance(mesh, _Custom):
        if any(not 0 <= idx < len(mesh.vertices) for face in mesh.faces for idx in face):
            raise ValueError("三角面顶点索引越界")
        indices = np.asarray(mesh.faces, np.int32)
        triangles, flat = _flat(np.asarray(mesh.vertices, np.float32), indices)
        if not mesh.smooth:
            return triangles, flat
        # 共享索引的有机表面按三角面面积汇总顶点法线。分离的材料边缘仍保留清晰轮廓。
        areas = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        normals = np.zeros((len(mesh.vertices), 3), np.float32)
        for ids in indices.T:
            np.add.at(normals, ids, areas)
        smooth = unit(normals)[indices]
        return triangles, np.where(np.sum(smooth * flat, axis=-1, keepdims=True) > 0, smooth, flat)
    if isinstance(mesh, _Loft | _Tube):
        sections = (
            mesh.sections
            if isinstance(mesh, _Loft)
            else [[*point, mesh.radius, mesh.radius] for point in mesh.path]
        )
        return sweep(
            sections,
            round_start=isinstance(mesh, _Loft) and mesh.roundStart,
            round_end=isinstance(mesh, _Loft) and mesh.roundEnd,
            axis=mesh.axis if isinstance(mesh, _Loft) else None,
            twist=mesh.twist if isinstance(mesh, _Loft) else 0,
            segments=mesh.segments,
            steps=mesh.steps,
            caps=mesh.caps,
            triangle_limit=_MAX_TRIANGLES,
        )
    return _revolve(mesh)


def _rotation(angles: list[float]) -> Floats:
    x, y, z = np.deg2rad(angles)
    cx, cy, cz, sx, sy, sz = np.cos(x), np.cos(y), np.cos(z), np.sin(x), np.sin(y), np.sin(z)
    return np.array(
        [
            [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
            [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
            [-sy, cy * sx, cy * cx],
        ],
        dtype=np.float32,
    )


def prepare_rest(spec: dict[str, object]) -> tuple[Scene, Geometry]:
    """每次校验完整输入和两级面数上限，仅按已校验的形状与静止变换复用局部计算。"""
    try:
        scene = Scene.model_validate(spec)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_url=False)[0]
        if issue["type"] == "value_error":
            raise ValueError(issue["msg"].removeprefix("Value error, ")) from None
        raise ValueError(f"三维场景参数不符合约束（{issue['type']}）") from None
    cache = current_cache()
    templates: dict[str, tuple[Floats, Floats]] = {}
    keys: dict[str, bytes] = {}
    total = 0
    pair: tuple[Floats, Floats] | None
    for mesh in scene.meshes:
        if cache is None:
            pair = _build(mesh)
        else:
            # 网格 ID 仅承担索引职责。内容有变时重新制网，不因同名误用上一稿。
            key = sha256(mesh.model_dump_json(exclude={"id"}).encode()).digest()
            keys[mesh.id] = key
            pair = cache.get(key)
            if pair is None:
                pair = _build(mesh)
                cache.store(key, pair)
        templates[mesh.id] = pair
        total += len(pair[0])
        if total > _MAX_TRIANGLES:
            raise ValueError("网格面数超限")
    if sum(len(templates[item.mesh][0]) for item in scene.objects) > _MAX_TRIANGLES:
        raise ValueError("实例展开后面数超限")
    triangles, normals = [], []
    instance_keys: list[bytes] = []
    for item in scene.objects:
        placed = None
        if cache is not None:
            # 变换顺序固定。保留浮点符号位，避免不同旋转、正负零混用。
            key = keys[item.mesh] + pack("!9d", *item.position, *item.rotation, *item.scale)
            if scene.seams or scene.forks:
                instance_keys.append(key)
            placed = cache.get(key)
        if placed is None:
            verts, local_normals = templates[item.mesh]
            scale = np.asarray(item.scale, np.float32)
            transform = _rotation(item.rotation).T
            # 非均匀缩放的法线使用逆转置，避免压扁球体后高光偏离表面。
            placed = (
                np.add(
                    (verts * scale) @ transform,
                    np.asarray(item.position, np.float32),
                    dtype=np.float32,
                ),
                unit(np.divide(local_normals, scale, dtype=np.float32) @ transform),
            )
            if cache is not None:
                cache.store(key, placed)
        triangles.append(placed[0])
        normals.append(placed[1])
    if scene.seams:
        weld_instances(scene, triangles, normals, instance_keys)
    if scene.forks:
        fuse_instances(scene, triangles, normals, instance_keys)
    # concatenate 即使只有一个实例也生成独立数组，不能把私有缓存引用传给变形或渲染器。
    owners = np.repeat(np.arange(len(scene.objects), dtype=np.int32), [len(t) for t in triangles])
    return scene, Geometry(np.concatenate(triangles), np.concatenate(normals), owners)


def prepare(spec: dict[str, object]) -> tuple[Scene, Geometry]:
    """只在完成全部实例变换后施加共同的世界空间动作。"""
    scene, rest = prepare_rest(spec)
    return scene, deform_geometry(scene, rest, scene.time)


def motion_report(spec: dict[str, object], times: list[float]) -> dict[str, object]:
    """对固定装配的真实顶点位置做跨帧检查，移动镜头或仅改变背景不会算入运动。"""
    if not isinstance(times, list) or not 2 <= len(times) <= 32:
        raise ValueError("动作核验需要 2 到 32 个时间点")
    scene, rest = prepare_rest(spec)
    reference = deform_geometry(scene, rest, times[0]).triangles
    digests = []
    moved = np.zeros(len(scene.objects), dtype=bool)
    peak = rms = 0.0
    for moment in times:
        points = deform_geometry(scene, rest, moment).triangles
        digests.append(sha256(points.astype("<f4", copy=False).tobytes()).hexdigest())
        distance = np.linalg.norm(points - reference, axis=2)
        peak = max(peak, float(distance.max()))
        rms = max(rms, float(np.sqrt(np.mean(distance**2))))
        moved[rest.owner[(distance > 1e-6).any(axis=1)]] = True
    return {
        "passed": bool(moved.any()),
        "times": list(times),
        "geometrySha256": digests,
        "movedObjects": [obj.id for i, obj in enumerate(scene.objects) if moved[i]],
        "maxDisplacement": round(peak, 7),
        "rmsDisplacement": round(rms, 7),
        "effectiveAngles": [motion["angle"] for motion in effective_motions(scene, rest)],
    }
