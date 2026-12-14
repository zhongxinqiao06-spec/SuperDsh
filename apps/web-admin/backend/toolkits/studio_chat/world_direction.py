"""只对有实拍证据的整景做选择，先锁定主要空间与动作再分派资产。"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.art_movie import Shots
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.world_assembly import Prototype, assemble, revision
from toolkits.studio_chat.world_camera import (
    MOTION_GUIDE,
    Motion,
    attach_motion,
    fit_main,
    inspect_world,
    plan_shots,
)
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_plan import PLAN_GUIDE, Contract, WorldPlan, propose


@dataclass
class Stage:
    plan: WorldPlan
    spec: Record
    ids: list[str]
    shots: Shots
    evidence: Record

    def summary(self) -> Record:
        m = self.evidence["metrics"]
        return {
            "问题": self.evidence["issues"],
            "机位": m["views"],
            "空方向": m["emptyViews"],
            "水域方向": m["openWater"],
            "近障方向": m["blockedViews"],
            "主角位移": m["maxSubjectDisplacement"],
        }

    def cameras(self) -> list[Record]:
        return [self.spec["camera"], *[v.camera.model_dump() for v in self.shots.views]]


def stage(plan: WorldPlan, parts: list[Prototype], motion: Motion) -> Stage:
    """同一份场景派生静帧、轨迹和转身观测，副机位不可另补特制布景。"""
    spec, ids = assemble(plan, parts)
    spec = fit_main(attach_motion(spec, ids, motion.model_dump()), ids)
    shots = plan_shots(spec, ids, [c.model_dump() for c in plan.cameras[1:]])
    return Stage(plan, spec, ids, shots, inspect_world(spec, ids, shots))


class Cut(Contract):
    choice: Literal["A", "B"]
    reason: str = Field(min_length=1, max_length=650)
    motion: Motion
    edits: list[Record] = Field(default_factory=list, max_length=24)
    add: list[Record] = Field(default_factory=list, max_length=8)
    remove: list[str] = Field(default_factory=list, max_length=8)
    world: Record = Field(default_factory=dict)


def revise(plan: WorldPlan, cut: Cut) -> WorldPlan:
    """所有补丁以原身份匹配。局部提案不能重命名或删除主演。"""
    data = plan.model_dump(exclude_none=True)
    changes = {row["id"]: row for row in cut.edits}
    removed = set(cut.remove)
    old = {s.id for s in plan.slots}
    if (
        len(changes) != len(cut.edits)
        or not (removed | changes.keys()) <= old
        or removed & changes.keys()
        or plan.slots[0].id in removed
        or "slots" in cut.world
        or any(row["id"] in old for row in cut.add)
    ):
        raise ValueError("编辑只用现有组id，不重复，不能删主演或覆盖slots")
    data["slots"] = [
        {**s, **changes.get(s["id"], {})} for s in data["slots"] if s["id"] not in removed
    ] + cut.add
    return WorldPlan.model_validate({**data, **cut.world})


_CUT = """
现在处于布局验收阶段。下面每张三联图为同一份低成本粗模的主视、侧视和另一机位。第一项及detail组暂用简化几何，后续另做精细结构。比较原始需求与实拍，选更有潜力的一案并修正整体布局。
检查相对尺度、主角占比与朝向、前中后层次、空间光影、阵列衔接、承托、移动通道、背向和侧方布景。补上主角移开后会露出的世界。避免地形挡住主角、水面与实体板重叠、大面积空白、场景像一堆漂浮积木。相机在场景内部时要向背后延伸，不要用一堵近墙填满背景。有图时匹配参考图里主角投影和背景透视。有动作需求须给真实位移/形变。
只返回 {choice:"A"或"B",reason:"可核实的原因与改进",motion:{...},edits:[{id:现有组名,要改的字段:新值}],remove:[要删的次要组id],add:[完整新组],world:{要替换的顶层字段}}。
组字段见方案，按字段覆盖。world可替换完整cameras(四个)或完整effects等，禁止写slots。无改动可省略该项。只选已给的候选。
"""


async def direct_world_first(
    task: CreativeSession, workers: WorkerPool
) -> tuple[Stage, Motion, bytes]:
    """整景草稿独立取景选择，保留画面、诊断、结构修订和可重放的版本。"""
    proposals: dict[str, WorldPlan] = {}
    options: Record = {}
    images = []
    for i, label in enumerate(("A", "B")):
        try:
            plan = await asyncio.to_thread(propose, task, i)
        except InvalidCandidate:
            continue
        data = plan.model_dump(exclude_none=True, exclude_defaults=True)
        try:
            scene = await asyncio.to_thread(stage, plan, [], Motion(type="static"))
            cams = scene.cameras()
            spec = scene.spec
            info = scene.summary()
        except ValueError as exc:
            info = {"需要纠正": str(exc)[:400]}
            try:
                spec, _ = assemble(plan, [])
                cams = [c.model_dump() for c in plan.cameras[:3]]
            except ValueError:
                continue
        try:
            pics = await render_batch(workers, {**spec, "width": 384, "height": 224}, cams)
        except ValueError as exc:
            task.save(f"rough-{i}-error", {"issue": str(exc)[:400]})
            continue
        sheet = proof_sheet(pics).png
        task.journal(f"rough-{i}.png", sheet)
        proposals[label] = plan
        options[label] = {"方案": data, "检查": info, "实际预览机位": cams}
        images.append((label, sheet))
    if not proposals:
        raise ValueError("没有可复核的整景布局，停止精模")
    selected: list[tuple[Stage, Motion]] = []

    def check(data: Record) -> None:
        cut = Cut.model_validate(data)
        if cut.choice not in proposals:
            raise ValueError("请选择已提供的版本")
        final = revise(proposals[cut.choice], cut)
        current = stage(final, [], cut.motion)
        selected.append((current, cut.motion))

    await asyncio.to_thread(
        task.ask, "world-cut", PLAN_GUIDE + MOTION_GUIDE + _CUT, options, check, tuple(images)
    )
    scene, motion = selected[0]
    reached = scene.plan
    pics = await render_batch(workers, scene.spec, scene.cameras())
    sheet = proof_sheet(pics).png
    task.journal("layout.png", sheet)
    task.save(
        "layout",
        {
            "plan": reached.model_dump(),
            "revision": revision(reached),
            "motion": motion.model_dump(),
            "shots": scene.shots.model_dump(),
            "evidence": scene.evidence,
            "spec": scene.spec,
        },
    )
    return scene, motion, sheet
