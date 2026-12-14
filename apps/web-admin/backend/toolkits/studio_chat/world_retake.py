"""根据实际成片的抽帧诊断重建主演。镜头、环境、运动和占用空间保持不变。"""

import asyncio
from copy import deepcopy

from toolkits.studio_chat.art_movie import check_shots
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.scene import scene_report, validate_scene
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import assignments
from toolkits.studio_chat.world_asset import ASSET_GUIDE, compile_asset
from toolkits.studio_chat.world_camera import inspect_world
from toolkits.studio_chat.world_detail import detail_sheet
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_quality import compare, project, record, regression

_REVISION = """
你负责电影最后一次主体返修。对照原题、参考图、成片抽帧及缺陷清单，从零设计这个运动主体的完整局部几何，其他场景由程序原样保留。若缺陷只在环境且主体无需重做，请仅返回 {"keep":true}。
构件尺寸和接合必须真实。先分辨主躯干与附属构件的真实比例和外形；只做真实构件，条纹、窗格和装饰需用surface。绝不靠漂浮的色块或薄板遮盖错误。不做尾迹、粒子、重复内核或其他特效几何。若主体有明确前后，头部和尾部不要做成两端对称尖头，主干粗细要有真实变化，主要分支要足够舒展并错开投影。参考图朝向优先。轴为长轴的放样sections是每个截面的完整[x,y,z,半径1,半径2]，axis字段是第一个半径方向，不能平行于路径。镜头从+Z看-X是画面左侧，Y向上。
特别注意画面中真实光影。暗淡的透明发光材质需用gain(线性亮度倍数1~32)补足曝光，保留体积与清晰边缘。普通实体用明暗和真实材质图案，原题指定配色和条纹一定要清楚可见。只提交局部材料和部件。"""


def budget(scene: Stage) -> Record:
    slot = scene.plan.slots[0]
    params = assignments(scene.plan)[slot.id]
    keep = [o for o in scene.spec["objects"] if o["id"] not in scene.ids]
    return {
        **params,
        "objects": min(80, 512 - len(keep)),
        "materials": min(20, 64 - len({o["material"] for o in keep})),
        "meshes": min(32, 48 - len({o["mesh"] for o in keep})),
    }


def separation(spec: Record, ids: list[str]) -> tuple[float, str]:
    """检测能把整个主演切成两半的空带，仅作退化保护，包围盒相交不代表真实连接。"""
    objects = scene_report({**spec, "width": 192, "height": 112, "samples": 1})["objects"]
    assert isinstance(objects, list)
    worst = (0.0, "")
    members = [r for r in objects if r["id"] in ids]
    for i, name in enumerate("XYZ"):
        intervals = sorted((r["worldMin"][i], r["worldMax"][i], r["id"]) for r in members)
        start, end, _ = intervals[0]
        span = max(high for _, high, _ in intervals) - start
        for lo, hi, key in intervals[1:]:
            if span > 0 and lo > end:
                worst = max(
                    worst,
                    ((lo - end) / span, f"{name} 方向在 {key} 之前有 {lo - end:.3f} 的贯穿空隙"),
                )
            end = max(end, hi)
    return worst


def rebind(scene: Stage, data: Record) -> Stage:
    """只替换主演独占的资源。保留跨组共享网格并重新绑定所有新构件到原运动轨道。"""
    params = budget(scene)
    actor = scene.plan.slots[0]
    center = list(actor.base)
    center[1] += actor.size[1] * 0.5
    frag = compile_asset(data, **{**params, "origin": center})
    spec = deepcopy(scene.spec)
    old = set(scene.ids)
    if old != {o["id"] for o in spec["objects"] if o["id"].startswith(actor.id + ".")}:
        raise ValueError("主演身份不完整")
    keep = [o for o in spec["objects"] if o["id"] not in old]
    mats = {o["material"] for o in keep}
    meshes = {o["mesh"] for o in keep}
    # 跨组复用过的模板可能仍用原主演的前缀，新网格必须取不冲突的身份。
    aliases = {}
    for i, m in enumerate(frag["meshes"]):
        if m["id"] in meshes:
            new = f"{actor.id}.retake{i}"
            if new in meshes:
                raise ValueError("模板命名冲突")
            aliases[m["id"]] = new
            m["id"] = new
    for obj in frag["objects"]:
        obj["mesh"] = aliases.get(obj["mesh"], obj["mesh"])
    spec["objects"] = frag["objects"] + keep
    spec["materials"] = frag["materials"] + [m for m in spec["materials"] if m["id"] in mats]
    spec["meshes"] = frag["meshes"] + [m for m in spec["meshes"] if m["id"] in meshes]
    fx = spec["effects"]
    fx["hologram"] = [m for m in fx["hologram"] if m in mats]
    if actor.hologram:
        fx["hologram"].extend(m["id"] for m in frag["materials"])
    ids = [o["id"] for o in frag["objects"]]
    for motion in spec["motions"]:
        if set(motion["objects"]) != old:
            raise ValueError("无法重绑不属于主演的运动")
        motion["objects"] = ids
    spec = validate_scene(spec)
    gap, reason = separation(spec, ids)
    if gap > 0.05 and gap > separation(scene.spec, scene.ids)[0]:
        raise ValueError(
            reason
            + "。主体与附属件分离，检查实际连接点与尺度，用必要的连接件贯通，保留题意要求的材质颜色和图案"
        )
    candidate = Stage(scene.plan, spec, ids, scene.shots, inspect_world(spec, ids, scene.shots))
    if regression(scene, candidate):
        raise ValueError("重建造成遮挡、动作或漫游退化")
    check_shots(project(candidate), candidate.shots)
    return candidate


async def reconsider(
    task: CreativeSession, workers: WorkerPool, scene: Stage, audit: Record, frames: list[bytes]
) -> tuple[Stage, Record]:
    """仅在抽帧已发现缺陷且尚能完成独立复核时尝试一次，不循环烧额度。"""
    attempts = min(3, task.budget - task.calls - 6)
    refusal = {"selected": "first"}
    if attempts < 1 or not audit.get("reviewed") or not audit.get("remaining") or len(frames) != 3:
        return scene, {**refusal, "reason": "没有可执行的抽帧缺陷或余量不足"}
    candidates = []

    def check(data: Record) -> None:
        if data != {"keep": True}:
            candidates.append(rebind(scene, data))

    brief = {
        "预算": budget(scene),
        "全息": scene.plan.slots[0].hologram,
        "主视": scene.spec["camera"],
        "抽帧诊断": audit,
        "当前动作": scene.plan.action,
    }
    try:
        await asyncio.to_thread(
            task.ask,
            "world-retake",
            ASSET_GUIDE + _REVISION,
            brief,
            check,
            tuple((name, png) for name, png in zip(("首帧", "中帧", "末帧"), frames, strict=True)),
            attempts=attempts,
        )
    except InvalidCandidate as error:
        return scene, {**refusal, "reason": str(error)[:300]}
    try:
        if not candidates:
            return scene, {**refusal, "reason": "保留现有主演"}
        proposal = candidates[0]

        async def plate(stage: Stage, name: str) -> bytes:
            views = await render_batch(workers, stage.spec, stage.cameras())
            board = await asyncio.to_thread(detail_sheet, stage, proof_sheet(views).png, views[0])
            task.journal(name + ".png", board)
            return board

        before = await plate(scene, "before-retake")
        after = await plate(proposal, "after-retake")
        task.save("retake", record(proposal))
    except ValueError as error:
        return scene, {**refusal, "reason": str(error)[:300]}
    try:
        verdict = await asyncio.to_thread(
            compare,
            task,
            before,
            after,
            label="world-retake-vote",
            criteria={
                "复核范围": "世界背景与相机完全相同，禁止用环境差异判断。各图右上是主演细节放大。逐一检查主体真实外形、首尾方向和关键附属物，说明哪版解决已知缺陷又不遗漏用户要求。用原始参考图判断朝向。",
                "成片已知缺陷": audit["remaining"],
            },
        )
    except InvalidCandidate:
        return scene, {**refusal, "reason": "复评未完成"}
    verdict["original"] = sha(encode(scene.spec))
    return (proposal if verdict["selected"] == "refit" else scene), verdict
