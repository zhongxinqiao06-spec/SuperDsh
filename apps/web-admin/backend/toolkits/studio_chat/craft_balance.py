"""基于可见区域的材质核色。保留真实表面和镜头，参考仅贡献分位数而非纹理。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.craft_exposure import _rgb, grade
from toolkits.studio_chat.craft_reference import profile
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.scene_raster import project


def _regions(spec: Record, ids: set[str]) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    # 物件的首个表面拥有颜色拟合权。透射后的其他层只参与实际合成，不从同一像素重复取色。
    scene, geo = prepare({**spec, "width": 384, "height": 224, "samples": 1})
    frame = project(scene, geo)
    owner = np.full(len(frame.face), -1, dtype=np.int32)
    visible = frame.face >= 0
    owner[visible] = frame.visible.owner[frame.face[visible]]
    active = np.array([o.id in ids for o in scene.objects] + [False])[owner]
    by_material = np.array([o.material for o in scene.objects] + [""])[owner]
    # 所有权由整个工程确定，遮住或出画的共享实例仍在其他机位和运动帧中使用该材质。
    shared = {o.material for o in scene.objects if o.id in ids} & {
        o.material for o in scene.objects if o.id not in ids
    }
    groups = {m.id: by_material == m.id for m in scene.materials if m.id not in shared}
    return active, groups


def _pigment(color: str, multiplier: np.ndarray) -> str:
    rgb = np.asarray(list(bytes.fromhex(color[1:])), dtype=float)
    return "#" + bytes(np.clip(np.rint(rgb * multiplier), 0, 255).astype(np.uint8)).hex()


def _refine(
    spec: Record,
    source: np.ndarray,
    target: np.ndarray,
    mask: np.ndarray,
    groups: dict[str, np.ndarray],
) -> Record:
    """同一材质共用一个保守增益和一个色偏，避免把小部件、铭牌或反射当作整片表面。"""
    updated = deepcopy(spec)
    for material in updated["materials"]:
        if material["id"] not in groups:
            continue
        area = groups[material["id"]]
        if area.sum() < 32 or (area & mask).any() and (area & ~mask).any():
            continue
        if (material.get("surface") or {}).get("kind") == "label":
            continue
        # 去掉区域内极端亮暗值，避免微小镜面高光把漫反射压黑。
        med = np.median(source[area], axis=0)
        ref = np.median(target[area], axis=0)
        ratio = (ref + 12) / (med + 12)
        weight = min(1.0, area.sum() / 160) * (0.82 if (area & mask).any() else 0.48)
        strength = float(np.median(ratio))
        tint = np.clip(ratio / strength, 0.4, 1.7) ** weight
        material["color"] = _pigment(material["color"], tint)
        if material.get("surface"):
            surface = material["surface"]
            surface["color"] = _pigment(surface["color"], tint)
        material["gain"] = float(
            np.clip(
                material.get("gain", 1) * np.clip(strength, 0.42, 2.0) ** (weight * 2.2), 0.0625, 32
            )
        )
    return updated


def _layers(
    spec: Record, hero: Record, target: np.ndarray, mask: np.ndarray, groups: dict[str, np.ndarray]
) -> Record:
    """把高增益拆分成外表和透射层。避免同一曝光逐层放大，或用建筑式窗格重复着色。"""
    updated = deepcopy(spec)
    active = {o.material for o in prepare(hero)[0].objects}
    holo = set(spec["effects"].get("hologram", []))
    for m in updated["materials"]:
        key = m["id"]
        if key not in groups:
            continue
        area = groups[key]
        if key not in active or (area & ~mask).any():
            continue
        if m.get("opacity", 1) < 1 and m.get("gain", 1) > 1 and area.sum() < 0.02 * mask.sum():
            # 只有未支配主体投影的内层发光材质参与去重，保留原始消光率与可见表面。
            m["gain"] = 1.0
        if key not in holo or area.sum() < 64:
            continue
        pixels = target[area]
        n = len(pixels) // 2
        top, bottom = (np.median(v, axis=0) for v in (pixels[:n], pixels[-n:]))

        def tone(rgb: np.ndarray) -> str:
            return "#" + bytes(np.clip(np.rint(rgb), 0, 255).astype(np.uint8)).hex()

        m["color"] = tone(top)
        m["surface"] = {
            "kind": "gradient",
            "color": tone(bottom),
            "repeat": [1, 1],
            "emission": m.get("emission", 0),
        }
        m["gain"] = float(np.sqrt(m.get("gain", 1)))
    return updated


def reconcile(task: CreativeSession, spec: Record, hero: Record, rect: list[float]) -> Record:
    """复拍改变轮廓时恢复原视角，独立测量主体颜色和全景统计，只保留改善的实拍。"""
    ref = task.reference
    if not ref:
        return spec
    projected = profile(ref, rect, hero)
    if not projected or projected["confidence"] < 0.6:
        return spec
    result = spec
    report: Record = {"steps": [], "original": projected["error"]}
    if spec["camera"] != hero["camera"]:
        shifted = profile(ref, rect, {**hero, "camera": spec["camera"]})
        report["retake"] = shifted["error"]
        if shifted["error"] > projected["error"] + 0.035:
            result = {**spec, "camera": hero["camera"]}
            report["cameraRestored"] = True
    ids = {o.id for o in prepare(hero)[0].objects}
    mask, groups = _regions(result, ids)
    if mask.sum() < 48:
        # 小投影只能跳过核色，不能撤销已经通过轮廓复验的机位回退。
        if result is not spec:
            report["skipped"] = "主体投影过小，保留复验机位并跳过核色"
            task.save("balance", report)
        return result
    target = _rgb(ref).reshape(-1, 3)

    def evaluate(proposal: Record) -> tuple[float, np.ndarray]:
        preview = render_scene({**proposal, "width": 384, "height": 224, "samples": 1})
        pixels = _rgb(preview).reshape(-1, 3)
        appearance = float(np.mean(np.abs(target[mask] - pixels[mask])) / 255)
        distance = reference_distance(ref, preview)["total"]
        report["steps"].append({"subject": appearance, "distance": distance})
        return float(distance + appearance), pixels

    best, pixels = evaluate(result)
    report["selected"] = 0
    if any(m.get("opacity", 1) < 1 for m in hero["materials"]):
        layers = _layers(result, hero, target, mask, groups)
        score, rgb = evaluate(layers)
        if score < best:
            best, result, pixels = score, layers, rgb
            report["selected"] = 1
    for _ in range(4):
        alt = _refine(result, pixels, target, mask, groups)
        score, pixels = evaluate(alt)
        if score >= best:
            break
        result, best = alt, score
        report["selected"] = len(report["steps"]) - 1
    # 局部核色后全局分位数会变化；重算单条单调色调曲线，并用同样的效果函数验收。
    ungraded = deepcopy(result)
    ungraded["effects"].pop("grade", None)
    alt = grade(task, ungraded, label="balance-grade")
    score, _ = evaluate(alt)
    if score < best:
        result = alt
        report["selected"] = len(report["steps"]) - 1
    task.save("balance", report)
    return result


def _contrast(pixels: np.ndarray, area: np.ndarray) -> np.ndarray:
    """仅取同一可见面内部的相邻样本。以多尺度亮度差区分均匀发光和实际表面纹理。"""
    y = pixels @ np.array([0.2126, 0.7152, 0.0722])
    samples: list[float] = []
    for width in (1, 4):
        for axis in (0, 1):
            inside = area & np.roll(area, width, axis=axis)
            if axis == 0:
                inside[:width] = False
            else:
                inside[:, :width] = False
            delta = np.abs(y - np.roll(y, width, axis=axis))[inside]
            samples.extend(np.percentile(delta, [50, 90]) if delta.size else [0.0, 0.0])
    return np.asarray(samples)


def review_surface(
    task: CreativeSession, spec: Record, hero: Record, proposal: list[str]
) -> Record:
    """同一机位重测模型提议的材质效果，几何和调色不变，只采纳纹理更接近且颜色偏差受控的局部修订。"""
    from io import BytesIO

    from PIL import Image

    from toolkits.studio_chat.workspace import sha

    ref = task.reference
    if not ref or not proposal:
        return spec
    ids = {o.id for o in prepare(hero)[0].objects}
    mask, groups = _regions(spec, ids)
    old = spec["effects"].get("hologram", [])
    apply = [
        k
        for k in proposal
        if k not in old and k in groups and groups[k].any() and not (groups[k] & ~mask).any()
    ]
    if not apply or len(old) + len(apply) > 64 or len(set(apply)) != len(apply):
        return spec
    region = np.logical_or.reduce([groups[k] for k in apply]).reshape(224, 384)
    if region.sum() < 96:
        return spec
    area = np.repeat(np.repeat(region, 2, axis=0), 2, axis=1)

    def rgb(data: bytes) -> np.ndarray:
        with Image.open(BytesIO(data)) as pic:
            return np.asarray(
                pic.convert("RGB").resize((768, 448), Image.Resampling.LANCZOS), float
            )

    goal = rgb(ref)
    contrast = _contrast(goal, area)
    trace: Record = {"selected": 0, "ids": apply, "trials": [], "target": contrast.tolist()}

    def evaluate(source: Record) -> Record:
        png = render_scene({**source, "width": 768, "height": 448, "samples": 1})
        pixels = rgb(png)
        result: Record = {
            "image": sha(png),
            "detail": float(np.abs(_contrast(pixels, area) - contrast).mean()),
            "color": float(np.abs(pixels[area] - goal[area]).mean() / 255),
            "distance": reference_distance(ref, png)["total"],
        }
        task.journal("texture-" + str(len(trace["trials"])) + ".png", png)
        trace["trials"].append(result)
        return result

    start = evaluate(spec)
    best = spec
    threshold = start["detail"] + 100 * start["color"] + 100 * start["distance"]
    candidate = deepcopy(spec)
    candidate["effects"]["hologram"] = [*old, *apply]
    for i in (1, 2):
        if i == 2:
            pixels = _rgb(
                render_scene({**candidate, "width": 384, "height": 224, "samples": 1})
            ).reshape(-1, 3)
            revised = _refine(
                candidate, pixels, _rgb(ref).reshape(-1, 3), mask, {k: groups[k] for k in apply}
            )
            candidate = revised
        measured = evaluate(candidate)
        score = measured["detail"] + 100 * measured["color"] + 100 * measured["distance"]
        if (
            measured["detail"] < start["detail"]
            and measured["distance"] <= start["distance"] + 0.003
            and measured["color"] <= start["color"] + 0.02
            and score < threshold
        ):
            best, threshold = candidate, score
            trace["selected"] = i
    task.save("surface-evidence", trace)
    return best
