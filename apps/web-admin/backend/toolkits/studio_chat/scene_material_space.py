"""焊接保持各件身份与几何索引，同材质的连续域共享纹理原点、轴和随机相位。"""

import numpy as np

from toolkits.studio_chat.scene_geometry import Floats, Geometry, Indices, Scene, _build, _rotation


def material_frames(scene: Scene, rest: Geometry | None) -> Indices:
    """仅合并显式共环和共根连接。不把接触、同材质的独立件、文字和局部放射纹混在一起。"""
    parent = np.arange(len(scene.objects), dtype=np.int32)
    if rest is None or not (scene.seams or scene.forks):
        return parent
    by_id = {o.id: i for i, o in enumerate(scene.objects)}
    eligible = {
        m.id for m in scene.materials if m.surface and m.surface.kind not in ("label", "radial")
    }
    links = [[s.left, s.right] for s in scene.seams] + [
        [p.id for p in f.ports] for f in scene.forks
    ]
    touched: set[int] = set()
    for link in links:
        selected: dict[str, int] = {}
        for name in link:
            i = by_id[name]
            material = scene.objects[i].material
            if material not in eligible:
                continue
            other = selected.setdefault(material, i)
            if other != i:
                touched.update((i, other))
                parent[parent == parent[i]] = parent[other]
    # 选择几何跨度最大的实例为坐标基准，避免首尾小件导致缩放失真。相同跨度按稳定身份破平。
    for group in {int(parent[i]) for i in touched}:
        members = np.flatnonzero(parent == group)

        def rank(idx: int) -> tuple[float, str]:
            start, end = np.searchsorted(rest.owner, [idx, idx + 1])
            vertices = rest.triangles[start:end].reshape(-1, 3)
            return (-float(np.linalg.norm(np.ptp(vertices, axis=0))), scene.objects[idx].id)

        parent[members] = min(members.tolist(), key=rank)
    return parent


def band_extents(
    scene: Scene, rest: Geometry | None, frames: Indices
) -> dict[int, tuple[float, float]]:
    """共用接缝的各段按整个连续域量取高度，独立阵列则按每份实例各自量取。"""
    paints = {m.id for m in scene.materials if m.surface and m.surface.kind == "band"}
    bounds: dict[int, tuple[float, float]] = {}
    if rest is None or not paints:
        return bounds
    starts = np.searchsorted(rest.owner, np.arange(len(scene.objects) + 1))
    for i, obj in enumerate(scene.objects):
        if obj.material not in paints:
            continue
        anchor = int(frames[i])
        frame = scene.objects[anchor]
        points = rest.triangles[starts[i] : starts[i + 1]]
        offset = points - np.asarray(frame.position, np.float32)
        y = offset @ _rotation(frame.rotation)[:, 1] / frame.scale[1]
        low, high = bounds.get(anchor, (float("inf"), -float("inf")))
        bounds[anchor] = min(low, float(y.min())), max(high, float(y.max()))
    return bounds


def pattern_frames(
    scene: Scene, rest: Geometry | None, frames: Indices
) -> dict[int, tuple[Floats, Floats]]:
    """为非单位旋转体、放样体计算世界原点和沿局部轴的实际尺寸，仅供重复纹理使用。

    同材质焊接段在共享参考系下合并边界，阵列副本则分别绑定。CPU 采样和漫游顶点
    从同一静止几何取值，不能按动画后的包围盒或当前可见区域伸缩图案。
    """
    paints = {
        m.id
        for m in scene.materials
        if m.surface and m.surface.kind in {"stripes", "grid", "dots", "grain"}
    }
    if not paints:
        return {}
    shapes = {m.id: m for m in scene.meshes if m.type in {"lathe", "loft", "tube"}}
    chosen = {
        int(frames[i])
        for i, o in enumerate(scene.objects)
        if o.material in paints and o.mesh in shapes
    }
    if not chosen:
        return {}
    starts = np.searchsorted(rest.owner, np.arange(len(scene.objects) + 1)) if rest else None
    bounds: dict[int, tuple[Floats, Floats]] = {}
    templates: dict[str, tuple[Floats, Floats]] = {}
    for i, obj in enumerate(scene.objects):
        anchor = int(frames[i])
        if anchor not in chosen:
            continue
        frame = scene.objects[anchor]
        if rest is None:
            # 无全景几何的独立材质测试没有共环映射，按网格模板复用局部边界。
            if obj.mesh not in templates:
                points = _build(shapes[obj.mesh])[0].reshape(-1, 3)
                templates[obj.mesh] = (points.min(0), points.max(0))
            bounds[anchor] = templates[obj.mesh]
            continue
        assert starts is not None
        offset = rest.triangles[starts[i] : starts[i + 1]].reshape(-1, 3) - np.asarray(
            frame.position, np.float32
        )
        local: Floats = np.divide(offset @ _rotation(frame.rotation), frame.scale, dtype=np.float32)
        lo, hi = local.min(0), local.max(0)
        if anchor in bounds:
            lower, upper = bounds[anchor]
            lo, hi = np.minimum(lower, lo), np.maximum(upper, hi)
        bounds[anchor] = (lo, hi)
    result: dict[int, tuple[Floats, Floats]] = {}
    for anchor, (lo, hi) in bounds.items():
        if np.max(abs(lo + 0.5)) < 1e-5 and np.max(abs(hi - 0.5)) < 1e-5:
            continue
        frame = scene.objects[anchor]
        scale = np.asarray(frame.scale, np.float32)
        center = (lo + hi) * 0.5 * scale
        origin: Floats = np.add(
            frame.position, _rotation(frame.rotation) @ center, dtype=np.float32
        )
        result[anchor] = (origin, np.where(hi - lo > 1e-6, hi - lo, 1) * scale)
    return result
