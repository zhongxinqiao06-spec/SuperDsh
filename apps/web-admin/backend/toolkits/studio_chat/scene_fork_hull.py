"""分叉局部球图的三角剖分。只接受单位球上的少量独立端口，无全场景凸包或体素化。"""

from itertools import combinations

import numpy as np


def _hull(points: np.ndarray) -> np.ndarray:
    # 参考 https://github.com/akuukka/quickhull/blob/master/QuickHull.cpp 的可见面/地平线步骤。
    # 此处为独立实现。球面点全在边界上，用固定次序逐点插入，省去外部点集的分配和重排。
    offset = points - points[0]
    b = int(np.linalg.norm(offset, axis=1).argmax())
    area = np.cross(offset, offset[b])
    c = int(np.linalg.norm(area, axis=1).argmax())
    distance = np.abs(offset @ area[c])
    d = int(distance.argmax())
    if distance[d] < 1e-9:
        raise ValueError("端口球图近乎共面")
    seed = (0, b, c, d)
    inside = points[list(seed)].mean(axis=0)
    faces = np.asarray(list(combinations(seed, 3)))
    x, y, z = points[faces].transpose(1, 0, 2)
    flip = ((x - inside) * np.cross(y - x, z - x)).sum(axis=1) < 0
    faces[flip] = faces[flip, ::-1]
    for i, point in enumerate(points):
        if i in seed:
            continue
        x, y, z = points[faces].transpose(1, 0, 2)
        n = np.cross(y - x, z - x)
        visible = ((point - x) * n).sum(axis=1) > 1e-11 * np.linalg.norm(n, axis=1)
        rim: set[tuple[int, int]] = set()
        for u, v, w in faces[visible].tolist():
            for a, e in ((u, v), (v, w), (w, u)):
                if (e, a) in rim:
                    rim.remove((e, a))
                else:
                    rim.add((a, e))
        if len(rim) < 3 or len({a for a, _ in rim}) != len(rim):
            raise ValueError("端口球图可见面边界不唯一")
        faces = np.vstack((faces[~visible], [(a, e, i) for a, e in sorted(rim)]))
    return faces


def partition(
    sphere: np.ndarray, labels: np.ndarray
) -> tuple[list[list[int]], np.ndarray, np.ndarray]:
    """去掉各端盖，按跨端边中点与三方交点分配独立面片。返回新增点来源、三角索引和实例序号。"""
    # 球图封口后移除同一端口的面，参见 https://pmc.ncbi.nlm.nih.gov/articles/PMC4829359/ 。
    # 每条异色边仅分裂一次，两侧都引用同一顶点，不按位置近似配对。
    new: list[list[int]] = []
    splits: dict[tuple[int, int], int] = {}
    triangles: list[tuple[int, int, int]] = []
    owners: list[int] = []

    def middle(a: int, b: int) -> int:
        edge = (min(a, b), max(a, b))
        if edge not in splits:
            splits[edge] = len(sphere) + len(new)
            new.append([a, b])
        return splits[edge]

    for i, j, k in _hull(sphere).tolist():
        if labels[i] == labels[j] == labels[k]:
            continue
        sides = ((i, j, k), (j, k, i), (k, i, j))
        for a, b, c in sides:
            if labels[a] == labels[b]:
                u, v = middle(a, c), middle(b, c)
                triangles.extend(((a, b, v), (a, v, u), (u, v, c)))
                owners.extend((labels[a], labels[a], labels[c]))
                break
        else:
            center = len(sphere) + len(new)
            new.append([i, j, k])
            for a, b, c in sides:
                triangles.extend(((a, middle(a, b), center), (a, center, middle(c, a))))
                owners.extend((labels[a], labels[a]))
    return new, np.asarray(triangles), np.asarray(owners)
