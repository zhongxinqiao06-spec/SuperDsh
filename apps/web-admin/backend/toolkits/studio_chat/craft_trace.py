"""从可靠的长轴剖面重建闭合立体，模型仍负责材料、深度比例与全部附件。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_reference import contour_window
from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.creative_session import Record


def trace(reference: bytes | None, lens: Lens) -> Record:
    """轮廓包含翼、细杆和噪声。小样本、短轴主体和低置信度均交回常规造型。"""
    if not reference or lens.form != "organic":
        return {}
    sample = silhouette(reference, contour_window(reference, lens.rect), solid=True)
    if not sample or sample["confidence"] < 0.65 or len(sample["sections"]) < 11:
        return {}
    vertical = sample["axis"] == "y"
    sections = np.asarray(sample["sections"], float)
    along, lo, hi = sections.T
    width = hi - lo
    if np.ptp(along) < 2.1 * np.max(width) or min(width) < 1:
        return {}
    # 对细部和光晕拉长的切片做鲁棒局部平滑，保留主体粗细变化和两端方向。
    center = (hi + lo) / 2
    offset = np.diff(np.eye(len(center)), 2, axis=0)
    penalty = offset.T @ offset
    weight = np.clip(width / np.median(width), 0.25, 1)
    middle = np.linalg.solve(np.diag(weight) + penalty, weight * center)
    radius = np.linalg.solve(np.eye(len(center)) + penalty * 0.45, width * 0.5)
    radius /= np.sqrt(1 + np.gradient(middle, along) ** 2)
    radius = np.maximum(0.65, radius)
    span = 0.5 * np.median(np.diff(along))
    points = []
    for u, v, r in [
        (along[0] - span, middle[0] * 1.5 - middle[1] * 0.5, 0),
        *zip(along, middle, radius, strict=True),
        (along[-1] + span, middle[-1] * 1.5 - middle[-2] * 0.5, 0),
    ]:
        x, y = (v, u) if vertical else (u, v)
        points.append([round(float(x), 2), round(float(y), 2), 0, round(float(r), 2)])
    return {"axis": sample["axis"], "sections": points, "confidence": sample["confidence"]}


def compile_trace(raw: Record, track: Record) -> Record:
    """保留模型约定的 ID，把一条可选的测量主轴变为普通可编辑放样。"""
    if not track or not isinstance(raw.get("pieces"), list):
        return raw
    result = deepcopy(raw)
    traces = [p for p in result["pieces"] if isinstance(p, dict) and p.get("kind") == "trace"]
    if not traces:
        return raw
    if len(traces) > 2:
        raise ValueError("同一中轴最多承载一层内件和一层外壳")
    previous = 0.0
    for index, item in enumerate(traces):
        if item.keys() - {"id", "material", "kind", "depthRatio"}:
            raise ValueError("trace只填写id、material、kind、depthRatio，不写points")
        factor = item.pop("depthRatio", 1.0)
        if type(factor) not in (int, float) or not 0.25 <= factor <= 2:
            raise ValueError("截面厚宽比须在0.25至2之间")
        # 共轴透明层按从内到外建模，外轮廓贴合量测，避免等深度表面闪烁。
        inset = 1 - 0.06 * (len(traces) - 1 - index)
        if previous >= factor:
            raise ValueError("外表面厚度不足以包裹内层")
        previous = factor * inset
        item.update(
            kind="loft",
            points=[
                [*p[:3], round(p[3] * inset, 3), round(p[3] * previous, 3)]
                for p in track["sections"]
            ],
            segments=24,
            steps=3,
            roundStart=True,
            roundEnd=True,
        )
    return result


TRACE_RULE = """
本次有可靠中轴时主躯干优先用一条trace。它已经包含主体两端的整体轮廓，不包含独立分枝的真实立体厚度。外伸附肢及分裂的末端请用blade依附到trace原ID，充分分开尖端方向，不用额外矩形薄片和内部发光板。若原图有明显的局部暖色或异色，可以为该分枝使用独立材质。
已提供从图像测量的连续实体中轴，每项是画板[x,y,z,半径]。主体可直接使用 {"kind":"trace","id":"按装配计划","material":"对应材质","depthRatio":0.9}，厚度与宽度比例依据体型填写。编译器会实现整个有机体从一端至另一端的闭合曲面。不要重写这条轴，也不要在两端叠加球体或主干。透明体内部的明暗由材质gradient表达。根据参考图核对方向，完全以图像为准。按中轴截面布置真实附属物的根部和末端，分离近远侧。用薄loft做收尖弧形附件，识别特征必须在视线前方的表面。不要用实心杆表达光效。
"""
