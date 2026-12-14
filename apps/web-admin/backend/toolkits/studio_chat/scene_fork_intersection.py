"""分叉非星形时的限额验算。每次只查同一分叉的真实三角面，不扫场景中其他物件。"""

import numpy as np


def _truncate(tri: np.ndarray, shared: np.ndarray, scale: np.ndarray) -> np.ndarray:
    # 两个三角形仅有一个共同顶点。若有其余交集，必有从该点出发的公共射线，
    # 两面沿射线至少都延伸到各自对边高度。切去小于该距离一半的尖点再查相交，
    # 既不把公共顶点当穿插，也不跳过可能互相覆盖的同顶点三角形。
    corner = tri[shared]
    side = tri[~shared].reshape(-1, 2, 3) - corner[:, None]
    return np.concatenate((side, side * scale[:, None, None]), axis=1)


def _separate(
    x: np.ndarray, y: np.ndarray, e: np.ndarray, f: np.ndarray, n: np.ndarray, m: np.ndarray
) -> None:
    # 分离轴包含两面法向、边边叉积和共面时的面内边法向。切掉尖点的新增边平行于原对边。
    axes = np.concatenate(
        (
            n[:, None],
            m[:, None],
            np.cross(e[:, :, None], f[:, None]).reshape(-1, 9, 3),
            np.cross(e, n[:, None]),
            np.cross(f, m[:, None]),
        ),
        axis=1,
    )
    axes /= np.maximum(np.linalg.norm(axes, axis=-1, keepdims=True), 1e-30)
    px = x @ axes.transpose(0, 2, 1)
    py = y @ axes.transpose(0, 2, 1)
    gap = np.maximum(px.min(axis=1) - py.max(axis=1), py.min(axis=1) - px.max(axis=1))
    if np.any(gap.max(axis=1) <= 1e-12):
        raise ValueError("分叉折返形成自交或重合三角面")


def check_pairs(vertices: np.ndarray, ids: np.ndarray, normals: np.ndarray) -> None:
    """沿重叠最少的坐标轴排序扫描，包围盒只用于剔除。超预算时求助重新设计。"""
    tris = vertices[ids].astype(float)
    low, high = tris.min(axis=1), tris.max(axis=1)
    starts = np.arange(1, len(ids) + 1)
    orders = np.argsort(low, axis=0, kind="stable")

    def counts(axis: int) -> np.ndarray:
        order = orders[:, axis]
        return np.searchsorted(low[order, axis], high[order, axis], side="right") - starts

    spans = [counts(axis) for axis in range(3)]
    axis = int(np.argmin([sp.sum() for sp in spans]))
    span = spans[axis]
    if span.sum() > 1_500_000:
        raise ValueError("分叉非星形相交检查超过候选预算，请减少回弯或过密分段")
    order = orders[:, axis]
    edges = np.roll(tris, -1, axis=1) - tris
    longest = np.linalg.norm(edges, axis=2).max(axis=1)
    altitude = np.linalg.norm(np.cross(edges[:, 0], edges[:, 1]), axis=1) / longest
    checked = 0
    # 场景原始上限为四万面。限制排序扫描的临时数组，避免在同一截面堆积大量候选。
    stride = min(128, max(1, 48_000 // max(1, int(span.max()))))
    for first in range(0, len(span), stride):
        batch = span[first : first + stride]
        base = np.repeat(np.arange(first, first + len(batch)), batch)
        offset = np.arange(len(base)) - np.repeat(batch.cumsum() - batch, batch)
        a, b = order[base], order[base + offset + 1]
        hit = ((low[a] <= high[b]) & (low[b] <= high[a])).all(axis=1)
        a, b = a[hit], b[hit]
        checked += len(a)
        if checked > 70_000:
            raise ValueError("分叉非星形相交检查超过精测预算")
        if len(a) > 8000:
            raise ValueError("分叉局部重叠过密，超过单批检查预算")
        common = ids[a, :, None] == ids[b, None, :]
        number = common.sum(axis=(1, 2))
        same = number == 2
        # 共边非共面时相交只可能在该边。共面而反向说明两面叠在同一侧。
        if np.any((normals[a[same]] * normals[b[same]]).sum(axis=1) < -1 + 1e-11):
            raise ValueError("分叉邻接三角形折叠重合")
        for shared in (False, True):
            mask = number == int(shared)
            if not mask.any():
                continue
            i, j = a[mask], b[mask]
            if shared:
                scale = (
                    0.25 * np.minimum(altitude[i], altitude[j]) / np.maximum(longest[i], longest[j])
                )
                x = _truncate(tris[i], common[mask].any(axis=2), scale)
                y = _truncate(tris[j], common[mask].any(axis=1), scale)
            else:
                origin = tris[i, :1]
                x, y = tris[i] - origin, tris[j] - origin
            _separate(x, y, edges[i], edges[j], normals[i], normals[j])
