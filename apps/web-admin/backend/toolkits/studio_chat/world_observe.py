"""同一工程的三机位实拍和独立结构诊断。生产使用宿主注入的渲染器与模型传输。"""

import asyncio
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.world_detail import detail_sheet
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_film import Rasterize, sample_views
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_plan import Contract
from toolkits.studio_chat.world_retake import budget


@dataclass(frozen=True)
class Plate:
    """主画面和三个机位，均为同一时刻。右上特写从主画面实际可见范围取得。"""

    front: bytes
    board: bytes
    views: list[bytes]


async def observe(
    task: CreativeSession, workers: WorkerPool, scene: Stage, name: str, rasterize: Rasterize | None
) -> Plate:
    """对照图始终使用同一渲染路径，避免用切换着色器掩盖几何变化。"""
    spec = {**scene.spec, "width": 864, "height": 504, "samples": 1}
    if rasterize is None:
        views = await render_batch(workers, spec, scene.cameras())
    else:
        views = await asyncio.to_thread(sample_views, spec, scene.cameras(), rasterize)
    board = await asyncio.to_thread(
        detail_sheet, replace(scene, spec=spec), proof_sheet(views).png, views[0]
    )
    task.journal(name + "-detail.png", board)
    task.journal(name + "-front.png", views[0])
    for i, image in enumerate(views[1:], 1):
        task.journal(f"{name}-angle-{i}.png", image)
    return Plate(views[0], board, views)


class Intent(Contract):
    """先把题意转成可核对的要求，再由独立建模步骤决定局部构件。"""

    action: Literal["rebuild", "keep"]
    diagnosis: str = Field(min_length=1, max_length=700)
    structure: str = Field(min_length=1, max_length=1100)
    appearance: str = Field(min_length=1, max_length=600)
    criteria: list[str] = Field(min_length=1, max_length=6)


_INSPECT = """
你是三维结构总监，先按原始题意和参考图独立判断主演应是什么，再检查当前实拍。主图右上是同帧局部，其他是三机位。几何检查是证据，不是审美结论。相交未必真实连接。不要把当前错误造型当设计依据。识别遗漏分支、漂浮、解剖、真实尺寸比例、锥度、朝向、遮挡。参考图对主体的朝向、主轴走向、明暗层次和显著分支具有优先权，必须按画面左右明确描述。标牌、光斑和环境缺陷归环境处理，不要把特效当实体附件。
只输出单个 JSON {"action":"rebuild或keep","diagnosis":"可见问题和必要修复","structure":"独立建模指令，含沿轴具体位置、截面半宽半高及必要部件相接关系，说明局部原点和占比","appearance":"颜色、纹理朝向、真实发光与透明度建议","criteria":["可以从局部图和投影核验的要求，1至6条"]}。如缺陷只有环境问题选keep；主体结构或材质有明显错误才选rebuild。所有尺寸须遵循目标包围盒，XYZ全长，局部原点在包围盒中心。不要输出代码。
"""


def inspect_intent(
    task: CreativeSession,
    scene: Stage,
    plate: Plate,
    *,
    label: str = "precision",
    audit: Record | None = None,
    frames: list[bytes] | None = None,
) -> Intent:
    """将目标空间和实际画面给独立审片，不把首版部件清单作为创作要求。"""
    params = budget(scene)

    def check(raw: Record) -> None:
        Intent.model_validate(raw)

    images: tuple[tuple[str, bytes], ...] = (("当前实拍", plate.board),)
    if frames is not None:
        images += tuple(zip(("成片首帧", "成片中帧", "成片末帧"), frames, strict=True))
    correction = ""
    if audit is not None:
        correction = "\n这是基于影片的最后复查。仅当更换局部造型有具体帮助时选 rebuild。机位、运动轨道、环境、控件不在本轮改动范围。严格只写 action、diagnosis、structure、appearance、criteria 五个键，不得附加备注字段。"
    result = task.ask(
        label + "-intent",
        _INSPECT
        + "\n只分析唯一运动对象本体。诊断、结构、外观及所有验收项都只能描述它自身的零件，绝不写入整景元素、粒子、路径和陪衬物。前一版对象组名仅帮助确定身份，不能用作形体依据。"
        + correction,
        {
            "前一版运动组": scene.plan.slots[0].id,
            "局部XYZ全长": params["size"],
            "半长": [v * 0.5 for v in params["size"]],
            "全息材质": scene.plan.slots[0].hologram,
            "主视": scene.spec["camera"],
            "主体实测占屏与可见性": scene.evidence["metrics"]["views"],
            "抽帧问题": (audit or {}).get("remaining", []),
        },
        check,
        images,
        attempts=2,
    )
    return Intent.model_validate(result)
