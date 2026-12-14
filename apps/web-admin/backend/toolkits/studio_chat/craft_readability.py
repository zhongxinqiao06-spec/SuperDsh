"""对装配身份逐项查验可读性，在已布景工程上用有界的真实机位搜索修复遮挡。"""

from math import cos, radians, sin

import numpy as np

from toolkits.studio_chat.craft_critic import metrics, save_version
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_occlusion import occlusion_report
from toolkits.studio_chat.workspace import encode, sha


def focus_groups(plan: Record, identity: Record) -> dict[str, list[str]]:
    """每个要求展示的设计件占相同权重。展开的多实例共同占一份，丢失的件保留空组。"""
    members = {r["id"]: r["instances"] for r in identity["members"]}
    return {m["id"]: members.get(m["id"], []) for m in plan.get("members", []) if m["show"]}


def readability(rows: list[Record], groups: dict[str, list[str]]) -> Record:
    """以有效投影像素和透光量共同计分，避免放大一大片外罩来掩盖内部缺失。"""
    index = {item["id"]: item for item in rows}
    incoming = sum(o["projected"] for o in rows)
    effective = sum(o["projected"] * o["transmission"] for o in rows)
    scores: dict[str, float] = {}
    seen: list[str] = []
    for name, ids in groups.items():
        amount = 0.0
        for key in ids:
            row = index.get(key)
            if not row:
                continue
            light = row["transmission"]
            pixels = row["projected"] * light
            if light >= 0.1 and pixels >= 3:
                seen.append(key)
            # 小件在低分辨率下可能只有几个像素。超过可辨区间后不再鼓励贴近镜头。
            amount += min(1.0, pixels / 12) ** 0.5 * min(1.0, light / 0.65)
        scores[name] = round(amount / max(1, len(ids)), 5)
    return {
        "scores": scores,
        "score": round(sum(scores.values()) / max(1, len(scores)), 5),
        "visible": sorted(set(seen)),
        "projected": incoming,
        "effective": round(effective, 3),
        "through": round(effective / max(1, incoming), 5),
    }


def probe(spec: Record, ids: set[str], groups: dict[str, list[str]]) -> Record:
    """在全部环境、水面和玻璃存在时，对主体实例按同一分辨率重新测量。"""
    return readability(occlusion_report(spec, ids, width=288, height=168)["objects"], groups)


def safe_gain(old: Record, new: Record) -> bool:
    """允许调整构图，禁止以丢失细件、降低透光或异常放大主体为代价。"""
    return bool(
        new["score"] > old["score"] + 0.025
        and new["through"] >= old["through"] - 0.012
        and new["effective"] >= 0.95 * old["effective"]
        and new["projected"] <= 1.28 * old["projected"]
        and set(old["visible"]) <= set(new["visible"])
        and all(new["scores"].get(k, 0) >= v - 0.12 for k, v in old["scores"].items())
    )


def _turn(spec: Record, yaw: int, pitch: int) -> Record:
    camera = spec["camera"]
    target = np.asarray(camera["target"])
    relative = np.asarray(camera["eye"]) - target
    a, b = radians(yaw), radians(pitch)
    spin = np.array([[cos(a), 0, sin(a)], [0, 1, 0], [-sin(a), 0, cos(a)]])
    axis = np.cross([0, 1, 0], relative)
    axis = axis / max(1e-8, float(np.linalg.norm(axis)))
    offset = spin @ (relative * cos(b) + np.cross(axis, relative) * sin(b))
    return {**spec, "camera": {**camera, "eye": (target + offset).tolist()}}


def reveal(
    task: CreativeSession, spec: Record, ids: set[str], groups: dict[str, list[str]]
) -> Record:
    """无参考时试探邻近视点，候选通过实际渲染复查才提交。锁定参考图构图及主体几何。"""
    if task.reference or not any(groups.values()):
        return spec
    initial = probe(spec, ids, groups)
    evidence: Record = {"before": initial, "trials": [], "changed": False}
    best = spec
    merit = initial["score"]
    if merit < 0.97:
        for yaw, pitch in [(-10, 0), (10, 0), (-18, -5), (18, -5), (0, -9), (0, 6)]:
            alt = _turn(spec, yaw, pitch)
            water = alt.get("effects", {}).get("water") or {}
            if alt["camera"]["eye"][1] <= water.get("level", 0) + 0.02:
                continue
            try:
                score = probe(alt, ids, groups)
            except ValueError as error:
                evidence["trials"].append({"angles": [yaw, pitch], "invalid": str(error)[:120]})
                continue
            safe = safe_gain(initial, score)
            evidence["trials"].append(
                {"angles": [yaw, pitch], "allowed": safe, "measurement": score}
            )
            if safe and score["score"] > merit:
                merit = score["score"]
                best = alt
    if best is not spec:
        start = save_version(task, "reveal-source", spec)
        try:
            end = render_scene(best)
            a, b = metrics(spec, start, ids), metrics(best, end, ids)
            evidence["frames"] = [sha(start), sha(end)]
            evidence["changed"] = bool(
                not b["subjectEdge"]
                and b["subjectPixels"] >= 0.95 * a["subjectPixels"]
                and b["clipped"] <= a["clipped"] + 0.01
                and b["localContrast"] >= a["localContrast"] * 0.86
                and not (set(b["invisibleParts"]) - set(a["invisibleParts"]))
            )
            if evidence["changed"]:
                evidence["camera"] = best["camera"]
                evidence["after"] = probe(best, ids, groups)
                task.journal("reveal-candidate.png", end)
                task.save(
                    "reveal-candidate",
                    {"spec": best, "sceneSHA256": sha(encode(best)), "imageSHA256": sha(end)},
                )
        except ValueError as error:
            evidence["invalid"] = str(error)[:120]
            evidence["changed"] = False
    task.save("reveal", evidence)
    return best if evidence["changed"] else spec
