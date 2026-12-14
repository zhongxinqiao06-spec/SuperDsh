"""固定机位与几何版本，独立处理材质、雾与主光；允许从两版中保留更准确的形体。"""

import asyncio
from copy import deepcopy
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.graphics import proof_sheet
from toolkits.studio_chat.scene import validate_scene
from toolkits.studio_chat.scene_geometry import Light, Material
from toolkits.studio_chat.world_camera import inspect_world
from toolkits.studio_chat.world_detail import detail_sheet
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_parallel import WorkerPool, render_batch
from toolkits.studio_chat.world_plan import Color, Contract


class Grade(Contract):
    """材质补丁限已存在的 id。透明度改变会影响遮挡，必须重新测量。"""

    source: Literal["first", "refit"]
    reason: str = Field(min_length=1, max_length=650)
    materials: list[Record] = Field(default_factory=list, max_length=18)
    ambient: float | None = Field(default=None, ge=0, le=1)
    background: Color | None = None
    horizon: Color | None = None
    light: Light | None = None
    fogDensity: float | None = Field(default=None, ge=0)
    bloom: float | None = Field(default=None, ge=0, le=3)


def paint(stage: Stage, grade: Grade) -> Stage:
    spec = deepcopy(stage.spec)
    changes = grade.model_dump(exclude_none=True)
    table = {m["id"]: m for m in spec["materials"]}
    seen = set()
    for edit in grade.materials:
        k = edit["id"]
        if k not in table or k in seen:
            raise ValueError("只能改所选版本中存在的材质，每种一次")
        seen.add(k)
        mat = Material.model_validate({**table[k], **edit})
        table[k].update(mat.model_dump())
    for key in ("ambient", "background", "horizon", "light"):
        if key in changes:
            spec[key] = changes[key]
    if grade.fogDensity is not None:
        if not spec["effects"].get("fog"):
            raise ValueError("本场景未布置雾层")
        spec["effects"]["fog"]["density"] = grade.fogDensity
    if grade.bloom is not None:
        spec["effects"]["bloom"] = grade.bloom
    spec = validate_scene(spec)
    return Stage(
        stage.plan, spec, stage.ids, stage.shots, inspect_world(spec, stage.ids, stage.shots)
    )


_GRADE = """
证据板左上是实际整景、右上为同帧的主体局部、下排是三机位。只看右上的轮廓、部件附着和比例确定正确几何，切勿把光照明暗或图案当作真实结构。再结合整景独立解决颜色和条纹等材质问题。
做整景最终的摄影和材质校正。两版机位完全相同。先独立看哪一版物体形体和空间最正确，再用材质和照明找回题意和参考图要求的颜色、明暗、纹理、光影和视觉焦点。不要因某版颜色或条纹正确就保留它的错误几何。用表面图案补回缺失的条纹、重复窗灯、石材等，避免平涂白模。注意雾吞没主角、发光物体没有光感、前景抢光和单一大色板。重点修正这些问题，使画面有电影感。
严格输出一个对象 {"source":"first或refit","reason":"理由","materials":[{"id":"所选版本中的完整材质id","color":"#RRGGBB","gain":1,"emission":0}]}。可选顶层 ambient(0~1)、light:{direction:指向光源的向量,intensity:0~3,color,shadows:true}、background、horizon、fogDensity(仅已有雾层)、bloom(0~3)。
最多18种材质，只写要改的字段。gain 是线性亮度倍数(0.0625~32)。emission 0~3，roughness/metallic 0~1，opacity 0.05~1。全息材质有点阵滤光且经透明度和雾层衰减，若偏暗须优先按曝光档数提高gain，每提高1档乘2，保留受光体积。可给材质覆盖完整surface:{kind:grid/stripes/dots/grain/gradient,color,repeat:[横向个数,竖向个数],density:0~1,fill:0.01~1,emission:0~8}，stripes是横带，grid是重复窗格。禁止修改几何、相机、动画。"""


def _palette(s: Stage) -> Record:
    spec = s.spec
    return {
        "光源": spec["light"],
        "环境": spec["ambient"],
        "天顶": spec["background"],
        "地平线": spec["horizon"],
        "雾": spec["effects"].get("fog"),
        "全息材质": spec["effects"]["hologram"],
        "材质": [
            Material.model_validate(m).model_dump(exclude_defaults=True, exclude_none=True)
            for m in spec["materials"]
        ],
    }


async def grade_world(
    task: CreativeSession,
    workers: WorkerPool,
    first: Stage,
    refit: Stage,
    original: bytes,
    alternative: bytes,
    decision: Record,
    front: bytes,
    refit_front: bytes,
) -> tuple[Stage, Record]:
    """保留几何对照的胜者作基线。独立调光后再盲评，任何分歧都不替换基线。"""
    from toolkits.studio_chat.world_quality import compare, record, regression

    baseline = refit if decision["selected"] == "refit" else first
    if task.calls + 4 > task.budget:
        return baseline, decision
    original = await asyncio.to_thread(detail_sheet, first, original, front)
    alternative = await asyncio.to_thread(detail_sheet, refit, alternative, refit_front)
    task.journal("first-detail.png", original)
    task.journal("refit-detail.png", alternative)
    pixels = alternative if baseline is refit else original
    options = {"first": first, "refit": refit}
    results = []

    def check(raw: Record) -> None:
        proposal = Grade.model_validate(raw)
        result = paint(options[proposal.source], proposal)
        if regression(baseline, result):
            raise ValueError("调光后遮挡或主体可见性退化")
        results.append(result)

    try:
        change = await asyncio.to_thread(
            task.ask,
            "world-grade",
            _GRADE,
            {k: _palette(s) for k, s in options.items()},
            check,
            (("first", original), ("refit", alternative)),
            attempts=2,
        )
    except InvalidCandidate:
        return baseline, {**decision, "lighting": "调光方案未通过检查"}
    result = results[0]
    try:
        views = await render_batch(workers, result.spec, result.cameras())
        final = proof_sheet(views).png
        task.journal("grade.png", final)
        task.journal("grade-front.png", views[0])
        task.save("grade", record(result))
        final = await asyncio.to_thread(detail_sheet, result, final, views[0])
        task.journal("grade-detail.png", final)
    except ValueError as exc:
        return baseline, {**decision, "lighting": str(exc)[:240]}
    try:
        light_vote = await asyncio.to_thread(compare, task, pixels, final, label="world-grade-vote")
    except InvalidCandidate:
        return baseline, {**decision, "lighting": "调光后未完成双向盲评"}
    win = light_vote["selected"] == "refit"
    selection = {
        "selected": "grade" if win else decision["selected"],
        "source": change["source"] if win else decision["selected"],
        "geometry": decision,
        "lighting": {"accepted": win, "votes": light_vote.get("votes", [])},
    }
    return (result if win else baseline), selection
