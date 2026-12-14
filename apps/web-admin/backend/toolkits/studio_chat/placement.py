"""用世界空间包围盒核对用户指定的竖直支撑关系。复杂曲面仍需检查真实接触面。"""

from graphlib import CycleError, TopologicalSorter
from typing import Annotated, cast

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

type _Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]


class Support(BaseModel):
    """item 底与 base 顶沿 Y 轴的预期距离。间距单位沿用场景坐标。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    item: _Name
    base: _Name
    gap: float = Field(default=0, ge=0, le=10000)
    tolerance: float = Field(default=0.001, ge=0, le=1)


_LIST = TypeAdapter(list[Support])


def supports(value: object) -> list[Support]:
    """限定为单一支撑链，拒绝重复、循环或歧义输入。"""
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError("最多指定三十二处支撑")
    try:
        rows = _LIST.validate_python(value, strict=True)
        index = {row.item: row for row in rows}
        if len(index) != len(rows):
            raise ValueError("实例不能重复指定支撑")
        order = TopologicalSorter({row.item: [row.base] for row in rows}).static_order()
        return [index[k] for k in order if k in index]
    except (ValidationError, CycleError):
        raise ValueError("支撑条件无效，或出现循环依赖") from None


def placement_report(projection: dict[str, object], conditions: object) -> list[dict[str, object]]:
    """按支撑链从低到高计算纠正偏移，物体横向分离时不建议直接沿 Y 贴合。"""
    boxes = {r["id"]: r for r in cast(list[dict[str, object]], projection["objects"])}
    result: list[dict[str, object]] = []
    shifts: dict[str, float] = {}
    for row in supports(conditions):
        a, b = boxes.get(row.item), boxes.get(row.base)
        info: dict[str, object] = {"item": row.item, "base": row.base}
        if a is None or b is None:
            result.append({**info, "code": "missing_support"})
            continue
        a0, a1 = cast(list[float], a["worldMin"]), cast(list[float], a["worldMax"])
        b0, b1 = cast(list[float], b["worldMin"]), cast(list[float], b["worldMax"])
        if any(min(a1[d], b1[d]) <= max(a0[d], b0[d]) for d in (0, 2)):
            result.append({**info, "code": "off_support"})
            continue
        gap = round(a0[1] - b1[1], 6)
        delta = round(row.gap - gap + shifts.get(row.base, 0), 6)
        shifts[row.item] = delta if abs(delta) > row.tolerance else 0
        if abs(gap - row.gap) > row.tolerance or shifts[row.item]:
            reason = (
                "floating"
                if gap > row.gap + row.tolerance
                else "penetration"
                if gap < row.gap - row.tolerance
                else "follow_support"
            )
            result.append(
                {**info, "code": reason, "actualGap": gap, "suggestedDeltaY": shifts[row.item]}
            )
    return result
