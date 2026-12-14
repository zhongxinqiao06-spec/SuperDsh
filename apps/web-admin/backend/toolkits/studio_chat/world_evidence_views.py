"""同一首帧三机位的逐件投影和遮挡分解。可见贡献与独立投影都计算多层透射。"""

from base64 import b64decode, b64encode
from math import atan2, degrees

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Geometry, Scene
from toolkits.studio_chat.scene_raster import Frame, project
from toolkits.studio_chat.scene_transparency import opacity_table, stacks

WIDTH, HEIGHT = 288, 168


def _layers(
    frame: Frame, alpha: np.ndarray | None, owners: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回逐件贡献、几何前景归属以及主体可见像素。最近遮挡物只作定位提示。"""
    front = (
        np.where(frame.face >= 0, frame.visible.owner[frame.face.clip(min=0)], frame.face)
        if len(frame.visible.owner)
        else frame.face.copy()
    )
    visible = np.zeros(len(front), bool)
    trans = np.ones(len(front), np.float32)
    counts = np.zeros(len(owners))
    opaque = frame.face >= 0
    if alpha is not None:
        for layer in stacks(frame, alpha):
            ids = frame.visible.owner[layer.face]
            first = layer.pixels[layer.first]
            front[first] = ids[layer.first]
            trans[first] = layer.through
            counts += np.bincount(ids, weights=layer.weight, minlength=len(counts))
            visible[layer.pixels[owners[ids] & (layer.weight > 1e-5)]] = True
    ids = frame.visible.owner[frame.face[opaque]]
    counts += np.bincount(ids, weights=trans[opaque], minlength=len(counts))
    visible[opaque] |= owners[ids] & (trans[opaque] > 1e-5)
    return counts, front, visible


def _profile(mask: np.ndarray) -> Record:
    """图像坐标向右、向上为正。主轴无头尾语义，近圆轮廓不报告不稳定的角度。"""
    y, x = np.nonzero(mask.reshape(HEIGHT, WIDTH))
    if not len(x):
        return {"axisDeg": None, "widthProfile": [], "center": None, "fill": 0}
    xy = np.stack([x, -y], axis=1)
    center = xy.mean(axis=0)
    xy = xy - center
    eigen, axes = np.linalg.eigh(xy.T @ xy)
    axis = axes[:, 1]
    # 竖向物体朝上分箱，横向物体朝右分箱。
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    angle = degrees(atan2(axis[1], axis[0]))
    parallel = xy @ axis
    lateral = xy @ axes[:, 0]
    length = float(np.ptp(parallel) + 1)
    bins = np.floor(5 * (parallel - parallel.min()) / length).astype(int)
    bands = [lateral[bins == k] for k in range(5)]
    return {
        "axisDeg": round(angle, 1) if len(x) >= 12 and eigen[1] > 1.3 * eigen[0] else None,
        "widthProfile": [round(float(np.ptp(b) + 1) / length, 3) if b.size else 0 for b in bands],
        "center": [round(float(center[0]), 2), round(float(-center[1]), 2)],
        "fill": round(len(x) / float((np.ptp(x) + 1) * (np.ptp(y) + 1)), 4),
    }


def _pack(mask: np.ndarray) -> str:
    return b64encode(np.packbits(mask).tobytes()).decode("ascii")


def _unpack(encoded: str) -> np.ndarray:
    data = np.frombuffer(b64decode(encoded, validate=True), dtype=np.uint8)
    if data.size != WIDTH * HEIGHT // 8:
        raise ValueError("无效的主体轮廓尺寸")
    return np.unpackbits(data).reshape(HEIGHT, WIDTH)


def _normalized(mask: np.ndarray) -> np.ndarray:
    # 仅消去画面平移和等比缩放，不旋转、不翻转。保留长宽比例与朝向变化。
    y, x = np.nonzero(mask)
    side = max(np.ptp(x), np.ptp(y)) + 1
    step = ((np.arange(96) + 0.5) / 96 - 0.5) * side
    row = np.floor(step + (y.min() + y.max() + 1) / 2).astype(int)
    col = np.floor(step + (x.min() + x.max() + 1) / 2).astype(int)
    # 越界部分用空白补齐，避免边缘像素被拉成竖条。
    valid = ((row >= 0) & (row < HEIGHT))[:, None] & ((col >= 0) & (col < WIDTH))
    return mask[row.clip(0, HEIGHT - 1)[:, None], col.clip(0, WIDTH - 1)] & valid


def _iou(left: np.ndarray, right: np.ndarray) -> float | None:
    union = np.count_nonzero(left | right)
    return round(np.count_nonzero(left & right) / union, 5) if union else None


def view_delta(first: Record, second: Record) -> Record:
    """相机与时刻一致时才允许比较投影，对无向主轴按 180 度取模。"""
    a, b = first["axisDeg"], second["axisDeg"]
    left, right = _unpack(first["mask"]), _unpack(second["mask"])
    return {
        "iou": _iou(left, right),
        "shapeIou": _iou(_normalized(left), _normalized(right))
        if min(left.sum(), right.sum()) >= 12
        else None,
        "visibleIou": _iou(_unpack(first["visibleMask"]), _unpack(second["visibleMask"])),
        "axisChangeDeg": round(abs((b - a + 90) % 180 - 90), 1)
        if a is not None and b is not None
        else None,
        "pixels": [first["pixels"], second["pixels"]],
        "effective": [first["effective"], second["effective"]],
    }


def measure_view(scene: Scene, geo: Geometry, indices: list[int], parts: list[Record]) -> Record:
    """用完整场景确定可见贡献，再保持相机不动移除遮挡物，单独投影每个构件。"""
    selected = np.zeros(len(scene.objects), bool)
    selected[indices] = True
    alpha = opacity_table(scene)
    frame = project(scene, geo, opacity=alpha)
    actual, front, visible = _layers(frame, alpha, selected)
    bare = scene.model_copy(update={"effects": None})
    masks = np.zeros((len(indices), len(front)), bool)
    possible = np.zeros(len(parts))
    for j, owner in enumerate(indices):
        choose = geo.owner == owner
        component = Geometry(geo.triangles[choose], geo.normals[choose], geo.owner[choose])
        if alpha is None or alpha[owner] == 1:
            single = project(bare, component)
            masks[j] = single.face >= 0
            possible[j] = masks[j].sum()
        else:
            single = project(bare, component, opacity=alpha)
            counts, _, masks[j] = _layers(single, alpha, selected)
            possible[j] = counts[owner]
    layers = masks.sum(axis=0)
    union = layers > 0
    total = int(union.sum())
    if total:
        y, x = np.nonzero(union.reshape(HEIGHT, WIDTH))
        lo, span = [x.min(), y.min()], [np.ptp(x) + 1, np.ptp(y) + 1]
    for j, owner in enumerate(indices):
        mask = masks[j]
        size = int(mask.sum())
        exposure = min(1.0, actual[owner] / possible[j]) if possible[j] else None
        center = None
        if size:
            y, x = np.nonzero(mask.reshape(HEIGHT, WIDTH))
            center = np.round(
                ([x.mean() + 0.5, y.mean() + 0.5] - np.asarray(lo)) / span, 3
            ).tolist()
        blocker = None
        blocked = front[mask & (front != owner) & (front != -1)]
        if blocked.size and exposure is not None and exposure < 0.95:
            index = int(np.bincount(blocked + 2).argmax()) - 2
            blocker = scene.objects[index].id if index >= 0 else "水面"
        parts[j]["views"].append(
            {
                "pixels": size,
                "share": round(size / max(1, total), 5),
                "center": center,
                "exclusive": int(np.count_nonzero(mask & (layers == 1))),
                "effective": round(float(actual[owner]), 2),
                "visibility": round(float(exposure), 4) if exposure is not None else None,
                "occludedBy": blocker,
            }
        )
    return {
        "camera": scene.camera.model_dump(),
        "pixels": total,
        "effective": round(float(actual[selected].sum()), 2),
        "mask": _pack(union),
        "visibleMask": _pack(visible),
        **_profile(union),
    }
