"""整体验光、景深校正与精细布景。只接受明确字段的结构修订，逐次投影复查。"""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field

from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_blocking import exposure, visibility_guard
from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Color, Contract, Lens
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.craft_setting import Restage, recast
from toolkits.studio_chat.craft_stage import construct
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest

type _Vector = Annotated[
    list[Annotated[float, Field(ge=-2000, le=2000)]], Field(min_length=3, max_length=3)
]


class Solid(Contract):
    """一个装饰模块内的局部几何，原点在模块底部。"""

    type: Literal["box", "sphere", "cylinder", "cone"]
    at: _Vector
    size: _Vector
    color: Color
    emission: float = Field(default=0, ge=0, le=3)


class Cluster(Contract):
    x: float = Field(ge=-4000, le=4000)
    y: float = Field(ge=-500, le=2000)
    depth: float = Field(ge=0.1, le=15)
    count: int = Field(ge=1, le=24)
    step: _Vector
    parts: list[Solid] = Field(min_length=1, max_length=10)


class Update(Contract):
    index: int = Field(ge=0, le=11)
    set: Record


class Polish(Contract):
    diagnosis: str = Field(min_length=1, max_length=1200)
    lighting: Record = Field(default_factory=dict)
    updates: list[Update] = Field(default_factory=list, max_length=12)
    clusters: list[Cluster] = Field(default_factory=list, max_length=5)
    dustPower: float = Field(default=1, ge=0, le=4)
    lampPower: float | None = Field(default=None, ge=0, le=5)


def decorations(world: Record, parts: list[Cluster], *, prefix: str = "") -> Record:
    """构建不同批次的小尺度实物。前缀仅由宿主提供，防止新旧几何共用标识。"""
    unit = 20 / Projection(Camera.model_validate(world["camera"])).focal
    extra: Record = {"materials": [], "meshes": [], "objects": []}
    colors: dict[tuple[str, float], str] = {}
    shapes = set()
    for cluster in parts:
        for i in range(cluster.count):
            for solid in cluster.parts:
                if min(solid.size) <= 0:
                    raise ValueError("所有零件需要正尺寸")
                if solid.type not in shapes:
                    shapes.add(solid.type)
                    mesh: Record = {"id": prefix + "detail." + solid.type, "type": solid.type}
                    if solid.type != "box":
                        mesh["segments"] = 8
                    extra["meshes"].append(mesh)
                key = (solid.color, solid.emission)
                if key not in colors:
                    colors[key] = f"{prefix}accent{len(colors)}"
                    extra["materials"].append(
                        {
                            "id": colors[key],
                            "color": solid.color,
                            "emission": solid.emission,
                            "metallic": 0.25,
                            "roughness": 0.36,
                        }
                    )
                x, y, z = [a + b * i for a, b in zip(solid.at, cluster.step, strict=True)]
                extra["objects"].append(
                    {
                        "id": f"{prefix}extra{len(extra['objects'])}",
                        "mesh": prefix + "detail." + solid.type,
                        "position": [
                            (cluster.x + x) * unit,
                            (cluster.y + y) * unit,
                            -20 * cluster.depth + z * unit,
                        ],
                        "material": colors[key],
                        "scale": [max(0.002, a * unit) for a in solid.size],
                    }
                )
    return assemble(world, extra)


def revise_world(lens: Lens, hero: Record, layout: Layout, patch: Polish) -> Record:
    if patch.lighting.keys() - {
        "sky",
        "horizon",
        "fog",
        "extinction",
        "ambient",
        "bloom",
        "sun",
        "floorColor",
        "wave",
        "reflection",
    }:
        raise ValueError("lighting只能修改色彩、照明和水面")
    updated = Lens.model_validate({**lens.model_dump(), **patch.lighting})
    subject = deepcopy(hero)
    world = updated.world()
    for field in ("ambient", "background", "horizon", "light"):
        subject[field] = world[field]
    subject["effects"].update(world["effects"])
    data = layout.model_dump()
    for update in patch.updates:
        if update.index >= len(layout.courses) or update.set.keys() - {
            "gap",
            "near",
            "far",
            "height",
            "irregularity",
            "base",
            "accent",
            "count",
        }:
            raise ValueError("布景修改需要原有组的零基序号与有效字段")
        data["courses"][update.index].update(update.set)
    if patch.lampPower is not None:
        data["lampPower"] = patch.lampPower
    # 审图中新加的零件需在生成连续布景之前预留实例与材质名额，防止挤掉整次返修。
    reserve = sum(group.count * len(group.parts) for group in patch.clusters)
    pigments = len(
        {(part.color, part.emission) for group in patch.clusters for part in group.parts}
    )
    result = construct(
        subject, updated, Layout.model_validate(data), reserve=reserve, pigments=pigments
    )
    for part in result["effects"]["particles"]:
        part["intensity"] = min(10, part["intensity"] * patch.dustPower)
    return decorations(result, patch.clusters)


_REFINE = """
你是实拍审片师与置景设计师。观察最新完整画面，逐项检查与目标的偏差，在不破坏主体时优先改善最明显的空间、层次、光比与缺失的细节。返回 JSON
{diagnosis:具体问题,lighting:可选局部环境字段对象,updates:[{index:整数,set:字段对象}],lampPower:0~5环境灯光,dustPower:0~4粒子亮度倍率,clusters:小道具组数组}。
lighting只可改sky、horizon、fog、extinction(0~2)、ambient(0~1)、bloom(0~3)、floorColor、wave(0~1)、reflection(0~1)、sun(必须完整包含direction、color、intensity和shadows)。高光过曝或黑位丢失需主动纠正。
updates对原courses按从0开始的序号局部改，set只允许height(按主体深度画面全高的倍数)、gap(中轴到左右的距离占全宽比例)、near/far(主体深度的倍数)、irregularity、base、accent、count。保证真实消失线，避免召回相同元素。远近层次分明，保持主体通透、可见。
clusters可以补充题意中缺失的小尺度结构与前景道具，用真实几何构造，在分配的实例余量内。每组{x,y,depth,count,step:[dx,dy,dz],parts:[{type:box/sphere/cylinder/cone,at:[dx,dy,dz],size:[宽,高,厚],color:'#RRGGBB',emission:0~3}]}。
这里是世界坐标，主角深度处视野总宽1200高700，x为相对中轴左右偏移(左负右正)，y为底座离开水平地面的高度(水面与地面均为0)，depth是离镜头的正深度倍数(主体为1，前景0.1~1)，所有其他尺寸和增量为像素，Y向上，Z向观众。原点在组底，at是零件中心相对位置，step是重复时的增量，count整数1~24，parts每组最多10件，最多5组，最多12种颜色组合。注意立体透视和衔接。不得用整块遮挡物。输出紧凑内容。"""


def polish(
    task: CreativeSession, lens: Lens, hero: Record, layout: Layout
) -> tuple[Record, Record]:
    base = construct(hero, lens, layout)
    ids = {o.id for o in prepare_rest(hero)[0].objects}
    before = save_version(task, "environment", base)
    observed = metrics(base, before, ids, task.reference)
    visibility = exposure(base, ids)
    task.save("occlusion-world", visibility)

    def validate(result: Record) -> None:
        updated = revise_world(lens, hero, layout, Polish.model_validate(result))
        if base == updated:
            raise ValueError("请给出有依据的实体或灯光修改")

    request = {
        "镜头": lens.model_dump(),
        "布景": layout.model_dump(),
        "当前技术测量": observed,
        "环境遮挡占比outside及主要遮挡ID": visibility,
        "空间限制": "保持空间类型与光源逻辑，环境不得挡住主体。自然与室内按场所生成，课程只是色调、密度和地形提示。优先修复布景比例、地面关系和缺失道具。禁止空中漂浮的装饰。",
        "剩余实例": 512 - observed["instances"],
        "剩余材质": 64 - len(base["materials"]),
        "剩余面": 40000 - observed["triangles"],
    }
    # 先为镜头提案、交付复核和本轮匿名复审留出调用。缺预算时保留当前可交付布景。
    if task.budget - task.calls < 5:
        deferred: Record = {
            "changed": False,
            "passed": False,
            "remaining": ["优先保留镜头与交付复核预算，未追加环境修改"],
        }
        task.save("world-review-decision", deferred)
        return base, deferred
    try:
        data = task.ask(
            "repair-world",
            _REFINE,
            request,
            validate,
            (("实际画面", before),),
            attempts=min(4, task.budget - task.calls - 4),
        )
    except InvalidCandidate:
        vote: Record = {
            "changed": False,
            "passed": False,
            "remaining": ["布景修改未通过工程约束，保留原稿"],
        }
        task.save("world-review-decision", vote)
        return base, vote
    updated = revise_world(lens, hero, layout, Polish.model_validate(data))
    after = save_version(task, "corrected", updated)
    updated_visibility = exposure(updated, ids)
    accepted, vote = compare(
        task,
        "world-review",
        before,
        after,
        {
            "before": observed,
            "after": metrics(updated, after, ids, task.reference),
            "visibility": [visibility, updated_visibility],
            "geometryBlockers": visibility_guard(visibility, updated_visibility),
        },
        "完整三维画面",
        attempts=min(4, task.budget - task.calls - 3),
    )
    return check_setting(
        task,
        lens,
        hero,
        layout,
        updated if accepted else base,
        after if accepted else before,
        vote,
        Polish.model_validate(data) if accepted else None,
    )


def check_setting(
    task: CreativeSession,
    lens: Lens,
    hero: Record,
    plan: Layout,
    current: Record,
    image: bytes,
    vote: Record,
    patch: Polish | None,
) -> tuple[Record, Record]:
    """没有参考图作时代与地域锚点时，允许复审员否决通用高层立面。"""
    if (
        plan.setting != "legacy"
        or task.reference
        or vote["passed"]
        or task.budget - task.calls < 12
    ):
        return current, vote
    groups = [
        {"index": i, **course.model_dump()}
        for i, course in enumerate(plan.courses)
        if course.kind == "facade"
    ]
    if not groups:
        return current, vote
    heights = (
        {edit.index: edit.set["height"] for edit in patch.updates if "height" in edit.set}
        if patch
        else {}
    )
    for item in groups:
        if item["index"] in heights:
            item["height"] = heights[item["index"]]

    def apply(data: Record) -> Record:
        request = Restage.model_validate(data)
        if not request.changes:
            return current
        revised = recast(plan, request)
        if patch is None:
            return construct(hero, lens, revised)
        # 保留已获选的照明、装饰与间距，旧高度由新高度覆盖。
        adjusted = patch.model_copy(deep=True)
        for edit in adjusted.updates:
            if any(c.index == edit.index for c in request.changes):
                edit.set.pop("height", None)
        return revise_world(lens, hero, revised, adjusted)

    def validate(data: Record) -> None:
        apply(data)

    try:
        change = task.ask(
            "setting",
            "核查画面背景的建筑时代、用途和环境。facade是带密集窗格的现代塔楼。仅在它和题意冲突时替换。"
            "输出{diagnosis:原因,changes:[{index:原序号,kind:替代结构,height:相对主角距离处全画面高度的倍数0.001~4}]}，"
            "可选gable双坡屋顶低层房屋、masonry平顶砌体、colonnade柱列、grove树林、ridge山脊、terrace台地。"
            "保留视野和纵深，低层住宅要比高楼明显矮。没有冲突时changes为空数组。",
            {"候选立面": groups, "复审": vote["remaining"]},
            validate,
            (("当前实拍", image),),
        )
        result = apply(change)
        if result == current:
            return current, vote
        after = save_version(task, "restaged", result)
        ids = {o.id for o in prepare_rest(hero)[0].objects}
        accepted, decision = compare(
            task,
            "setting-review",
            image,
            after,
            {"before": metrics(current, image, ids), "after": metrics(result, after, ids)},
            "完整三维画面，特别核查建筑时代、环境语义和相互遮挡",
        )
        decision["previousReview"] = vote
        return (result if accepted else current), decision
    except InvalidCandidate:
        return current, vote
