"""CPU 透明表面合成。按屏幕分块限制排序工作集，沿每条视线独立计算透射率。"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from toolkits.studio_chat.scene_geometry import Floats, Indices, Scene
from toolkits.studio_chat.scene_raster import Frame, fragments, raster_bounds


def opacity_table(scene: Scene) -> Floats | None:
    """实例展开后按所有权索引取材质。纯不透明场景无需透明通道。"""
    if all(m.opacity == 1 for m in scene.materials):
        return None
    values = {m.id: m.opacity for m in scene.materials}
    return np.array([values[obj.material] for obj in scene.objects], np.float32)


@dataclass(frozen=True)
class ParticleBatch:
    """仅保留未被不透明面遮挡的粒子采样，在叠加前按各自真实深度求透射率。"""

    pixels: Indices
    depth: Floats
    radiance: Floats


def _sort_key(pixels: Indices, depth: Floats) -> np.ndarray:
    # 正浮点的位序与数值大小一致。高位为屏幕位置、低位为倒序深度。
    return (pixels.astype(np.uint64) << 32) | ~depth.astype(np.float32, copy=False).view(np.uint32)


@dataclass(frozen=True)
class Stack:
    """同一像素的交点连续排列。weight 已乘以前方各层的透射率，through 为剩余透射率。"""

    pixels: Indices
    face: Indices
    depth: Floats
    weight: Floats
    first: Indices
    through: Floats

    def attenuate(self, particles: list[ParticleBatch], opacity: Floats, view: Frame) -> None:
        """用深度有序片元的前缀透射率，计算粒子到镜头之间实际穿过的表面。"""
        if not particles:
            return
        keys = _sort_key(self.pixels, self.depth)
        trans = self.weight / opacity[view.visible.owner[self.face]] - self.weight
        for batch in particles:
            ids = np.flatnonzero(
                (batch.pixels >= self.pixels[0]) & (batch.pixels <= self.pixels[-1])
            )
            if not len(ids):
                continue
            order = (
                np.searchsorted(keys, _sort_key(batch.pixels[ids], batch.depth[ids]), side="right")
                - 1
            )
            keep = (order >= 0) & (self.pixels[order] == batch.pixels[ids])
            batch.radiance[ids[keep]] *= trans[order[keep], None]


def _tiles(lo: Indices, hi: Indices, width: int, height: int) -> Iterator[tuple[Indices, Indices]]:
    # 对超预算分块做二分；即使整屏被多层覆盖也不分配全尺寸多层缓冲。
    bounds = [(0, 0, width, height)]
    while bounds:
        x, y, w, h = bounds.pop()
        origin = np.maximum(lo, np.array([x, y], np.int32))
        limit = np.minimum(hi, np.array([x + w, y + h], np.int32))
        dims = np.maximum(0, limit - origin)
        count = int((dims[:, 0] * dims[:, 1]).sum(dtype=np.int64))
        if count > 262144 and max(w, h) > 1:
            if w > h:
                bounds.extend([(x, y, w // 2, h), (x + w // 2, y, w - w // 2, h)])
            else:
                bounds.extend([(x, y, w, h // 2), (x, y + h // 2, w, h - h // 2)])
        elif count:
            yield origin, dims


def stacks(view: Frame, opacity: Floats) -> Iterator[Stack]:
    """逐像素排序，丢弃位于不透明几何或水面后的交点。封闭曲面的前后表面分别贡献。"""
    faces = np.flatnonzero(opacity[view.visible.owner] < 1).astype(np.int32)
    if not len(faces):
        return
    points = view.projected[faces]
    lo, hi = raster_bounds(points, view.width, view.height)
    for minimum, dims in _tiles(lo, hi, view.width, view.height):
        parts = []
        for pixels, depth, idx in fragments(points, view.width, minimum, dims):
            take = depth > view.depth[pixels]
            if take.any():
                parts.append((pixels[take], depth[take], faces[idx[take]]))
        if not parts:
            continue
        pixels, depth, indices = (np.concatenate(part) for part in zip(*parts, strict=True))
        owners = view.visible.owner[indices]
        # 共享三角形边上的双重命中只能合成一次，否则玻璃对角线上会出现接缝。
        order = np.lexsort((owners, -depth, pixels))
        px = pixels[order]
        z = depth[order]
        obj = owners[order]
        duplicate = (
            (px[1:] == px[:-1]) & (obj[1:] == obj[:-1]) & (abs(z[1:] - z[:-1]) < z[1:] * 2e-6)
        )
        order = order[np.r_[True, ~duplicate]]
        px = pixels[order]
        face = indices[order]
        alpha = opacity[owners[order]]
        first = np.flatnonzero(np.r_[True, px[1:] != px[:-1]]).astype(np.int32)
        # 在对数域做分段前缀积，避免长序列下溢；每个像素的首层都从透射率 1 开始。
        logs = np.empty(len(alpha) + 1, np.float64)
        logs[0] = 0
        np.cumsum(np.log1p(-alpha.astype(np.float64)), out=logs[1:])
        ends = np.r_[first[1:], np.int32(len(alpha))]
        prefix = logs[:-1] - np.repeat(logs[first], ends - first)
        weights = (alpha * np.exp(prefix)).astype(np.float32)
        through = np.exp(logs[ends] - logs[first]).astype(np.float32)
        yield Stack(px, face, depth[order], weights, first, through)
