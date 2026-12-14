"""敞口有底连续壳体。只编译指定轮廓，外径、厚度和偏心量仍由设计者决定。

算法参照 Manifold::Revolve 的非负半径母线与极点处理（Apache-2.0）
https://github.com/elalish/manifold/blob/master/src/constructors.cpp
及 SciPy PchipInterpolator 的保形斜率约束（BSD-3-Clause）
https://github.com/scipy/scipy/blob/main/scipy/interpolate/_cubic.py
这里以 NumPy 独立实现定长采样和双壁构造，复用本地旋转制网，不引入两者依赖。
"""

from typing import Annotated, Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record

type _Array = NDArray[np.float64]
type _Fraction = Annotated[float, Field(gt=0, le=1)]


class _Vessel(Contract):
    id: str
    material: str
    kind: Literal["vessel"]
    at: list[Annotated[float, Field(ge=-10000, le=10000)]] = Field(min_length=3, max_length=3)
    ends: list[_Fraction] = Field(min_length=2, max_length=2)
    wall: float = Field(gt=0, lt=1, default=0.055)
    bottom: float = Field(gt=0, lt=1, default=0.06)
    offset: list[Annotated[float, Field(ge=-1, le=1)]] = Field(
        min_length=2, max_length=2, default_factory=lambda: [0.0, 0.0]
    )
    segments: int = Field(ge=8, le=48, default=32)


SHELL_RULE = """
cavity=open 的每件核心体必须使用 {kind:"vessel",id,material,at:[画板外包框中心x,y,z],ends:[底部外径比例,口部外径比例],wall:径向壁厚/最大外半径,bottom:底厚/总高}。比例均为0~1正数，wall必须比每处外径比例小。自动使用冻结的尺寸和截面，勿另写profile、size或封盖。可选segments:8~48，offset:[口相对底的X、Z偏移，各按对应最大半径的倍数-1~1，默认0]。
insert 是独立实例，一端穿过开口伸入腔内，停在内底上方，另一端露在口外。沿全部插入深度留出壁厚和间隙，附属件应处于口沿上方。多个插入物要彼此错开，不可套叠。
"""


def compile_shells(raw: Record, targets: Structure) -> Record:
    """只接受有限设计变量，尺寸与中间截面一律从预审通过的冻结目标读取。"""
    goals = {f.id: f for f in targets.forms if f.cavity == "open"}
    parts: list[Record] = []
    for row in raw["pieces"]:
        if row.get("kind") != "vessel":
            parts.append(row)
            continue
        item = _Vessel.model_validate(row)
        goal = goals.pop(item.id, None)
        if goal is None:
            raise ValueError(f"{item.id} 需要独立且唯一的 open 目标")
        parts.append({**item.model_dump(), "goal": goal.model_dump()})
    if goals:
        raise ValueError(f"{sorted(goals)} 必须用 kind=vessel 创建连续双壁和底部")
    return {**raw, "pieces": parts}


def _stations(heights: _Array, radii: _Array, aspect: float) -> _Array:
    # 预留所有截面和底厚边界，再按实际弦长分配余下环带，避免高度很短的肩颈仅有一条直线。
    if np.min(np.diff(heights)) < 1e-5:
        raise ValueError("容器截面与内底过近，请合并重合高度或增大间距")
    chord = np.hypot(np.diff(heights), aspect * np.diff(radii))
    counts = np.ones(len(chord), dtype=int)
    for _ in range(31 - len(heights)):
        counts[np.argmax(chord / counts)] += 1
    spans = [
        np.linspace(heights[i], heights[i + 1], n, endpoint=False) for i, n in enumerate(counts)
    ]
    return np.concatenate([*spans, heights[-1:]])


def profile_radii(heights: _Array, radii: _Array, query: _Array) -> _Array:
    """同向割线用加权调和平均，极值切线归零，端点取单侧割线，避免过冲挤闭瓶颈。"""
    widths = np.diff(heights)
    slopes = np.diff(radii) / widths
    tangents = np.zeros_like(heights)
    tangents[0], tangents[-1] = slopes[0], slopes[-1]
    for i in range(1, len(heights) - 1):
        left, right = slopes[i - 1 : i + 1]
        if left * right > 0:
            share = (1 + widths[i] / (widths[i - 1] + widths[i])) / 3
            tangents[i] = 1 / (share / left + (1 - share) / right)
    k = np.searchsorted(heights[1:], query)
    a = (query - heights[k]) / widths[k]
    b = 1 - a
    return (
        radii[k] * b**2 * (1 + 2 * a)
        + radii[k + 1] * a**2 * (1 + 2 * b)
        + widths[k] * a * b * (b * tangents[k] - a * tangents[k + 1])
    )


def vessel_component(part: Record, origin: list[float], pitch: float) -> Record:
    """外侧从底到沿，内侧沿同一口沿返回内底。每圈同相同面数，偏心后径向间隙仍一致。"""
    goal = FormTarget.model_validate(part["goal"])
    item = _Vessel.model_validate({k: v for k, v in part.items() if k != "goal"})
    if (
        goal.id != item.id
        or goal.cavity != "open"
        or goal.axis[0]
        or goal.axis[2]
        or goal.axis[1] <= 0
    ):
        raise ValueError("vessel 仅适用独立正 Y 敞口结构")
    levels, radii = np.asarray([[0, item.ends[0]], *goal.sections, [1, item.ends[1]]]).T
    knots = np.unique(np.append(levels, item.bottom))
    aspect = max(goal.size[0], goal.size[2]) / (2 * goal.size[1])
    outer = _stations(knots, np.interp(knots, levels, radii), aspect)
    width = profile_radii(levels, radii / radii.max(), outer)
    mask = outer >= item.bottom
    inner = _stations(outer[mask], width[mask], aspect)
    # 两侧共享所有转折高度。内壁加密只对外壁折线插值，不能再拟合一次导致局部穿透。
    cavity = np.interp(inner, outer, width) - item.wall
    if min(width.min(), cavity.min(), item.wall) <= 1e-5:
        raise ValueError(f"{item.id} 壁厚过小或内壁在收颈处闭合，需减薄或增大外径")
    profile = np.column_stack(
        (
            np.r_[0.0, width, cavity[::-1], 0.0],
            np.r_[0.0, outer, inner[::-1], item.bottom] - 0.5,
        )
    )
    # 偏心后中心线会影响包络，解出两横轴缩放与补偿平移，保留目标三边和画板中心。
    centers = np.outer(outer - 0.5, item.offset)
    # 奇数段时极值可能落在两顶点之间，须按实际制网方向计算支撑宽度。
    angles = np.arange(item.segments) * (2 * np.pi / item.segments)
    directions = np.column_stack((np.cos(angles), np.sin(angles)))
    low = (centers + width[:, None] * directions.min(axis=0)).min(axis=0)
    high = (centers + width[:, None] * directions.max(axis=0)).max(axis=0)
    scale = np.asarray(goal.size) * pitch
    scale[[0, 2]] /= high - low
    position = np.asarray(origin, dtype=float).copy()
    position[[0, 2]] -= (low + high) * 0.5 * scale[[0, 2]]
    key = "vessel." + item.id
    return {
        "meshes": [
            {
                "type": "lathe",
                "id": key,
                "segments": item.segments,
                "profile": profile.tolist(),
                **({"lean": item.offset} if any(item.offset) else {}),
            }
        ],
        "objects": [
            {
                "id": item.id,
                "material": item.material,
                "mesh": key,
                "position": position.tolist(),
                "scale": scale.tolist(),
            }
        ],
    }
