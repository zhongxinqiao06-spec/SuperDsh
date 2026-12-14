"""以分区统计校准远景大气和光照，所有机位仍共享同一个几何世界。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.craft_balance import _regions
from toolkits.studio_chat.craft_exposure import _rgb
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_raster import project


def match_depth(task: CreativeSession, spec: Record, hero: Record) -> Record:
    """从真实深度分位估计远近色差。主物误差或全图误差明显恶化时拒绝自动替换。"""
    ref = task.reference
    if not ref or not spec.get("effects", {}).get("fog"):
        return spec
    probe = {**spec, "width": 384, "height": 224, "samples": 1}
    ids = {o.id for o in prepare_rest(hero)[0].objects}
    mask, _ = _regions(probe, ids)
    view = project(*prepare_rest(probe))
    background = (view.face >= 0) & ~mask
    if background.sum() < 1500 or mask.sum() < 80:
        return spec
    far = background & (view.depth < np.quantile(view.depth[background], 0.22))
    if far.sum() < 350:
        return spec
    wanted = _rgb(ref).reshape(-1, 3)
    best = spec
    trials = []

    def evaluate(current: Record) -> tuple[np.ndarray, float, float]:
        image = render_scene({**current, "width": 384, "height": 224, "samples": 1})
        values = _rgb(image).reshape(-1, 3)
        score = reference_distance(ref, image)["total"]
        detail = float(np.mean(np.abs(values[mask] - wanted[mask])) / 255)
        trials.append({"error": score, "foreground": detail, "fog": current["effects"]["fog"]})
        return values, score, detail

    values, loss, original = evaluate(spec)
    lhs = np.median(values[far], axis=0)
    rhs = np.median(wanted[far], axis=0)
    haze = spec["effects"]["fog"]
    pigment = np.array(list(bytes.fromhex(haze["color"][1:])), float)
    selected = 0
    for amount in (0.6, 1.15, 1.6):
        updated = deepcopy(spec)
        fog = updated["effects"]["fog"]
        tint = rhs + amount * (rhs - lhs)
        fog["color"] = (
            "#" + bytes(np.clip(np.rint((pigment + tint * 2) / 3), 0, 255).astype(np.uint8)).hex()
        )
        fog["density"] = float(min(3, haze["density"] * amount))
        fog["falloff"] = haze.get("falloff", 0) * min(1, amount)
        _, cost, subject = evaluate(updated)
        if subject <= original * 1.04 and cost < loss - 0.0005:
            selected = len(trials) - 1
            best, loss = updated, cost
    task.save("depth-grade", {"selected": selected, "trials": trials})
    return best
