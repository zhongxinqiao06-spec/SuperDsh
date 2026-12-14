"""在拟合后的真实画板坐标中补建细节，仅允许替换或去除尚未锁定的非承重小件。"""

from copy import deepcopy

from pydantic import Field

from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_inspection import (
    brief_evidence,
    guard_form,
    inspect_form,
    side_view,
)
from toolkits.studio_chat.craft_join import close_seams
from toolkits.studio_chat.craft_sculpt import _component
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import prepare_rest


class Retouch(Contract):
    """替换通过复用同一 ID 声明。新建零件只能引用已有材质。"""

    diagnosis: str = Field(min_length=1, max_length=720)
    remove: list[str] = Field(default_factory=list, max_length=8)
    pieces: list[Record] = Field(default_factory=list, max_length=8)


def apply_details(hero: Record, allowed: set[str], patch: Retouch) -> Record:
    """不重排原主体和材质。清理无引用网格，实际展开后复查面数和标识冲突。"""
    result = deepcopy(hero)
    existing = {obj["id"] for obj in hero["objects"]}
    keys = [p["id"] for p in patch.pieces]
    drop = set(patch.remove)
    if (
        not (keys or drop)
        or drop.intersection(keys)
        or len(set(keys)) != len(keys)
        or len(drop) != len(patch.remove)
    ):
        raise ValueError("至少一项实际改动，同一 ID 不得重复操作")
    replaced = drop | (existing.intersection(keys))
    if not replaced <= allowed or not drop <= existing:
        raise ValueError(
            f"以下ID不允许拆改，请从remove和pieces中都去掉这些ID，只提交剩余的合法编辑 {sorted((replaced - allowed) | (drop - existing))}"
        )
    result["objects"] = [p for p in result["objects"] if p["id"] not in replaced]
    for piece in patch.pieces:
        if (
            piece.get("kind") not in {"tube", "loft", "sphere", "rail"}
            or {"orbit", "count", "step"} & piece.keys()
        ):
            raise ValueError("仅支持独立的细节零件")
        layer = _component(result, piece)
        result = assemble(result, layer)
    used = {o["mesh"] for o in result["objects"] + result.get("arrays", [])}
    result["meshes"] = [m for m in result["meshes"] if m["id"] in used]
    if len(prepare_rest(result)[1].triangles) > 18500:
        raise ValueError("超过细节面数预算，请减少细分")
    return result


_DETAIL = """
你在做参考图的三维造型终审，已有剪影拟合和粗曝光。只看主体，绝不评价背景或UI。对照真实图片消除不自然、不属于实物的额外几何，尤其应由光效表达的悬空杆线、遮在识别细节上的装饰块、突兀的内层孤立发光体。忠实修复主角表面、附件连接点和细节形状。优先消除明显错误。不要凭空添装饰。
输出 {diagnosis:具体分析,remove:[删掉无依据的小件ID],pieces:[替换或新增细件]}。替换只需在pieces复用原id，不写到remove。仅能删除替换可选ID。每项有id、material(已有材质id)、kind。kind为tube写points三元点数组和radius；loft写points五元点数组[x,y,z,侧半径,厚度半径]至少3点、正半径，末端可双零；sphere写at和size两个三元组；均不写重复件。最多8件，几何务必贴合表面。使用当前1200×700画板绝对坐标，左上为0，x向右y向下，z向观者，主体中心约z0，正面外壳接近同一截面半径的正值。实拍外框是[x,y,宽,高]。"""


def retouch(
    task: CreativeSession, lens: Lens, plan: Record, hero: Record, reviews: list[Record]
) -> Record:
    """有参考图时在相同机位复核细部，几何和盲评共同通过方可采用。"""
    if not task.reference or task.budget - task.calls < 19:
        return hero
    front = save_version(task, "detail-source", hero)
    side = render_scene(side_view(hero))
    before = inspect_form(hero, plan, task.reference, lens.rect)
    seen = scene_report({**hero, "width": 600, "height": 350, "samples": 1})["objects"]
    assert isinstance(seen, list)
    bounds = {o["id"]: [round(n * 2, 1) for n in o["bounds"]] if o["bounds"] else [] for o in seen}
    ids = set(bounds)
    # 结构图可被后续重构替换。只锁定实际存在的子件所依赖的承载件。
    owners = {p["parent"] for p in before["joints"]}
    linked = {p["child"] for p in before["joints"]}
    protected = {s.split(".radial.")[0] for s in ids if ".radial." in s}
    max_area = max(r["projected"] for r in before["front"]["objects"])
    protected.update(
        r["id"] for r in before["front"]["objects"] if r["projected"] >= max_area * 0.5
    )
    allowed = {
        p["id"]
        for p in hero["objects"]
        if p["id"] not in owners | protected and ".radial." not in p["id"]
    }

    def check(data: Record) -> None:
        patch = Retouch.model_validate(data)
        if linked.intersection(patch.remove):
            raise ValueError("已建立连接的细件只允许同名替换，不得删除")
        apply_details(hero, allowed, patch)

    try:
        data = task.ask(
            "detail",
            _DETAIL,
            {
                "可选ID": sorted(allowed),
                "仅可同名替换不可删除": sorted(allowed & linked),
                "零件及外框": [[p["id"], p["material"], bounds[p["id"]]] for p in hero["objects"]][
                    :40
                ],
                "实测": brief_evidence(before),
            },
            check,
            (("当前主体", front), ("实际斜面", side)),
        )
        new = apply_details(hero, allowed, Retouch.model_validate(data))
        edited = {p["id"] for p in data.get("pieces", [])}
        links = [(p["child"], p["parent"]) for p in before["joints"] if p["child"] in edited]
        if links:
            new, log = close_seams(new, links)
            task.save("detail-joints", log)
        after = inspect_form(new, plan, task.reference, lens.rect)
        task.save("detail-measured", after)
        image = save_version(task, "detail-candidate", new)
        other = render_scene(side_view(new))
        task.journal("detail-side.png", other)
        active = {o.id for o in prepare_rest(new)[0].objects}
        stats = {
            "before": metrics(hero, front, ids, task.reference),
            "after": metrics(new, image, active, task.reference),
            "oblique": {
                "before": metrics(side_view(hero), side, ids),
                "after": metrics(side_view(new), other, active),
            },
            "geometryBlockers": guard_form(before, after),
        }
        use, decision = compare(
            task,
            "detail-review",
            front,
            image,
            stats,
            "参考图中主角本体，忽略所有界面和环境。对比轮廓边缘、附属器官、虚假杆件与多余内层；逐个指出新增结构是否比原有细节自然。",
            (side, other),
        )
        reviews.append(decision)
        return new if use else hero
    except InvalidCandidate:
        reviews.append({"changed": False, "passed": False, "remaining": ["细节提案未通过校验"]})
        return hero
