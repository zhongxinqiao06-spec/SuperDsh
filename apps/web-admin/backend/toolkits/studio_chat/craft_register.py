"""对参考剪影做相似配准，只调整三维装配体根变换，不复制图像或编辑渲染像素。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_reference import contour_window
from toolkits.studio_chat.craft_silhouette import _components, silhouette
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest
from toolkits.studio_chat.scene_raster import project


def _transform(spec: Record, source: np.ndarray, target: np.ndarray, ratio: float) -> Record:
    result = deepcopy(spec)
    plane = Projection(Camera.model_validate(spec["camera"]))
    before = np.array(plane.world([*source, 20.0]))
    after = np.array(plane.world([*target, 20.0]))
    for item in [*result["objects"], *result.get("arrays", [])]:
        item["position"] = (after + (np.asarray(item["position"]) - before) * ratio).tolist()
        for field in ("scale", "step", "rowStep"):
            if field == "scale" or field in item:
                item[field] = (np.asarray(item.get(field, [1, 1, 1])) * ratio).tolist()
    return result


def register(task: CreativeSession, spec: Record, rect: list[float]) -> Record:
    """用质心与主轴尺度拟合，整组等比变换，分别实拍复验。保持重复件和附件的相对关系。"""
    if not task.reference or spec.get("motions"):
        return spec
    window = contour_window(task.reference, rect)
    initial = silhouette(task.reference, window, spec)
    if not initial or initial["confidence"] < 0.62 or len(initial["sections"]) < 8:
        return spec
    frame = project(*prepare_rest({**spec, "width": 600, "height": 350, "samples": 1}))
    mask = frame.face.reshape(350, 600) >= 0
    islands = _components(mask)
    if not islands or islands[0].sum() < max(mask.sum() * 0.6, 80):
        return spec
    yy, xx = np.nonzero(islands[0])
    source = np.column_stack((2 * xx + 1, 2 * yy + 1))
    axis = int(initial["axis"] == "y")
    t, low, high = np.array(initial["sections"], float).T
    weights = (high - low) * np.gradient(t)
    if min(weights) <= 0:
        return spec
    center = np.average(np.column_stack((t, (low + high) / 2)), axis=0, weights=weights)[
        [axis, 1 - axis]
    ]
    initial_center = source.mean(axis=0)
    size = max(1.0, float(np.ptp(source[:, axis])))
    ratio = float((t[-1] - t[0] + np.median(np.diff(t))) / size)
    if not 0.68 <= ratio <= 1.52 or np.linalg.norm(initial_center - center) > size * 0.42:
        return spec
    best, loss = spec, initial["error"]
    trials = []
    # 一次等比拟合后，局部探索偏差。孤立亮点与远离主体的装饰不决定配准中心。
    for scale in dict.fromkeys([ratio, 1.0, (1 + ratio) / 2]):
        for fraction in (1.0, 0.75):
            move = initial_center + (center - initial_center) * fraction
            try:
                alt = _transform(spec, initial_center, move, scale)
                sample = silhouette(task.reference, window, alt)
                if not sample:
                    continue
                view = project(*prepare_rest({**alt, "width": 240, "height": 140, "samples": 1}))
                hit = view.face.reshape(140, 240) >= 0
                if hit[[0, -1], :].any() or hit[:, [0, -1]].any():
                    continue
            except ValueError:
                continue
            trial = {"center": move.tolist(), "scale": scale, "error": sample["error"]}
            trials.append(trial)
            if sample["error"] < loss - 0.001:
                loss = sample["error"]
                best = alt
    task.save(
        "registration",
        {"trials": trials, "before": initial["error"], "after": loss, "changed": best is not spec},
    )
    return best


def refine_pose(task: CreativeSession, spec: Record, rect: list[float], plan: Record) -> Record:
    """接合与弯曲后用同一参考窗口再次搜索整体相似变换，不改动相对装配或动效。"""
    from toolkits.studio_chat.craft_inspection import guard_form, inspect_form

    if not task.reference or spec.get("motions"):
        return spec
    ref = task.reference
    window = contour_window(ref, rect)
    row = silhouette(ref, window, spec)
    if not row or row["confidence"] < 0.62 or row["error"] < 0.05:
        return spec
    x, y, r, b = row["bounds"]
    pivot = np.array([(x + r) / 2, (y + b) / 2])
    sizes = np.array([r - x, b - y])
    best = spec
    score = row["error"]
    evidence: Record = {"before": score, "trials": []}
    # 在较粗尺度同时平移或缩放，随后逐轴缩小步长。每个候选都经完整三维投影。
    for fraction in (0.085, 0.043, 0.022):
        base = best
        for a, d, s in ((-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, 1), (0, 0, -1)):
            move = np.array([a, d]) * fraction * sizes
            try:
                candidate = _transform(base, pivot, pivot + move, 1 + s * fraction)
                measurement = silhouette(ref, window, candidate)
            except ValueError:
                continue
            if not measurement:
                continue
            loss = measurement["error"]
            evidence["trials"].append(
                {"offset": move.tolist(), "scale": 1 + s * fraction, "loss": loss}
            )
            if loss < score - 0.001:
                best, score = candidate, loss
    blocked = []
    if best is not spec:
        initial = inspect_form(spec, plan, ref, rect)
        after = inspect_form(best, plan, ref, rect)
        blocked = guard_form(initial, after)
        if any(
            a["relative"] <= 0.005 < b["relative"]
            for a, b in zip(initial["joints"], after["joints"], strict=True)
        ):
            blocked.append("新增静态接触超差")
        if any(
            r["projected"] >= 5 and s["projected"] == 0
            for r, s in zip(initial["front"]["objects"], after["front"]["objects"], strict=True)
        ):
            blocked.append("主体实例移出画框")
        if blocked:
            best, score = spec, row["error"]
    task.save(
        "pose-audit", {**evidence, "changed": best is not spec, "after": score, "blockers": blocked}
    )
    return best
