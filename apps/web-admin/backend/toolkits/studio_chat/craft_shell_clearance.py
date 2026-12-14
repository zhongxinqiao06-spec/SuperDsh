"""有底双壁与插入净空的静态复核。局部解剪切后，每个高度区间恰是一组线性半空间。"""

from dataclasses import dataclass
from math import cos, pi

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Floats, Instance, Mesh, _rotation

type Coordinates = NDArray[np.float64]


def _closed(triangles: Floats, rings: int, segments: int) -> None:
    """按真正的世界坐标合并极点和经线，验证每条边恰有反向配对，拒绝浮点压塌的面。"""
    if len(triangles) != 2 * rings * segments:
        raise ValueError("三角面数与旋转剖面不符")
    verts = triangles.reshape(-1, 3).astype(np.float64)
    # 比较连续的三元组字节之前先将正负零统一，避免把极点误分为两处。
    verts[verts == 0] = 0
    ids, inverse = np.unique(
        verts.view(np.dtype((np.void, 3 * verts.itemsize))), return_inverse=True
    )
    if len(ids) != rings * segments + 2:
        raise ValueError("轮廓采样在世界坐标中重叠或丢失")
    faces = inverse.reshape(-1, 3)
    a, b, c = verts.reshape(-1, 3, 3).transpose(1, 0, 2)
    if np.any(np.linalg.norm(np.cross(b - a, c - a), axis=1) == 0):
        raise ValueError("双壁出现退化三角面")
    src, dst = faces.ravel(), np.roll(faces, 1, axis=1).ravel()
    edges = np.sort(src * len(ids) + dst)
    if np.any(edges[1:] == edges[:-1]) or not np.array_equal(edges, np.sort(dst * len(ids) + src)):
        raise ValueError("底、口沿与内外壁未形成闭合定向网格")


@dataclass(frozen=True)
class Cavity:
    """各层内径与局部刚体坐标。world 用行向量表示剪切、缩放、旋转。"""

    heights: Coordinates
    radius: Coordinates
    directions: Coordinates
    center: Coordinates
    world: Coordinates
    inverse: Coordinates
    outer_max: float
    tolerance: float
    radial_tolerance: float
    stats: Record

    def local(self, triangles: Floats) -> Coordinates:
        """将附件网格反变换到截面同心的坐标系。"""
        return (triangles - self.center) @ self.inverse

    def external(self, triangles: Coordinates) -> bool:
        """外部装饰允许垂在两侧，需逐三角形证明其在沿口上方或最大外径之外。"""
        below = triangles[triangles[:, :, 1].min(axis=1) < self.heights[-1] + self.tolerance]
        if not len(below):
            return True
        sides = below[:, :, (0, 2)]
        normal = sides.mean(axis=1)
        distance = np.linalg.norm(normal, axis=1)
        return bool(
            np.all(
                np.einsum("ijk,ik->ij", sides, normal).min(axis=1)
                > (self.outer_max + self.tolerance) * distance
            )
        )

    def limits(
        self, triangles: Coordinates, rise: float
    ) -> tuple[Coordinates, Coordinates, Coordinates]:
        """返回法向上的剩余可平移量和插入段的投影区间。逐层裁剪，跨过细颈的长边不能漏检。"""
        step = pi / len(self.directions)
        points = triangles.reshape(-1, 3)
        margin = np.full(len(self.directions), np.inf)
        low, high = margin.copy(), -margin.copy()

        def check(vertices: Coordinates, radii: Coordinates | float) -> None:
            # 分批限制最坏内存，避免构造 顶点数 × 层数 × 法向数 的大矩阵。
            for i in range(0, len(vertices), 2048):
                block = vertices[i : i + 2048, (0, 2)]
                projection = np.einsum("ij,kj->ik", block, self.directions)
                r = radii if isinstance(radii, float) else radii[i : i + 2048, None]
                np.minimum(margin, (r * cos(step) - projection).min(axis=0), out=margin)
                np.minimum(low, projection.min(axis=0), out=low)
                np.maximum(high, projection.max(axis=0), out=high)

        y = points[:, 1] + rise
        active = (y >= self.heights[0]) & (y <= self.heights[-1])
        check(points[active], np.interp(y[active], self.heights, self.radius))
        other = np.roll(triangles, 1, axis=1).reshape(-1, 3)
        # 共享边只取向上的一侧会漏掉开边，因此逐面保留。平行边端点已在上面检查。
        end = other[:, 1] + rise
        for level, radius in zip(self.heights, self.radius, strict=True):
            mask = ((y < level) & (end > level)) | ((end < level) & (y > level))
            if mask.any():
                t = (level - y[mask]) / (end[mask] - y[mask])
                check(points[mask] + t[:, None] * (other[mask] - points[mask]), float(radius))
        return margin, low, high


def inspect_cavity(item: Instance, mesh: Mesh, triangles: Floats) -> Cavity:
    """从交付剖面、真实拓扑和变换恢复空腔，不接受仅改标签、薄面、封顶或两端贯通。"""
    if mesh.type != "lathe":
        raise ValueError("需要独立连续的有底双壁旋转网格")
    rotation = _rotation(item.rotation).astype(float)
    if not np.allclose(rotation[:, 1], [0, 1, 0], atol=1e-6):
        raise ValueError("开口须沿正 Y 方向")
    radius, heights = np.asarray(mesh.profile).T
    lip = int(heights.argmax())
    if (
        lip < 2
        or lip + 2 >= len(heights)
        or heights[lip] != heights[lip + 1]
        or radius[0] != 0
        or radius[-1] != 0
        or heights[0] != heights[1]
        or heights[-1] != heights[-2]
        or not heights[0] < heights[-1] < heights[lip]
        or min(radius[1:-1]) <= 0
    ):
        raise ValueError("缺少实底、内底、口沿或连续内外壁")
    outside, outer = heights[1 : lip + 1], radius[1 : lip + 1]
    inside, inner = heights[-2:lip:-1], radius[-2:lip:-1]
    if min(np.diff(outside)) <= 0 or min(np.diff(inside)) <= 0:
        raise ValueError("内外壁高度倒序或回折")
    levels = np.union1d(outside[outside >= inside[0]], inside)
    width = np.interp(levels, outside, outer) - np.interp(levels, inside, inner)
    lean = mesh.lean or [0, 0]
    shear = np.eye(3)
    shear[1, [0, 2]] = lean
    world = shear @ np.diag(item.scale) @ rotation.T
    inverse = np.linalg.inv(world)
    center = np.asarray(item.position)
    # 以世界坐标 float32 的量化误差反推局部净空，不用固定世界单位放宽微小零件。
    precision = np.finfo(np.float32).eps
    inverse_scale = np.linalg.norm(inverse, 2)
    tol = float(
        16 * precision * (np.max(np.abs(triangles)) * inverse_scale + np.max(np.abs(mesh.profile)))
    )
    apothem = cos(pi / mesh.segments)
    # 量化的纵向误差会经陡壁放大为径向误差。用每段最大斜率和逆变换算子范数
    # 把水平厚度换成不同高度处内外壁最短距离的保守下界，避免把斜壁误报为等厚壁。
    slope = np.abs(np.diff(outer) / np.diff(outside)).max()
    wall = width.min() * apothem / np.hypot(1.0, slope * apothem)
    inner_slope = np.abs(np.diff(inner) / np.diff(inside)).max()
    radial_tol = float(tol * np.hypot(1.0, inner_slope * apothem))
    if (
        min(
            wall,
            inner.min() * apothem,
            inside[0] - outside[0],
            inside[-1] - inside[0],
        )
        <= tol
    ):
        raise ValueError("双壁相交、内腔封闭或壁底厚度低于数值精度")
    _closed(triangles, len(radius) - 2, mesh.segments)
    theta = (np.arange(mesh.segments) + 0.5) * (2 * pi / mesh.segments)
    radial = min(item.scale[0], item.scale[2]) * apothem
    return Cavity(
        inside,
        inner,
        np.column_stack((np.cos(theta), np.sin(theta))),
        center,
        world,
        inverse,
        float(outer.max()),
        tol,
        radial_tol,
        {
            "closed": True,
            "faces": len(triangles),
            "rimInradius": float(inner[-1] * radial),
            "neckInradius": float(inner.min() * radial),
            "minRadialWall": float(width.min() * radial),
            "wallDistanceLowerBound": float((wall - tol) / inverse_scale),
            "bottomThickness": float((inside[0] - outside[0]) * item.scale[1]),
            "depth": float((inside[-1] - inside[0]) * item.scale[1]),
        },
    )
