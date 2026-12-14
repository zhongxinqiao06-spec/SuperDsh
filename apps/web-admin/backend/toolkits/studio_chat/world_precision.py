"""在固定整景上隔离造型与环境的影响。每一层只沿通过实拍和几何复核的分支继续。"""

import asyncio
from copy import copy

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.world_builder import reconstruct
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_film import Rasterize
from toolkits.studio_chat.world_jury import Exhibit, examine, judge
from toolkits.studio_chat.world_observe import Intent, inspect_intent, observe
from toolkits.studio_chat.world_parallel import WorkerPool
from toolkits.studio_chat.world_quality import record
from toolkits.studio_chat.world_set import SetPlan, apply_set, plan_set
from toolkits.studio_chat.world_surgery import improve


async def _direct(
    task: CreativeSession,
    current: Exhibit,
    parallel: bool,
    audit: Record | None,
    issues: list[str],
    frames: list[bytes] | None,
) -> tuple[Intent | None, SetPlan | None]:
    """两个独立诊断只读同一组原片，预分配请求上限，实际传输和私有日志仍由宿主控制。"""

    def actor(session: CreativeSession) -> Intent | None:
        try:
            return inspect_intent(session, current.scene, current.plate, audit=audit, frames=frames)
        except InvalidCandidate as exc:
            issues.append(str(exc))
            return None

    def lights(session: CreativeSession) -> SetPlan | None:
        try:
            return plan_set(session, current.scene, current.plate)
        except InvalidCandidate as exc:
            issues.append(str(exc))
            return None

    if audit is not None:
        # 成片补拍只重做已绑定的运动对象，不可在装饰层上重复叠加一遍相同的布景。
        return await asyncio.to_thread(actor, task), None
    if not parallel:
        return await asyncio.to_thread(actor, task), await asyncio.to_thread(lights, task)
    children = [copy(task), copy(task)]
    journals: list[dict[str, bytes]] = [{}, {}]
    for child, cache in zip(children, journals, strict=True):
        child.calls = 0
        child.budget = 2
        child.journal = cache.__setitem__
    try:
        # 线程内已发出的请求无法靠取消 asyncio 任务撤回。等两边都结束后结算，再透传原异常。
        a, b = await asyncio.gather(
            asyncio.to_thread(actor, children[0]),
            asyncio.to_thread(lights, children[1]),
            return_exceptions=True,
        )
        if isinstance(a, BaseException):
            raise a
        if isinstance(b, BaseException):
            raise b
        return a, b
    finally:
        task.calls += sum(c.calls for c in children)
        for trace in journals:
            for key, value in trace.items():
                task.journal(key, value)


async def refine_world(
    task: CreativeSession,
    workers: WorkerPool,
    scene: Stage,
    *,
    rasterize: Rasterize | None = None,
    parallel: bool = False,
    reserve: int = 0,
    audit: Record | None = None,
    frames: list[bytes] | None = None,
) -> tuple[Stage, Record]:
    """保护当前工程，独立验证主体、局部修订和程序化布景。为后续成片检查保留预算。"""
    task.require_output()
    if type(reserve) is not int or reserve < 0:
        raise ValueError("预留次数不合法")

    def left() -> int:
        return task.budget - task.calls - reserve

    async def collect(stage: Stage, name: str) -> Exhibit:
        plate = await observe(task, workers, stage, name, rasterize)
        return await asyncio.to_thread(examine, task, stage, plate, name)

    issues: list[str] = []
    result: Record = {"selected": "first", "issues": issues, "artApproved": False}
    if left() < 6:
        issues.append("可用次数不足以独立诊断与双向评审")
        task.save("precision-selection", result)
        return scene, result
    baseline = await collect(scene, "baseline")
    intent, plan = await _direct(task, baseline, parallel, audit, issues, frames)
    chosen = baseline
    if plan and not (
        plan.rules
        or plan.remove
        or plan.model_dump(exclude_none=True, exclude={"rules", "reason", "remove"})
    ):
        plan = None
    hold = 2 if plan else 0
    if intent and intent.action == "rebuild" and left() >= 4 + hold:
        try:
            model = await asyncio.to_thread(
                reconstruct,
                task,
                scene,
                intent,
                attempts=min(4, left() - 3 - hold),
                drafts=min(3, max(1, left() - 6 - hold)),
            )
        except InvalidCandidate as exc:
            issues.append(str(exc))
        else:
            trial = await collect(model.scene, "model")
            if left() >= 5 + hold:
                try:
                    patch = await asyncio.to_thread(
                        improve,
                        task,
                        scene,
                        model,
                        trial.plate,
                        intent,
                        trial.evidence,
                        attempts=min(4, left() - 4 - hold),
                    )
                except InvalidCandidate as exc:
                    issues.append(str(exc))
                else:
                    if patch:
                        edited = await collect(patch.scene, "corrected")
                        trial, result["surgery"] = await asyncio.to_thread(
                            judge,
                            task,
                            trial,
                            edited,
                            intent,
                            name="precision-surgery-screen",
                            scope="actor",
                            reserve=reserve + 2 + hold,
                        )
            chosen, result["actor"] = await asyncio.to_thread(
                judge,
                task,
                baseline,
                trial,
                intent,
                name="precision-actor",
                scope="actor",
                reserve=reserve + hold,
            )
    elif intent and intent.action == "rebuild":
        issues.append("本轮未预留足够的重建与实拍复审次数")
    if plan and intent:
        try:
            dressed, receipt = await asyncio.to_thread(apply_set, chosen.scene, plan)
        except ValueError as exc:
            issues.append("环境方案被拒绝 " + str(exc)[:240])
        else:
            task.save("precision-decoration", receipt)
            if dressed.spec != chosen.scene.spec:
                decor = await collect(dressed, "decorated")
                chosen, result["environment"] = await asyncio.to_thread(
                    judge,
                    task,
                    chosen,
                    decor,
                    intent,
                    name="precision-environment",
                    scope="set",
                    reserve=reserve,
                )
    result.update(
        selected="first" if baseline is chosen else "precision",
        spec=chosen.digest,
        original=baseline.digest,
        calls=task.calls,
    )
    task.save("precision-selection", result)
    task.save(
        "precision-final",
        {**record(chosen.scene), "plan": chosen.scene.plan.model_dump(), "calls": task.calls},
    )
    return chosen.scene, result
