"""专用工具包的离线入口。只允许宿主注入已获授权的 Flash 传输和私有回执，不注册新队列。"""

from toolkits.studio_chat.art_finish import finish_scene
from toolkits.studio_chat.art_movie import direct, produce
from toolkits.studio_chat.art_studio import create_scene
from toolkits.studio_chat.craft import design_experience
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_film import Rasterize
from toolkits.studio_chat.world_parallel import WorkerPool


class WorldSession(CreativeSession):
    """整景离线实验可显式申请更多复核次数。继承原有默认值，预算由宿主传入。"""

    max_budget = 48


def compose(task: CreativeSession, *, rounds: int = 3) -> Record:
    """按预算形成可重绘候选。返修后仍有问题时，增加一次整体重建与盲评。"""
    selected = create_scene(task, rounds=rounds)
    vote = selected["history"][-1]
    if (not vote["passed"] or vote["remaining"]) and task.calls + 5 <= task.budget:
        selected = finish_scene(task, selected)
    return selected


def create_experience(
    task: CreativeSession, *, rounds: int | None = None, include_movie: bool = True
) -> Record:
    """从一段题意和可选参考图生成工程、静帧、视频、离线交互，始终保留人工审批边界。"""
    task.require_output()
    # 显式设置轮数也必须经过主体验收，禁止从其他创作入口绕过。
    project = design_experience(task, rounds=1 if rounds is None else rounds)
    shots = direct(task, project)
    delivery = produce(task, project, shots, include_movie=include_movie)
    task.save("directed", {"project": project, "shots": shots.model_dump(), "calls": task.calls})
    receipt: Record = {
        "model": "deepseek-flash",
        "calls": task.calls,
        "reference": sha(task.reference) if task.reference else None,
        "spec": sha(encode(project["spec"])),
        "history": project["history"],
        "subject": project["subject"],
        "delivery": delivery,
        "artApproved": False,
        "published": False,
    }
    task.save("experience", receipt)
    return receipt


async def create_world_experience(
    task: CreativeSession,
    workers: WorkerPool,
    *,
    parallel: bool = False,
    include_movie: bool = True,
    rasterize: Rasterize | None = None,
    precision: bool = True,
) -> Record:
    """专用整景入口。默认进行约束装配和几何复审，旧版审片路径可单独用于对照。"""
    from toolkits.studio_chat.world_studio import complete_world, design_world

    scene, verdict = await design_world(
        task,
        workers,
        parallel=parallel,
        precision=precision,
        rasterize=rasterize,
        reserve=4 if include_movie else 0,
    )
    return await complete_world(
        task, workers, scene, verdict, include_movie=include_movie, rasterize=rasterize
    )
