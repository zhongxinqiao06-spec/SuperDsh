"""整景优先的离线编排。先确定取景空间，再并行制作，最后仅交付同一版场景。"""

import asyncio
from copy import copy

from toolkits.studio_chat.art_movie import produce
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import assignments, revision
from toolkits.studio_chat.world_blocking import check_layout
from toolkits.studio_chat.world_direction import Stage, direct_world_first, stage
from toolkits.studio_chat.world_film import Rasterize
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_precision import refine_world
from toolkits.studio_chat.world_quality import project, record, review_world
from toolkits.studio_chat.world_workshop import build_groups


async def design_world(
    task: CreativeSession,
    workers: WorkerPool,
    *,
    parallel: bool = False,
    precision: bool = False,
    rasterize: Rasterize | None = None,
    reserve: int = 0,
) -> tuple[Stage, Record]:
    """在同一任务预算内完成整景提案、试拍、布景、组装和交叉复核。"""
    task.require_output()
    initial, motion, sheet = await direct_world_first(task, workers)
    layout, sheet = await check_layout(task, workers, initial, motion, sheet)
    assets = await build_groups(task, workers, layout, sheet, parallel=parallel)
    if assets.failed or {p.slot for p in assets.parts} != assignments(layout.plan).keys():
        raise ValueError("尚有未完成的精修组，禁止将布局占位体当作成品交付")
    first = await asyncio.to_thread(stage, layout.plan, assets.parts, motion)
    task.save("first", record(first))
    views = await render_batch(workers, first.spec, first.cameras())
    proof = proof_sheet(views).png
    task.journal("first.png", proof)
    task.journal("front.png", views[0])
    # 在余量有限时，优先留出完整的结构建模、双向实拍和成片复核。
    # 两次诊断、初稿、独立校核、局部改稿和三组换序投票至少需要 11 次。
    review_budget = task.budget - reserve - 11 if precision else task.budget
    if not precision or review_budget - task.calls >= 4:
        reviewer = copy(task)
        reviewer.budget = review_budget
        try:
            final, verdict = await review_world(
                reviewer, workers, first, assets, motion, proof, views[0], parallel=parallel
            )
        finally:
            task.calls = reviewer.calls
    else:
        final, verdict = first, {"selected": "first", "reason": "预留精修和影片审查"}
    if precision:
        final, refinement = await refine_world(
            task, workers, final, parallel=parallel, rasterize=rasterize, reserve=reserve
        )
        verdict = {
            "selected": refinement["selected"]
            if refinement["selected"] != "first"
            else verdict["selected"],
            "assembly": verdict,
            "precision": refinement,
        }
    task.save("assembly-selection", verdict)
    task.save("assembly", {**record(final), "plan": final.plan.model_dump(), "calls": task.calls})
    return final, verdict


def deliver_world(
    task: CreativeSession,
    scene: Stage,
    verdict: Record,
    *,
    include_movie: bool,
    rasterize: Rasterize | None = None,
) -> Record:
    """同一版几何与运动导出 CPU 静帧、可选短片和独立 WebGL 查看器。"""
    task.require_output()
    delivery = produce(
        task,
        project(scene),
        scene.shots,
        include_movie=include_movie,
        webgl=True,
        rasterize=rasterize,
    )
    result: Record = {
        "model": "deepseek-flash",
        "calls": task.calls,
        "reference": task.original_reference_sha,
        "revision": revision(scene.plan),
        "spec": sha(encode(scene.spec)),
        "selection": verdict,
        "evidence": scene.summary(),
        "delivery": delivery,
        "artApproved": False,
        "published": False,
    }
    task.save("experience", result)
    return result


def prefer_retake(old: Record, new: Record) -> bool:
    """返修不能以失去有效抽检或新增严重问题为代价。"""
    return bool(new.get("reviewed") and (not new.get("blocking") or old.get("blocking")))


async def complete_world(
    task: CreativeSession,
    workers: WorkerPool,
    scene: Stage,
    verdict: Record,
    *,
    include_movie: bool,
    rasterize: Rasterize | None = None,
) -> Record:
    """初片、补拍各自持有完整媒体。整套通过后统一交给宿主，防止新旧 HTML 与影片混用。"""
    from toolkits.studio_chat.world_retake import reconsider

    task.require_output()

    async def capture(subject: Stage, selection: Record) -> tuple[Record, dict[str, bytes]]:
        files: dict[str, bytes] = {}
        child = copy(task)
        child.journal = files.__setitem__
        try:
            result = await asyncio.to_thread(
                deliver_world,
                child,
                subject,
                selection,
                include_movie=include_movie,
                rasterize=rasterize,
            )
        finally:
            task.calls = child.calls
        return result, files

    result, files = await capture(scene, verdict)
    review = result["delivery"].get("sampleReview", {})
    if include_movie and review.get("reviewed") and review.get("remaining"):
        frames = [
            files[name]
            for name in sorted(
                (n for n in files if n.startswith("frame-") and n.endswith(".png")),
                key=lambda n: int(n[6:-4]),
            )
        ]
        if "precision" in verdict:
            # 已通过装配的工程不可被旧版自由重画覆盖。补拍同样经过装配与换序复审。
            child = copy(task)
            child.journal = lambda key, content: task.journal("retake-" + key, content)
            try:
                candidate, decision = await refine_world(
                    child,
                    workers,
                    scene,
                    rasterize=rasterize,
                    reserve=4,
                    audit=review,
                    frames=frames,
                )
            finally:
                task.calls = child.calls
        else:
            candidate, decision = await reconsider(task, workers, scene, review, frames)
        task.save("retake-decision", decision)
        if candidate is not scene:
            new_selection = {"selected": "retake", "assembly": verdict, "review": decision}
            try:
                new, media = await capture(candidate, new_selection)
            except ValueError as exc:
                task.save("retake-refused", {"reason": str(exc)[:240]})
            else:
                if prefer_retake(review, new["delivery"].get("sampleReview", {})):
                    task.save("first-film-audit", review)
                    result, files, scene, verdict = new, media, candidate, new_selection
                else:
                    task.save("retake-refused", new["delivery"].get("sampleReview", {}))
    result["calls"] = task.calls
    task.save("selection", verdict)
    task.save("scene", {**record(scene), "plan": scene.plan.model_dump(), "calls": task.calls})
    for name, content in files.items():
        if name != "experience.json":
            task.journal(name, content)
    task.save("experience", result)
    return result
