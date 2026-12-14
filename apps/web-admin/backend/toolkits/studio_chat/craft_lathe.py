"""旋转实体的纵向曲率加密。仅使用原始剖面，不依赖镜头、题材或渲染分辨率。"""

from math import dist, isfinite

type _Point = tuple[float, float]


def _cross(a: _Point, b: _Point, p: _Point) -> float:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _simple(points: list[_Point]) -> bool:
    """双向剖面也可加密。检查非相邻线段相交、重叠、回头及渲染器的切线下限。"""
    closed = points[0] == points[-1]
    for i, (a, b) in enumerate(zip(points[:-1], points[1:], strict=True)):
        if dist(a, b) < 1e-8 or (a[0] == b[0] == 0):
            return False
        if i:
            prev = points[i - 1]
            if dist(prev, b) < 2e-8:
                return False
            if abs(_cross(prev, a, b)) <= 1e-12 * dist(prev, a) * dist(a, b) and (
                (a[0] - prev[0]) * (b[0] - a[0]) + (a[1] - prev[1]) * (b[1] - a[1]) < 0
            ):
                return False
        for j in range(i - 1):
            if closed and j == 0 and i == len(points) - 2:
                continue
            c, d = points[j], points[j + 1]
            if any(
                max(a[k], b[k]) < min(c[k], d[k]) or max(c[k], d[k]) < min(a[k], b[k])
                for k in (0, 1)
            ):
                continue
            if _cross(a, b, c) * _cross(a, b, d) <= 0 and _cross(c, d, a) * _cross(c, d, b) <= 0:
                return False
    return True


def _tangents(points: list[_Point]) -> tuple[list[_Point | None], set[int]]:
    """弧长参数下逐轴取保形调和斜率。极值不越界，锐角两侧不跨角传递切线。"""
    slopes = [
        ((b[0] - a[0]) / dist(a, b), (b[1] - a[1]) / dist(a, b))
        for a, b in zip(points[:-1], points[1:], strict=True)
    ]
    locked: set[int] = set()
    tangent: list[_Point | None] = [None] * len(points)
    for i in range(1, len(points) - 1):
        left, right = slopes[i - 1], slopes[i]
        cosine = left[0] * right[0] + left[1] * right[1]
        if cosine >= 1 - 1e-10 or cosine <= 0.5 or points[i][0] == 0:
            locked.update((i - 1, i))
            continue
        x, y = [2 * p * q / (p + q) if p * q > 0 else 0.0 for p, q in zip(left, right, strict=True)]
        tangent[i] = (x, y)
    return tangent, locked


def profile_levels(profile: list[list[float]]) -> list[list[list[float]]]:
    """返回最多四档递增剖面，每档含原始 [半径, 高度] 点，至多 64 圈。不可加密返回空。"""
    if not isinstance(profile, list) or not 3 <= len(profile) < 64:
        return []
    if any(
        not isinstance(pair, list)
        or len(pair) != 2
        or any(type(x) not in (int, float) or abs(x) > 10000 or not isfinite(x) for x in pair)
        or pair[0] < 0
        for pair in profile
    ):
        return []
    points = [(p[0], p[1]) for p in profile]
    if not _simple(points):
        return []
    tangents, locked = _tangents(points)

    # 每档仍从原曲线求值，不逐级重拟合。坐标斜率限制到相邻弦斜率的两倍，
    # 两端任一坐标相等时该分量始终恒定，圆柱、平底和台阶不会鼓包。
    def sample(i: int, u: float) -> _Point:
        a, b = points[i], points[i + 1]
        length = dist(a, b)
        left, right = tangents[i], tangents[i + 1]
        result = []
        for k in (0, 1):
            chord = b[k] - a[k]
            first = left[k] * length if left else chord
            last = right[k] * length if right else chord
            value = (
                a[k] + u * chord + u * (1 - u) * ((1 - u) * (first - chord) - u * (last - chord))
            )
            result.append(max(min(a[k], b[k]), min(max(a[k], b[k]), value)))
        return result[0], result[1]

    path = [(float(i), p) for i, p in enumerate(points)]
    levels = []
    for _ in range(4):
        splits = []
        for (s, a), (t, b) in zip(path[:-1], path[1:], strict=True):
            i = int(s)
            if i in locked:
                continue
            middle = (s + t) * 0.5
            point = sample(i, middle - i)
            # 弯曲误差使用垂直弦高，不能因同一条直线上的非匀速采样消耗面数。
            deviation = abs(_cross(a, b, point)) / dist(a, b)
            if point[0] > 0 and deviation > max(1e-8, 1e-5 * dist(a, b)):
                splits.append((deviation, middle, point))
        if not splits:
            break
        path.extend((u, p) for _, u, p in sorted(splits, reverse=True)[: 64 - len(path)])
        path.sort()
        refined = [p for _, p in path]
        if not _simple(refined):
            break
        levels.append([[r, y] for r, y in refined])
        if len(path) == 64:
            break
    return levels
