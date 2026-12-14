"""用成对边界控制线生成横向拱起的三维面板，结果共用薄壳的法线和封边算法。"""

from copy import deepcopy
from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.creative_session import Record

type Point = Annotated[
    list[Annotated[float, Field(ge=-10000, le=10000)]], Field(min_length=3, max_length=3)
]
type RailPair = Annotated[list[Point], Field(min_length=2, max_length=2)]


class Rail(Contract):
    """每组边缘由根到尖，正拱朝观察者，直角侧面则按局部法向。"""

    id: str
    material: str
    kind: Literal["rail"]
    edges: list[RailPair] = Field(min_length=3, max_length=4)
    camber: float = Field(default=0, ge=-500, le=500)
    thickness: float = Field(default=0, ge=0, le=1000)
    steps: int = Field(default=10, ge=3, le=24)


def loft_rail(piece: Record) -> Record:
    """从两条边界和矢高还原二次贝塞尔的中间控制列，随局部宽度收尖。"""
    rail = Rail.model_validate(piece)
    edges = np.array(rail.edges, dtype=float)
    mid = edges.mean(axis=1)
    span = edges[:, 1] - edges[:, 0]
    sizes = np.linalg.norm(span, axis=1)
    normal = np.cross(np.gradient(mid, axis=0), span)
    lengths = np.linalg.norm(normal, axis=1)
    if min(lengths) < 1e-7 or min(sizes) < 1e-5:
        raise ValueError("边界点对重合或与纵向路径平行")
    normal /= lengths[:, None]
    if np.any(np.sum(normal[:-1] * normal[1:], axis=1) < 0):
        raise ValueError("左右边界翻转，按同向排列")
    if normal[:, 2].mean() < 0:
        normal *= -1
    arc = normal * (sizes / max(sizes))[:, None] * rail.camber * 2
    return {
        "kind": "patch",
        "grid": np.stack((edges[:, 0], mid + arc, edges[:, 1]), axis=1).tolist(),
        **rail.model_dump(exclude={"kind", "camber", "edges"}),
    }


def _frame(rail: Rail) -> list[list[list[float]]]:
    # 模型反复给出左右翻转或近纵向的边界。固定每一站的中点和宽度，
    # 从横向信息最充分的一站向两端平行移动横轴。所有站都退化时不凭空推断。
    edges = np.asarray(rail.edges, float)
    centers = edges.mean(axis=1)
    tangents = np.gradient(centers, axis=0)
    length = np.linalg.norm(tangents, axis=1)
    span = edges[:, 1] - edges[:, 0]
    width = np.linalg.norm(span, axis=1)
    if min(length) < 1e-6 or min(width) < 1e-5:
        raise ValueError("控制点缺少有效宽度或纵向")
    tangents /= length[:, None]
    normal = np.cross(tangents, span / width[:, None])
    confidence = np.linalg.norm(normal, axis=1)
    pivot = int(np.argmax(confidence))
    if confidence[pivot] < 1e-3:
        raise ValueError("没有足够的横向信息")
    transverse = np.zeros_like(span)
    transverse[pivot] = np.cross(normal[pivot] / confidence[pivot], tangents[pivot])
    for step in (-1, 1):
        i = pivot + step
        while 0 <= i < len(centers):
            prior = transverse[i - step]
            cross = prior - (prior @ tangents[i]) * tangents[i]
            if np.linalg.norm(cross) < 1e-6:
                raise ValueError("转弯处横向不确定")
            transverse[i] = cross / np.linalg.norm(cross)
            i += step
    half = transverse * width[:, None] * 0.5
    return np.stack([centers - half, centers + half], axis=1).tolist()


def recover_rails(raw: Record) -> Record:
    """只在模型纠错耗尽后恢复翻折的双边控制线。仍需通过真实薄壳编译和三视复审。"""
    result = deepcopy(raw)
    changed = False
    for part in result["pieces"]:
        if part.get("kind") != "rail":
            continue
        single = {k: v for k, v in part.items() if k not in {"orbit", "step", "count"}}
        rail = Rail.model_validate(single)
        try:
            loft_rail(single)
        except ValueError:
            part["edges"] = _frame(rail)
            loft_rail({**single, "edges": part["edges"]})
            changed = True
    if not changed:
        raise ValueError("没有可恢复的双边曲面")
    return result
