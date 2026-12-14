"""复用成图光栅器测量遮挡。仅统计实际投影，不用重叠包围框代替交点。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Floats, Indices, prepare
from toolkits.studio_chat.scene_raster import Frame, fragments, project, raster_bounds
from toolkits.studio_chat.scene_transparency import _tiles, opacity_table, stacks


def _glass(view: Frame, alpha: Floats, front: Indices, light: NDArray[np.float64]) -> Floats:
    """统计到透明物件首个交点前的通光量，同时保留到不透明面前的剩余光。"""
    through = np.ones_like(view.depth)
    for stack in stacks(view, alpha):
        owners = view.visible.owner[stack.face]
        pixels = stack.pixels[stack.first]
        front[pixels] = owners[stack.first]
        through[pixels] = stack.through
        # 封闭外壳前后都会透光，但审核外壳自身时同一像素只看离镜头最近的表面。
        # 透明栈已按像素和深度排序，用首个序号还原命中前的累计透射率。
        key = stack.pixels * len(alpha) + owners
        _, first = np.unique(key, return_index=True)
        ids = owners[first]
        light += np.bincount(ids, weights=stack.weight[first] / alpha[ids], minlength=len(alpha))
    return through


def _check_ids(names: list[str], ids: set[str]) -> None:
    if not isinstance(ids, set) or len(ids) > len(names) or ids.difference(names):
        raise ValueError("遮挡测量需要已展开的物件 ID")


def occlusion_report(spec: Record, ids: set[str], *, width: int = 240, height: int = 140) -> Record:
    """在同一时刻和机位检查展开后的指定实例，其他实例仍然参与遮挡。

    projected 是孤立物件在画幅内的像素数，visible 是实物和水面未遮住的像素数。
    transmission 是到自身首个表面前的通光量除以 projected，完全出框时记零。
    阻挡按最近不透明面归因，无实心遮挡时才记前方最近的透明层。水面记为 @water。
    """
    scene, geometry = prepare({**spec, "width": width, "height": height, "samples": 1})
    names = [obj.id for obj in scene.objects]
    _check_ids(names, ids)
    if not ids:
        return {"objects": []}
    alpha = opacity_table(scene)
    view = project(scene, geometry, opacity=alpha)
    return frame_occlusion(view, names, ids, alpha)


def frame_occlusion(view: Frame, names: list[str], ids: set[str], alpha: Floats | None) -> Record:
    """复用同一机位的单样本深度缓冲，仅补算独立投影，透明栈仍按真实材质计算。"""
    width, height = view.width, view.height
    count = len(names)
    _check_ids(names, ids)
    if not ids:
        return {"objects": []}
    selected = np.array([name in ids for name in names], dtype=bool)
    solid = view.face.copy()
    hit = solid >= 0
    solid[hit] = view.visible.owner[solid[hit]]
    front = solid.copy()
    light = np.zeros(count, np.float64)
    through = _glass(view, alpha, front, light) if alpha is not None else None
    visible = np.zeros(count, np.int64)
    projected = np.zeros(count, np.int64)
    blocked = np.zeros((count, count + 1), np.int32)

    targets = selected[view.visible.owner]
    triangles = view.projected[targets]
    owner = view.visible.owner[targets]
    lo, hi = raster_bounds(triangles, width, height)
    # 整组实例只做一次附加投影。瓦片之间的像素不相交，避免按物件分配整屏深度图。
    for origin, dims in _tiles(lo, hi, width, height):
        chunks = [
            (px, z, owner[f]) for px, z, f in fragments(triangles, width, origin, dims) if len(px)
        ]
        if not chunks:
            continue
        px, z, obj = (np.concatenate(chunk) for chunk in zip(*chunks, strict=True))
        # 像素地址和展开实例编号的乘积受场景上限约束，可装入 int32。
        key = px * count + obj
        order = np.lexsort((-z, key))
        first = order[np.r_[True, np.diff(key[order]) != 0]]
        px, z, obj = px[first], z[first], obj[first]
        direct = solid[px] == obj
        seen = direct.copy()
        if alpha is not None:
            seen |= (alpha[obj] < 1) & (z > view.depth[px])
        projected += np.bincount(obj, minlength=count)
        visible += np.bincount(obj[seen], minlength=count)
        light += np.bincount(
            obj[direct], weights=None if through is None else through[px[direct]], minlength=count
        )
        obstacle = np.where(seen, front[px], solid[px])
        obstacle[obstacle == -2] = count
        covered = (obstacle != obj) & (obstacle >= 0)
        np.add.at(blocked, (obj[covered], obstacle[covered]), 1)

    labels = [*names, "@water"]
    rows = []
    for i, name in enumerate(names):
        if not selected[i]:
            continue
        obstructions = sorted(
            np.flatnonzero(blocked[i]), key=lambda j: (-int(blocked[i, j]), labels[j])
        )
        rows.append(
            {
                "id": name,
                "projected": int(projected[i]),
                "visible": int(visible[i]),
                "transmission": round(min(1.0, float(light[i]) / max(1, int(projected[i]))), 6),
                "blockers": [
                    {
                        "id": labels[j],
                        "pixels": int(blocked[i, j]),
                        "opacity": 1.0
                        if j == count or alpha is None
                        else round(float(alpha[j]), 6),
                    }
                    for j in obstructions
                ],
            }
        )
    return {"objects": rows}


def occlusion_summary(spec: Record, required: list[str]) -> Record:
    """仅供已校验并展开的静帧工具候选。独立采样不能替代原分辨率的可见性验收。"""
    ids = {obj["id"] for obj in spec["objects"]}
    if not ids:
        return {"available": False, "reason": "empty_scene", "objects": []}
    width, height = spec["width"], spec["height"]
    # 极窄长图由短边最小合法尺寸约束，宁可保留更多长边采样，也不把画面挤成方形。
    scale = min(1.0, max(240 / max(width, height), 64 / min(width, height)))
    width, height = round(width * scale), round(height * scale)
    sample = {"width": width, "height": height}
    try:
        rows: list[Record] = occlusion_report(spec, ids, **sample)["objects"]
    except ValueError as error:
        # 边界取整可能让探针的重叠量超过光栅器预算。只降级这种已知的采样失败，
        # 不吞掉实例引用、几何或配置错误，也不回传内部异常或用户内容。
        if not str(error).startswith("场景过度重叠"):
            raise
        return {
            "available": False,
            "reason": "sample_overlap_limit",
            "sample": sample,
            "objects": [],
        }

    def loss(row: Record) -> tuple[float, int, str]:
        return (-(1 - row["transmission"]) * row["projected"], -row["projected"], row["id"])

    # 最多八个实例。先放工作稿点名的对象，再交替取损失面积和投影面积靠前者。
    # 防止场景中一块遮挡物盖住一排小零件时，只能看到这些零件而看不到前景。
    selected: dict[str, Record] = {}
    priority = set(required)
    for row in sorted((r for r in rows if r["id"] in priority), key=loss):
        if len(selected) == 8:
            break
        selected[row["id"]] = row
    on_screen = [row for row in rows if row["projected"]]
    for pair in zip(
        sorted(on_screen, key=loss),
        sorted(on_screen, key=lambda r: (-r["projected"], r["id"])),
        strict=True,
    ):
        for row in pair:
            if len(selected) == 8:
                break
            selected[row["id"]] = row
        if len(selected) == 8:
            break
    return {
        "available": True,
        "sample": sample,
        "meaning": (
            "采样像素。projected 为单独投影，零可能出框或过细。visible 为未被实心体和水面挡住的像素。"
            "transmission 为到达自身前的透射量除以投影面积，不含自身透明度。"
            "blockers 优先归因实心体或 @water 水面，否则记最近透明层。"
        ),
        "omitted": len(rows) - len(selected),
        "objects": [
            {
                **row,
                "blockers": row["blockers"][:2],
                "omittedBlockers": max(0, len(row["blockers"]) - 2),
            }
            for row in selected.values()
        ],
    }
