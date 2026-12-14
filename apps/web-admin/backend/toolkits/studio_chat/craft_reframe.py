"""按参考图的粗网格统计重拍，候选仍然来自真实相机和大气参数，不向渲染器传入参考图。"""

from copy import deepcopy
from math import atan, degrees, radians, tan

import numpy as np

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_exposure import _rgb
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_raster import project


def _atmosphere(spec: Record, reference: bytes, ids: set[str]) -> str | None:
    """只取远景样本的中间色，避免将主体、高亮招牌、天空和近水映入雾色。"""
    scene, geo = prepare({**spec, "width": 384, "height": 224, "samples": 1})
    frame = project(scene, geo)
    visible = np.flatnonzero(frame.face >= 0)
    if len(visible) < 1024:
        return None
    active = np.array([obj.id in ids for obj in scene.objects])
    distant = visible[~active[frame.visible.owner[frame.face[visible]]]]
    if len(distant) < 512:
        return None
    chosen = distant[frame.depth[distant] <= np.quantile(frame.depth[distant], 0.25)]
    values = _rgb(reference).reshape(-1, 3)[chosen]
    rgb = np.median(values, axis=0)
    return "#" + bytes(np.rint(rgb).astype(np.uint8)).hex()


def reframe(task: CreativeSession, spec: Record, ids: set[str]) -> tuple[Record, Record | None]:
    """有图任务在导演定稿后有限试拍，量化改善且再次盲评获选才替换。"""
    ref = task.reference
    if not ref or task.budget - task.calls < 9:
        return spec, None
    base = save_version(task, "proof", spec)
    before = metrics(spec, base, ids, ref)
    best = spec
    costs: list[Record] = []
    best_score = float("inf")

    def probe(scene: Record) -> None:
        nonlocal best_score, best
        sample = {**scene, "width": 384, "height": 224, "samples": 1}
        try:
            png = render_scene(sample)
        except ValueError:
            return
        loss = reference_distance(ref, png)
        costs.append(
            {"camera": scene["camera"], "fog": scene["effects"].get("fog"), "distance": loss}
        )
        if loss["total"] >= best_score:
            return
        stats = metrics(sample, png, ids)
        if stats["subjectEdge"] or stats["subjectPixels"] < before["subjectPixels"] * 0.6:
            return
        best_score = loss["total"]
        best = scene

    probe(spec)
    # 步长由构图网格宽高决定。先改变视场，再寻找俯仰和观察高度。
    tangent = tan(radians(spec["camera"]["fov"]) * 0.5)
    for scale in (5 / 6, 7 / 6, 4 / 3):
        variant = deepcopy(spec)
        variant["camera"]["fov"] = min(95, max(20, degrees(2 * atan(scale * tangent))))
        probe(variant)
    anchor = best
    step = 20 * tan(radians(anchor["camera"]["fov"]) * 0.5) / 7
    for offset in (-1, 1):
        for shift_eye in (False, True):
            variant = deepcopy(anchor)
            variant["camera"]["target"][1] += offset * step
            if shift_eye:
                variant["camera"]["eye"][1] += offset * step
                if variant["camera"]["eye"][1] <= spec["effects"].get("water", {}).get(
                    "level", -1e6
                ):
                    continue
            probe(variant)
    if best["effects"].get("fog"):
        color = _atmosphere(best, ref, ids)
        if color:
            anchor = best
            for scale in (0.75, 1, 1.5, 2):
                variant = deepcopy(anchor)
                fog = variant["effects"]["fog"]
                fog.update(color=color, density=scale * fog["density"])
                probe(variant)
    task.save("reframe-probes", {"samples": costs})
    if best is spec:
        return spec, None
    preview = save_version(task, "reframed", best)
    after = metrics(best, preview, ids, ref)
    if after["distance"]["total"] >= before["distance"]["total"]:
        return spec, None
    accepted, vote = compare(
        task, "reframe-review", base, preview, {"before": before, "after": after}, "完整三维画面"
    )
    return (best if accepted and vote["passed"] else spec), vote
