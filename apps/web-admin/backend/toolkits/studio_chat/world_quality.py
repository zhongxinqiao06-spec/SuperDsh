"""用原题、主视和同机位三联图发起局部返修。仅合格并双向胜出的改动替换原版。"""

import asyncio
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.art_movie import check_shots
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import Prototype, assemble, assignments, revision
from toolkits.studio_chat.world_camera import Motion, attach_motion, inspect_world
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_plan import Contract, Name, Vec, WorldPlan
from toolkits.studio_chat.world_workshop import Workshop, build_groups

_REVIEW = """
作为独立电影美术总监，看已装配的三机位实拍及第一机位大图。对照题意、参考图、三维设计及测量，找出最影响完成度的形体、主体占比、发光过曝、被雾吞没、结构连接或布景问题。第一组是运动主体。按视觉影响选最多两组彻底重做，主次明确。
只返回 {notes:"画面中看得见的问题与依据",fixes:[{id:"可返修组的id",instruction:"具体重新设计要求和正确朝向比例，可推翻错误的细节描述",size:[宽,高,深],base:[底面中心x,y,z]}]}。
size、base 可省略，只有影响构图时才改。注意整体含装饰的联合包围盒会被归一化到指定尺寸，过长尾迹、大型光效、孤立小件会挤小主体，尽量从几何中删除，交由粒子层。所有相机、轨迹和光照固定，需要兼顾多角度。清晰度优先，修正左右方向和错误结构，材质不能是一堵强光色板。雾中低对比的发光主体注意有效不透明度和亮暗。若无明确改善可返回空列表。
"""


class Fix(Contract):
    id: Name
    instruction: str = Field(min_length=1, max_length=650)
    size: Vec | None = None
    base: Vec | None = None


class Review(Contract):
    notes: str = Field(min_length=1, max_length=850)
    fixes: list[Fix] = Field(max_length=2)

    def apply(self, plan: WorldPlan) -> WorldPlan:
        by_id = {f.id: f.model_dump(exclude={"instruction"}, exclude_none=True) for f in self.fixes}
        if len(by_id) != len(self.fixes) or not by_id.keys() <= assignments(plan).keys():
            raise ValueError("返修只能指定不重复的精修组")
        data = plan.model_dump()
        data["slots"] = [{**s, **by_id.get(s["id"], {})} for s in data["slots"]]
        return WorldPlan.model_validate(data)


def critique(task: CreativeSession, scene: Stage, sheet: bytes, front: bytes) -> Review:
    """只允许修改被选中的精修组，不能替换镜头、撤销分组或自评通过。"""

    def check(raw: Record) -> None:
        Review.model_validate(raw).apply(scene.plan)

    info = {
        "三机位": scene.cameras(),
        "测量": scene.summary(),
        "可返修组": [
            s.model_dump(exclude_none=True, exclude_defaults=True)
            for s in scene.plan.slots
            if s.detail
        ],
        "场景": scene.plan.concept,
    }
    views = (("三机位", sheet), ("主视", front))
    try:
        answer = task.ask("world-review", _REVIEW, info, check, views, attempts=2)
    except InvalidCandidate:
        if task.calls + 5 > task.budget:
            raise
        answer = task.ask(
            "world-review-format",
            _REVIEW
            + '严禁分成两个对象。严格按单行 {"notes":"一句话","fixes":[{"id":"组名","instruction":"详细要求"}]} 一次输出。',
            info,
            check,
            views,
            attempts=1,
        )
    return Review.model_validate(answer)


def project(scene: Stage) -> Record:
    return {
        "title": scene.plan.title,
        "spec": scene.spec,
        "locked": ["object:" + key for key in scene.ids],
    }


def record(scene: Stage) -> Record:
    return {
        "spec": scene.spec,
        "evidence": scene.evidence,
        "shots": scene.shots.model_dump(),
        "ids": scene.ids,
    }


class Vote(Contract):
    choice: Literal["A", "B", "tie"]
    reason: str = Field(min_length=1, max_length=700)


def compare(
    task: CreativeSession,
    before: bytes,
    after: bytes,
    *,
    label: str = "world-vote",
    criteria: Record | None = None,
) -> Record:
    """同一组实拍交换排列后独立判读。分歧、平局和无效答复均保留现有版本。"""
    if before == after:
        return {"selected": "first", "reason": "实拍未改变"}

    def check(data: Record) -> None:
        Vote.model_validate(data)

    votes = []
    for i, pair in enumerate(((before, after), (after, before))):
        raw = task.ask(
            f"{label}-{i}",
            """你是独立电影美术审片人。两套整景按完全相同的三个机位排列。对照题意和参考图，按主角形体结构、朝向、场景空间层次、材质与光影可信度评判。指出具体画面证据。忽略顺序，差距不明显选 tie。严格输出一个对象 {"choice":"A或B或tie","reason":"依据"}。""",
            criteria or {},
            check,
            (("A", pair[0]), ("B", pair[1])),
            attempts=1,
        )
        votes.append(raw)
    win = [v["choice"] for v in votes] == ["B", "A"]
    return {"selected": "refit" if win else "first", "votes": votes}


def refit_stage(
    first: Stage, original: Workshop, changed: Workshop, review: Review, motion: Motion
) -> Stage:
    """父任务核对两个版本。只复用完全未改且已校验的委托，禁止新布局冒领旧资产。"""
    plan = review.apply(first.plan)
    ids = {f.id for f in review.fixes}
    if changed.failed or {p.slot for p in changed.parts} != ids:
        raise ValueError("局部重建未完整交付")
    stamp = revision(plan)
    original_stamp = revision(first.plan)
    keep = []
    for p in original.parts:
        if p.revision != original_stamp or p.source != sha(encode(p.fragment)):
            raise ValueError("原始资产在返修期间变更")
        if p.slot not in ids:
            keep.append(Prototype(stamp, p.slot, p.source, p.fragment))
    parts = [*keep, *changed.parts]
    if {p.slot for p in parts} != assignments(plan).keys():
        raise ValueError("缺少精模分支")
    spec, focus = assemble(plan, parts)
    spec = attach_motion(spec, focus, motion.model_dump())
    spec["camera"] = first.spec["camera"]
    result = Stage(plan, spec, focus, first.shots, inspect_world(spec, focus, first.shots))
    check_shots(project(result), result.shots)
    return result


def regression(before: Stage, after: Stage) -> bool:
    if before.cameras() != after.cameras() or before.shots != after.shots:
        return True
    b, a = before.evidence, after.evidence
    if set(a["issues"]) - set(b["issues"]):
        return True
    for key in ("emptyViews", "blockedViews"):
        if a["metrics"][key] > b["metrics"][key]:
            return True
    return bool(
        b["metrics"]["maxSubjectDisplacement"] and not a["metrics"]["maxSubjectDisplacement"]
    )


async def review_world(
    task: CreativeSession,
    workers: WorkerPool,
    first: Stage,
    assets: Workshop,
    motion: Motion,
    sheet: bytes,
    front: bytes,
    *,
    parallel: bool,
) -> tuple[Stage, Record]:
    from dataclasses import replace

    if task.calls + 4 > task.budget:
        return first, {"selected": "first", "reason": "不足以完成整套审图、重建与对照"}
    try:
        review = await asyncio.to_thread(critique, task, first, sheet, front)
    except InvalidCandidate:
        return first, {"selected": "first", "reason": "审图建议未通过契约"}
    fixes = {f.id: f.instruction for f in review.fixes}
    if not fixes or task.calls + len(fixes) + 2 > task.budget:
        return first, {"selected": "first", "reason": "无返修建议" if not fixes else "返修预算不足"}
    brief = replace(first, plan=review.apply(first.plan))
    changed = await build_groups(
        task, workers, brief, sheet, parallel=parallel, fixes=fixes, prior=assets.designs
    )
    rejected: Record = {}
    if any(
        p.revision != revision(brief.plan) or p.source != sha(encode(p.fragment))
        for p in changed.parts
    ):
        raise ValueError("返修资产版本不一致")
    choices = [review]
    if len(fixes) > 1:
        choices.extend(Review(notes=review.notes, fixes=[f]) for f in review.fixes)
    for subset in choices:
        # 完整提交不适配资源或镜头时，按审图优先级只重放一个独立的局部补丁。
        # 组的尺寸、复制次数和独立设计保持不变，完整重算承托、可见性及轨迹。
        ids = [f.id for f in subset.fixes]
        partial = subset.apply(first.plan)
        parts = [replace(p, revision=revision(partial)) for p in changed.parts if p.slot in ids]
        try:
            candidate = await asyncio.to_thread(
                refit_stage, first, assets, Workshop(parts, {}, {}), subset, motion
            )
            if regression(first, candidate):
                raise ValueError("镜头、主体或转身观测退化")
        except ValueError as exc:
            rejected[",".join(ids)] = str(exc)[:350]
            continue
        break
    else:
        return first, {"selected": "first", "reason": "重建未通过整景核验", "rejected": rejected}
    try:
        task.save("refit", record(candidate))
        views = await render_batch(workers, candidate.spec, candidate.cameras())
        compare_sheet = proof_sheet(views).png
        task.journal("refit.png", compare_sheet)
        task.journal("refit-front.png", views[0])
    except ValueError as exc:
        return first, {"selected": "first", "reason": str(exc)[:350]}
    try:
        evaluation = await asyncio.to_thread(compare, task, sheet, compare_sheet)
    except InvalidCandidate:
        return first, {"selected": "first", "reason": "双向审片未能完成"}
    from toolkits.studio_chat.world_grade import grade_world

    return await grade_world(
        task,
        workers,
        first,
        candidate,
        sheet,
        compare_sheet,
        {**evaluation, "compared": ids, "rejected": rejected},
        front,
        views[0],
    )
