"""无参考场景的环境语义复检。立面含义由模型判断，几何替换限于现有分组。"""

from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_layout import Layout


class Replacement(Contract):
    """只替换已有立面组的实体结构和高度。"""

    index: int = Field(ge=0, le=11)
    kind: Literal["masonry", "gable", "colonnade", "grove", "ridge", "terrace"]
    height: float = Field(gt=0, le=4)


class Restage(Contract):
    """环境复审仅接收诊断与替换列表，空数组表示维持现状。"""

    diagnosis: str = Field(min_length=1, max_length=600)
    changes: list[Replacement] = Field(max_length=12)


def recast(plan: Layout, request: Restage) -> Layout:
    """不接受跨组、重复编辑或变更底层主体。"""
    data = plan.model_dump()
    available = [i for i, group in enumerate(plan.courses) if group.kind == "facade"]
    for row in request.changes:
        if row.index >= len(plan.courses) or data["courses"][row.index]["kind"] != "facade":
            raise ValueError(
                f"候选立面的 index 白名单为 {available}，changes 最多 {len(available)} 项。"
                f"序号 {row.index} 越界或重复。同组只能选一个 kind，禁止把一组拆成多项。"
            )
        data["courses"][row.index].update(kind=row.kind, height=row.height)
    return Layout.model_validate(data)
