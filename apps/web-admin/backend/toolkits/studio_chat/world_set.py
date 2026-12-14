"""环境委托只允许编辑未绑定的布景、材质规则和光照，主演和相机始终锁定。"""

from copy import deepcopy
from dataclasses import replace

from pydantic import Field

from toolkits.studio_chat.art_movie import check_shots
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import validate_scene
from toolkits.studio_chat.scene_effects import PointLight
from toolkits.studio_chat.scene_geometry import Light
from toolkits.studio_chat.world_camera import inspect_world
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_dress_palette import DressRule
from toolkits.studio_chat.world_dressing import DRESS_GUIDE, dress_world
from toolkits.studio_chat.world_observe import Plate
from toolkits.studio_chat.world_plan import Color, Contract, Name, WorldPlan
from toolkits.studio_chat.world_quality import project, regression


class SetPlan(Contract):
    """装饰可替换，光斑等辅助占位体可撤销。删改范围由父任务核对。"""

    reason: str = Field(min_length=1, max_length=660)
    rules: list[DressRule] = Field(max_length=23)
    remove: list[Name] = Field(default_factory=list, max_length=4)
    pointLights: list[PointLight] | None = Field(default=None, max_length=8)
    ambient: float | None = Field(default=None, ge=0, le=1)
    horizon: Color | None = None
    background: Color | None = None
    light: Light | None = None

    def verify(self, scene: Stage) -> None:
        """拒绝越界删除、重复、未知规则和同时删除并细化同一组。"""
        allowed = {s.id for s in scene.plan.slots[1:] if not s.hologram}
        removed = set(self.remove)
        changed = {r.id for r in self.rules}
        if len(removed) != len(self.remove) or len(changed) != len(self.rules) or removed & changed:
            raise ValueError("组不能重复或同时移除并细化")
        if not changed <= allowed or not removed <= _removable(scene):
            raise ValueError("不能修改主演、全息层、未知组或移除结构件")


def _removable(scene: Stage) -> set[str]:
    supports = {s.on for s in scene.plan.slots}
    return {
        s.id
        for s in scene.plan.slots[1:]
        if not s.detail and not s.hologram and s.id not in supports
    }


_DIRECT = """
你是布景和照明总监。依据用户原始意图、实拍和参考图，提升环境深度、内容密度、真实尺度和光照质感，避免单色积木、过强的光墙和无变化的阵列。主体由另一组负责，禁止更改。充分利用程序化规则完成前中远景，选用不同层级的材质、灯色和细节密度，避免把整块墙面涂亮或图案过密。保留原本重要的轮廓和空间逻辑。检查所有近景特别是地面，消除用悬浮实体平板冒充光效和投影的错误，有需要时直接用低强度衰减点光替代。对照真实场景坐标，切勿用实体绘制反射。
严格输出单一对象 {"reason":"依据可见画面的调整理由","rules":[...],"remove":["仅可撤销多余辅助实体的id"]}。可选顶层pointLights为覆盖后的完整点光列表[{position:[x,y,z],color:"#RRGGBB",intensity:0~20,radius:影响半径}]最多8个，light:{direction:指向光源向量,color,intensity:0~3,shadows:true}，ambient:0~1，horizon、background 地平线与天顶十六进制色。只写要调整的光照字段。remove最多4个，不能删主角、支撑、必要的真实景物或精修组。"""


def plan_set(task: CreativeSession, scene: Stage, plate: Plate, *, attempts: int = 2) -> SetPlan:
    """Flash 根据冻结的三机位选择细节层级，独立于主演改稿。"""

    def check(raw: Record) -> None:
        if isinstance(raw.get("remove"), list) and any(
            k not in _removable(scene) for k in raw["remove"]
        ):
            raise ValueError(
                "remove 含虚构或不可删除的组名。请改为 remove:[]，保持其他合法细节，不要删除任何实体"
            )
        SetPlan.model_validate(raw).verify(scene)

    raw = task.ask(
        "precision-set",
        DRESS_GUIDE + _DIRECT,
        {
            "场景意图": scene.plan.concept,
            "主相机": scene.spec["camera"],
            "不动的主演": scene.plan.slots[0].id,
            "可细化的环境组": [
                [s.id, s.design, s.shape, s.base, s.size, s.count]
                for s in scene.plan.slots[1:]
                if not s.hologram
            ],
            "可撤销辅助组范围": sorted(_removable(scene)),
            "现有点光": scene.spec["effects"].get("pointLights", []),
            "照明": {k: scene.spec[k] for k in ("light", "background", "horizon", "ambient")},
        },
        check,
        (("布景实拍", plate.front), ("多角度", plate.board)),
        attempts=attempts,
    )
    return SetPlan.model_validate(raw)


def apply_set(scene: Stage, plan: SetPlan) -> tuple[Stage, Record]:
    """先核实依赖再单独撤销辅助组，保持被其他组共用的网格与材质。"""
    plan.verify(scene)
    spec = deepcopy(scene.spec)
    data = scene.plan.model_dump()
    for field in ("light", "ambient", "horizon", "background"):
        val = plan.model_dump().get(field)
        if val is not None:
            spec[field] = data[field] = val
    if plan.pointLights is not None:
        lights = [light.model_dump() for light in plan.pointLights]
        spec["effects"]["pointLights"] = data["effects"]["pointLights"] = lights
    if plan.remove:
        data["slots"] = [s for s in data["slots"] if s["id"] not in plan.remove]
        spec["objects"] = [
            o for o in spec["objects"] if o["id"].split(".", 1)[0] not in plan.remove
        ]
        for label, key in (("meshes", "mesh"), ("materials", "material")):
            used = {o[key] for o in spec["objects"]}
            spec[label] = [x for x in spec[label] if x["id"] in used]
    layout = WorldPlan.model_validate(data)
    # 只校验。旧版轨道可能省略 phase、followers 等默认值，禁止校验过程改写原始运动数据。
    validate_scene(spec)
    stage = replace(
        scene, plan=layout, spec=spec, evidence=inspect_world(spec, scene.ids, scene.shots)
    )
    proposal, audit = dress_world(stage, [r.model_dump(exclude_none=True) for r in plan.rules])
    if regression(scene, proposal):
        raise ValueError("改动使主演、机位或漫游覆盖退化")
    check_shots(project(proposal), proposal.shots)
    return proposal, {**audit, "removed": plan.remove}
