"""用同一摄影投影的长轴残差驱动三维装配体弯曲，始终保留原有网格拓扑。"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from toolkits.studio_chat.craft_reference import contour_window
from toolkits.studio_chat.craft_silhouette import _sections, silhouette
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare
from toolkits.studio_chat.scene_raster import Frame, project

_CONTROLS = {"loft": "sections", "tube": "path", "patch": "grid", "mesh": "vertices"}


def _smooth(values: np.ndarray, weight: np.ndarray) -> np.ndarray:
    # 以二阶差分约束截面变化，保留整体倾斜，抑制细小亮点干扰。
    d = np.diff(np.eye(len(values)), 2, axis=0)
    penalty = (len(values) / 12) ** 4
    return np.linalg.solve(np.diag(weight) + penalty * (d.T @ d), values * weight)


@dataclass(frozen=True)
class _Field:
    """任意深度的点共用同一个束空间位移，水平或垂直主体只交换基轴。"""

    frame: Frame
    axis: int
    x: np.ndarray
    center: np.ndarray
    change: np.ndarray
    ratio: np.ndarray
    along: np.ndarray

    def screen(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        local = (points - self.frame.eye) @ self.frame.axes
        depth = local[:, 2:]
        if np.min(depth) <= 0.015:
            raise ValueError("控制点越过相机近面")
        plane = local[:, :2] * (2 * self.frame.focal / depth) * [1, -1] + [600, 350]
        return plane[:, [self.axis, 1 - self.axis]], depth

    def warp(self, points: np.ndarray, gain: float, shrink: float) -> tuple[np.ndarray, np.ndarray]:
        plane, depth = self.screen(points)
        u, v = plane.T
        k = 1 + shrink * np.interp(u, self.x, self.ratio - 1)
        du = gain * np.interp(u, self.x, self.along)
        dv = gain * np.interp(u, self.x, self.change) + (v - np.interp(u, self.x, self.center)) * (
            k - 1
        )
        shifted = np.column_stack([du, dv])[:, [self.axis, 1 - self.axis]]
        delta = shifted * [1, -1] * (depth / (2 * self.frame.focal))
        return points + delta @ self.frame.axes[:, :2].T, k


def _fit(frame: Frame, ref: Record) -> _Field | None:
    axis = int(ref["axis"] == "y")
    mask = frame.face.reshape(350, 600) >= 0
    if axis:
        mask = mask.T
    if not mask.any():
        return None
    rows = np.asarray(_sections(mask, 0, 0), float)
    target = np.asarray(ref["sections"], float)
    if min(len(rows), len(target)) < 8:
        return None
    x, low, high = rows.T
    u, top, bottom = target.T
    length = np.ptp(x)
    if (
        length < 36
        or not 0.65 < np.ptp(u) / length < 1.45
        or abs(x.mean() - u.mean()) > length * 0.25
    ):
        return None
    # 限制横向伸缩，避免短小附肢被拉长。按主轴同一比例匹配参考截面。
    aligned = np.interp(x, [x[0], x[-1]], [u[0], u[-1]])
    along = np.clip(aligned - x, -0.12 * length, 0.12 * length)
    width = high - low
    desired = np.interp(aligned, u, bottom - top)
    weight = np.clip(np.sqrt(np.minimum(desired, width) / np.median(width)), 0.35, 1)
    center = (low + high) * 0.5
    change = np.interp(aligned, u, (top + bottom) * 0.5) - center
    cap = min(0.26 * length, 0.65 * (bottom.max() - top.min()))
    lift = np.clip(_smooth(change, weight), -cap, cap)
    ratio = _smooth(np.clip(desired / width, 0.58, 1.16), weight)
    return _Field(frame, axis, x, _smooth(center, weight), lift, np.clip(ratio, 0.65, 1.1), along)


def _bend(spec: Record, field: _Field, gain: float, shrink: float) -> Record:
    result = deepcopy(spec)
    meshes = {m["id"]: m for m in result["meshes"]}
    seen = set()
    spine = 0.0
    for obj in result["objects"]:
        source = meshes[obj["mesh"]]
        position = np.asarray(obj["position"], float)
        origin = field.warp(position[None, :], gain, shrink)[0][0]
        obj["position"] = origin.tolist()
        key = _CONTROLS.get(source["type"])
        if not key:
            continue
        if obj["mesh"] in seen:
            raise ValueError("共享控制网需先独立化")
        seen.add(obj["mesh"])
        scale = np.asarray(obj.get("scale", [1, 1, 1]), float)
        rotation = _rotation(obj.get("rotation", [0, 0, 0])).astype(float)
        controls = np.asarray(source[key], float)
        rows = controls.reshape(-1, controls.shape[-1])
        # 先通过实例的非均匀缩放和旋转进入世界空间，再用新原点的逆变换写回局部网格。
        world = position + (rows[:, :3] * scale) @ rotation.T
        updated, ratio = field.warp(world, gain, shrink)
        rows[:, :3] = (updated - origin) @ rotation / scale
        if key == "sections":
            if len(rows) >= 4:
                spine = max(spine, float(np.ptp(field.screen(world)[0][:, 0])))
            # 截面与附属控制点按同一压缩趋势变化，端部原有零半径保持不变。
            rows[:, 3:] *= ratio[:, None]
        source[key] = controls.tolist()
    if spine < np.ptp(field.x) * 0.45:
        raise ValueError("缺少足够长的主体放样")
    return result


def fit_bend(spec: Record, reference: bytes, rect: list[float]) -> tuple[Record, Record]:
    """仅处理无重复阵列的长放样主体，候选均以同窗三维投影复测，无可靠改进则退回原稿。"""
    log: Record = {"changed": False, "trials": []}
    if (
        not reference
        or spec.get("arrays")
        or spec.get("motions")
        or not any(m["type"] == "loft" and len(m["sections"]) >= 4 for m in spec["meshes"])
    ):
        return spec, log
    window = contour_window(reference, rect)
    ref = silhouette(reference, window, spec)
    if not ref or ref["confidence"] < 0.56:
        return spec, log
    score = ref["error"]
    best = spec
    log.update(window=window, before=score, after=score, confidence=ref["confidence"])
    frame = project(*prepare({**spec, "width": 600, "height": 350, "samples": 1}))
    field = _fit(frame, ref)
    if field is None:
        return spec, log
    for gain, shrink in ((1.0, 0.9), (1.0, 0.0), (0.68, 0.5), (0.42, 0.25)):
        try:
            candidate = _bend(spec, field, gain, shrink)
            measured = silhouette(reference, window, candidate)
        except ValueError as exc:
            log["trials"].append({"rejected": str(exc)[:150]})
            continue
        if not measured:
            continue
        error = measured["error"]
        trial = {"gain": gain, "shrink": shrink, "error": error, "areaRatio": measured["areaRatio"]}
        log["trials"].append(trial)
        if error < score and error < ref["error"] - 0.003:
            score = error
            best = candidate
            log.update(changed=True, after=error, selected=trial)
    return best, log
