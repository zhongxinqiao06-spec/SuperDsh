"""冻结整景后分发局部委托。分支没有公共场景写权限，由父任务核对版本和回执。"""

import asyncio
from copy import copy
from dataclasses import dataclass

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import Prototype, assemble, assignments, revision
from toolkits.studio_chat.world_asset import ASSET_GUIDE, compile_asset
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_parallel import WorkerPool, compile_batch
from toolkits.studio_chat.world_plan import Slot

_RULES = """
以高水平电影原型制作执行这项委托。实拍中第一项为主演，其余为布景。粗模形状仅表示空间，不能照着粗模做最终轮廓。遵循总图的方向、色调和比例。考虑真实物种/物件的必要分支、上下结构及承托。避免发光过曝、重叠的薄片、尖锐断开、规则积木感和几何噪点。相机在正Z看向负Z时，x代表画面横向，y是高度；以实际镜头为准。完整资产必须在局部中心设计，禁止把地形/其他组一起做进来。演员若有弯曲动作，脊轴符号指向末端。整个资产会统一变换，运动所需附件直接连到主体。建筑只做一个重复单元，把外墙、开窗、结构细节和必要的底座做在一起。注意不要重复建造已分给邻组的部分。
自主按预算分配细分，主体细腻完整，配角高效而有辨识性。严格输出materials和parts两项，控制在3500 tokens以内。"""


@dataclass
class Workshop:
    parts: list[Prototype]
    designs: dict[str, Record]
    failed: dict[str, str]


def single_unit(data: Record, s: Slot) -> Record:
    """识别整组重复已被逐件完全展开的声明，防止装配时出现 N² 个副本。"""
    parts = data.get("parts")
    if (
        s.count > 1
        and isinstance(parts, list)
        and parts
        and all(
            isinstance(row, dict) and row.get("count") == s.count and row.get("step") == s.step
            for row in parts
        )
    ):
        return {
            **data,
            "parts": [
                {k: v for k, v in row.items() if k not in {"step", "count"}} for row in parts
            ],
        }
    return data


def reclaim(
    scene: Stage,
    targets: list[Slot],
    limits: dict[str, Record],
    designs: dict[str, Record],
    deferred: dict[str, Record],
    failures: dict[str, str],
) -> None:
    """按整景实际消耗而非逐组配额复核超额设计。模板能跨组复用，实例必须按复制次数计。"""
    stamp = revision(scene.plan)

    def prototype(key: str, design: Record, params: Record) -> Prototype:
        fragment = compile_asset(design, **params)
        return Prototype(stamp, key, sha(encode(fragment)), fragment)

    parts = [prototype(key, design, limits[key]) for key, design in designs.items()]
    for s in targets:
        if s.id not in deferred:
            continue
        raised = {**limits[s.id], "objects": 512 // s.count, "materials": 64, "meshes": 48}
        data = deferred[s.id]
        try:
            candidate = prototype(s.id, data, raised)
            assemble(scene.plan, [*parts, candidate])
        except ValueError as exc:
            failures[s.id] = str(exc)[:250]
            continue
        parts.append(candidate)
        designs[s.id] = data
        limits[s.id] = raised
        del failures[s.id]


async def build_groups(
    task: CreativeSession,
    workers: WorkerPool,
    scene: Stage,
    sheet: bytes,
    *,
    parallel: bool = False,
    fixes: dict[str, str] | None = None,
    prior: dict[str, Record] | None = None,
) -> Workshop:
    """只有宿主显式允许并行传输时才并发询问；所有完成或被拒的答复均扣减总额度。"""
    plan = scene.plan
    stamp = revision(plan)
    limits = assignments(plan)
    targets = [s for s in plan.slots if s.id in limits and (fixes is None or s.id in fixes)]
    if not targets or (fixes is not None and set(fixes) - limits.keys()):
        raise ValueError("无效的局部委托")
    reserve = 2 if fixes is not None else 6
    attempts = min(3, (task.budget - task.calls - reserve) // len(targets))
    if attempts < 1:
        raise ValueError("剩余预算不足以覆盖既定装配和复核")
    wave = "refit" if fixes is not None else "asset"
    ids = [s.id for s in targets]
    task.save(
        wave + "-contracts",
        {"revision": stamp, "limits": {k: limits[k] for k in ids}, "parallel": parallel},
    )
    parallelism = 2 if parallel else 1

    # 复制调用计数与收据，不重复缩放参考图；只有父任务按固定顺序写日志。
    def branch(i: int) -> tuple[int, list[tuple[str, bytes]], Record | None, str]:
        item = targets[i]
        notes: list[tuple[str, bytes]] = []
        child = copy(task)
        child.calls = 0
        child.budget = attempts
        child.journal = lambda key, blob: notes.append((key, blob))
        params = limits[item.id]
        info: Record = {
            "构图": plan.concept,
            "主机位": scene.spec["camera"],
            "当前委托": item.model_dump(exclude_none=True, exclude_defaults=True),
            "邻组": [[s.id, s.design, s.base, s.size] for s in plan.slots if s.id != item.id],
            "预算": params,
            "职责": "主演完整装配，" + plan.action
            if item == plan.slots[0]
            else "环境原型，严格按单件尺寸制作",
        }
        if fixes is not None:
            info.update(
                {"返修要求（优先于原设计）": fixes[item.id], "原设计": (prior or {}).get(item.id)}
            )

        def check(data: Record) -> None:
            # 对失败声明立即回传具体原因，避免用装配失败重抽全部分组。
            compile_asset(single_unit(data, item), **params)

        try:
            design = child.ask(
                f"world-{wave}-{i}",
                ASSET_GUIDE + _RULES,
                info,
                check,
                (("整景三机位", sheet),),
                attempts=attempts,
            )
        except InvalidCandidate as exc:
            return child.calls, notes, single_unit(exc.candidate, item), str(exc)[:260]
        return child.calls, notes, single_unit(design, item), ""

    designs: dict[str, Record] = {}
    failures: dict[str, str] = {}
    deferred: dict[str, Record] = {}
    for start in range(0, len(targets), parallelism):
        indices = list(range(start, min(start + parallelism, len(targets))))
        # 先预留再分派。传输中断时不自动重发，留给宿主查验原请求。
        task.calls += len(indices) * attempts
        results = await asyncio.gather(
            *(asyncio.to_thread(branch, i) for i in indices), return_exceptions=True
        )
        for i, r in zip(indices, results, strict=True):
            if isinstance(r, BaseException):
                raise r
            used, entries, answer, reason = r
            task.calls -= attempts - used
            for name, blob in entries:
                task.journal(name, blob)
            if not reason and answer is not None:
                designs[ids[i]] = answer
            else:
                failures[ids[i]] = reason
                if answer:
                    deferred[ids[i]] = answer
    if deferred:
        await asyncio.to_thread(reclaim, scene, targets, limits, designs, deferred, failures)
    jobs = [dict(data=design, **limits[k]) for k, design in designs.items()]
    fragments = await compile_batch(workers, jobs) if jobs else []
    if revision(plan) != stamp:
        raise ValueError("总图变更，拒绝之前的委托结果")
    parts = [
        Prototype(stamp, key, sha(encode(fragment)), fragment)
        for key, fragment in zip(designs, fragments, strict=True)
    ]
    task.save(
        wave + "-outputs",
        {
            "revision": stamp,
            "groups": {p.slot: p.source for p in parts},
            "failed": failures,
            "allocated": limits,
            "designs": designs,
        },
    )
    return Workshop(parts, designs, failures)
