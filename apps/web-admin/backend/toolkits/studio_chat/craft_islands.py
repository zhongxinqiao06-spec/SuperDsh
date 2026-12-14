"""只在实测存在整层断开的空隙时，将显式接触的上层装配体整体平移。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _closest, _parts, joint_gaps
from toolkits.studio_chat.scene_geometry import prepare_rest


def bridge_layers(hero: Record, links: list[tuple[str, str]]) -> tuple[Record, Record]:
    """需两个独立硬接触锚点跨越同一高度空带。全组平移不得改变层内位置。"""
    if len(links) < 2 or hero.get("motions") or hero.get("arrays"):
        return hero, {}
    scene, mesh = prepare_rest(hero)
    yy = mesh.triangles[:, :, 1]
    low = np.full(len(scene.objects), np.inf)
    high = -low.copy()
    np.minimum.at(low, mesh.owner, yy.min(axis=1))
    np.maximum.at(high, mesh.owner, yy.max(axis=1))
    order = np.argsort(low)
    gaps = low[order][1:] - np.maximum.accumulate(high[order])[:-1]
    if not len(gaps):
        return hero, {}
    index = int(np.argmax(gaps))
    width = gaps[index]
    height = float(np.ptp(yy))
    if width < 0.02 * height or width > 0.28 * height:
        return hero, {}
    top = {scene.objects[i].id for i in order[index + 1 :]}
    crossing = [(c, p) for c, p in links if (c in top) != (p in top)]
    if len({p for _, p in crossing}) < 2 or len({c for c, _ in crossing}) < 2:
        return hero, {}
    parts = _parts(hero, {k for pair in crossing for k in pair})
    shifts = []
    for c, p in crossing:
        movement = _closest(parts[c], parts[p], 4096) * (1 if c in top else -1)
        if movement[1] < 0 and np.linalg.norm(movement) < height * 0.29:
            shifts.append(movement)
    initial = joint_gaps(hero, links)
    best = hero
    report: Record = {
        "before": initial,
        "gap": float(width),
        "changed": False,
        "carried": sorted(top),
    }
    for delta in sorted(shifts, key=lambda d: float(np.linalg.norm(d)))[:5]:
        shifted = deepcopy(hero)
        for item in shifted["objects"]:
            if item["id"] in top:
                item["position"] = (np.array(item["position"]) + delta).tolist()
        try:
            measured = joint_gaps(shifted, links)
        except ValueError:
            continue
        if any(b > a + 1e-5 for a, b in zip(initial, measured, strict=True)):
            continue
        if sum(b <= 1e-5 for b in measured) <= sum(a <= 1e-5 for a in initial):
            continue
        if sum(measured) < sum(report.get("after", initial)):
            report.update(after=measured, changed=True, delta=delta.tolist())
            best = shifted
    return best, report
