"""可局部编辑的张量积贝塞尔曲面，解析法线和边缘封口共用同一控制网。"""

from math import comb

import numpy as np
from numpy.typing import NDArray

type SurfaceArray = NDArray[np.float64]


def _basis(n: int, steps: int) -> SurfaceArray:
    t = np.linspace(0.0, 1.0, steps + 1)
    return np.stack([comb(n, i) * (1 - t) ** (n - i) * t**i for i in range(n + 1)], axis=1)


def patch_mesh(
    grid: list[list[list[float]]], steps: int, thickness: float
) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """曲面可为薄片或等厚双层壳。沿控制网的两轴分别求一阶偏导，退化时拒绝。"""
    if any(len(row) != len(grid[0]) for row in grid):
        raise ValueError("曲面各行的控制点数必须一致")
    points = np.asarray(grid, dtype=np.float64)
    m, n = len(grid) - 1, len(grid[0]) - 1
    v, u = _basis(m, steps), _basis(n, steps)
    pos = np.einsum("ai,bj,ijc->abc", v, u, points)
    du = np.einsum("ai,bj,ijc->abc", v, _basis(n - 1, steps), n * np.diff(points, axis=1))
    dv = np.einsum("ai,bj,ijc->abc", _basis(m - 1, steps), u, m * np.diff(points, axis=0))
    normal = np.cross(dv, du)

    def normalized(vec: SurfaceArray) -> SurfaceArray:
        d = np.linalg.norm(vec, axis=-1, keepdims=True)
        if not np.isfinite(d).all() or np.min(d) < 1e-12:
            raise ValueError("曲面含重合控制点或折叠边，请展开边界")
        return vec / d

    normal = normalized(normal)
    ids = np.arange((steps + 1) ** 2).reshape(steps + 1, steps + 1)
    a, b, c, d = ids[:-1, :-1], ids[1:, :-1], ids[1:, 1:], ids[:-1, 1:]
    faces = np.stack((a, b, c, a, c, d), axis=-1).reshape(-1, 3)
    N = normal.reshape(-1, 3)
    upper = (pos + normal * (0.5 * thickness)).reshape(-1, 3)
    tris = [upper[faces]]
    normals = [N[faces]]
    if thickness > 0:
        lower = (pos - normal * (0.5 * thickness)).reshape(-1, 3)
        tris.append(lower[faces[:, ::-1]])
        normals.append(-N[faces[:, ::-1]])
        rim = np.concatenate([ids[:-1, 0], ids[-1, :-1], ids[:0:-1, -1], ids[0, :0:-1]])
        next_rim = np.roll(rim, -1)
        strip = np.stack(
            [upper[rim], lower[rim], lower[next_rim], upper[rim], lower[next_rim], upper[next_rim]],
            axis=1,
        ).reshape(-1, 3, 3)
        flat = normalized(np.cross(strip[:, 1] - strip[:, 0], strip[:, 2] - strip[:, 0]))
        tris.append(strip)
        normals.append(np.broadcast_to(flat[:, None], strip.shape))
    geometry = np.concatenate(tris).astype(np.float32)
    shading = np.concatenate(normals).astype(np.float32)
    area = np.cross(geometry[:, 1] - geometry[:, 0], geometry[:, 2] - geometry[:, 0])
    if np.any((area * shading.mean(axis=1)).sum(axis=1) <= 0):
        raise ValueError("曲面反折，请减少厚度或调整控制点")
    return geometry, shading
