"""在任何精细资产创建前，以实拍和包围盒检查组间的空间关系。"""

import asyncio

import numpy as np

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.world_camera import Motion
from toolkits.studio_chat.world_direction import Cut, Stage, revise, stage
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch


def relations(scene: Stage) -> Record:
    """向模型回传可疑相交和遮挡线索；包围盒交叠不能单独证明碰撞。"""
    rows = scene_report({**scene.spec, "width": 288, "height": 168})["objects"]
    assert isinstance(rows, list)
    subjects = [r for r in rows if r["id"] in scene.ids]
    lo = np.min([r["worldMin"] for r in subjects], axis=0)
    hi = np.max([r["worldMax"] for r in subjects], axis=0)
    overlaps = []
    for r in rows:
        if r["id"] in scene.ids:
            continue
        overlap = np.minimum(hi, r["worldMax"]) - np.maximum(lo, r["worldMin"])
        if (overlap > 0).all():
            overlaps.append(r["id"])
    return {
        "其他组与主演包围盒重叠": overlaps[:20],
        "主演包围盒": [lo.tolist(), hi.tolist()],
        "被单件挡满的方向": [
            [v["frame"], v["yaw"], v["dominant"]]
            for v in scene.evidence["metrics"]["turns"]
            if v["dominance"] > 0.96
        ],
        "无布景方向": [
            [v["frame"], v["yaw"]] for v in scene.evidence["metrics"]["turns"] if not v["visible"]
        ],
    }


_SPACE = """
你是独立的布景总监。看三张实拍，检查整个布局的物理合理性、次要组是否形成有层次的完整环境。主演现在只是占位，后续独立建模；主演整个运动体只能有一个槽位，不能把附肢或光效做成另一个静止大块。若发现此类重复，删除多余组，将完整描述写入第一组design。不要改写无误的组。保证运动空间留白，承重建筑成套衔接，物体脚下要有承托，居住环境要有地形。防止形状单一、前景大平板、重复堆叠和特效遮挡，提升纵深、场景细节、照明可信度。确保用户核心意图和动作。考虑补足后方环境。
返回{reason:简短结论,edits:[{id:已有id,只写要修改的字段}],remove:[多余次要组id],add:[完整新组]}。可选world:{要整体替换的字段}，例如ambient、background或horizon。不得改名或删除第一组。不要重发完整工程。若无必要修改只给reason。添加组要给id,design,color,base底中心,size全尺寸,shape取box或sphere或cone或cylinder，可加count和step。detail:true总共不超6组。"""


async def check_layout(
    task: CreativeSession, pool: WorkerPool, initial: Stage, motion: Motion, sheet: bytes
) -> tuple[Stage, bytes]:
    """只接受通过机位和身份检查的改进，拒收时保留原布局。"""
    context = {
        "总图": initial.plan.model_dump(exclude_none=True, exclude_defaults=True),
        "实测": initial.summary(),
        "空间": relations(initial),
    }
    revised: list[Stage] = []

    def check(data: Record) -> None:
        delta = Cut.model_validate({**data, "choice": "A", "motion": motion.model_dump()})
        candidate = revise(initial.plan, delta)
        if candidate == initial.plan:
            return
        nxt = stage(candidate, [], motion)
        m, n = (s.evidence["metrics"] for s in (initial, nxt))
        if n["emptyViews"] + n["blockedViews"] > m["emptyViews"] + m["blockedViews"]:
            raise ValueError("侧后方空场或近障变多，撤销该调整")
        revised.append(nxt)

    try:
        review = await asyncio.to_thread(
            task.ask, "world-blocking", _SPACE, context, check, (("初装三机位", sheet),), attempts=2
        )
    except InvalidCandidate:
        return initial, sheet
    if not revised:
        return initial, sheet
    scene = revised[0]
    try:
        result = proof_sheet(await render_batch(pool, scene.spec, scene.cameras())).png
    except ValueError as exc:
        task.save("blocking-refused", {"issue": str(exc)[:300]})
        return initial, sheet
    task.journal("blocking.png", result)
    task.save(
        "blocking",
        {"diagnosis": review, "plan": scene.plan.model_dump(), "evidence": scene.evidence},
    )
    return scene, result
