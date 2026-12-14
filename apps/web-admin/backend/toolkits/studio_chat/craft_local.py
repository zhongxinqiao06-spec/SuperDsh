"""审图后的零件级几何返修。用同一机位、组装变换和正侧投影比较候选。"""

from copy import deepcopy

import numpy as np
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_inspection import (
    brief_evidence,
    guard_form,
    inspect_form,
)
from toolkits.studio_chat.craft_inspection import (
    side_view as _side,
)
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha


class LocalEdit(Contract):
    """目标仅为原始装配内的单个零件。字段由其几何类型限制。"""

    id: str = Field(min_length=1, max_length=64)
    set: Record = Field(min_length=1, max_length=8)


class Surgery(Contract):
    """单轮保留诊断和局部改动，禁止替换整份网格或画面。"""

    diagnosis: str = Field(min_length=1, max_length=950)
    edits: list[LocalEdit] = Field(min_length=1, max_length=6)


_ALLOWED = {
    "points",
    "size",
    "at",
    "rotation",
    "grid",
    "profile",
    "radius",
    "thickness",
    "edges",
    "camber",
    "roundStart",
    "roundEnd",
    "twist",
}


def operate(lens: Lens, raw: Record, hero: Record, plan: Surgery) -> Record:
    """编译编辑前后的局部坐标，仅移植指定物件，其余实例和世界变换逐字节保持。"""
    local = deepcopy(raw)
    by_id = {p["id"]: p for p in local["pieces"]}
    touched: set[str] = set()
    for edit in plan.edits:
        if edit.id not in by_id or edit.id in touched or edit.set.keys() - _ALLOWED:
            raise ValueError("须选不同的已有模型 ID，仅可指定允许的几何属性")
        obj = by_id[edit.id]
        if "orbit" in obj or "count" in obj:
            raise ValueError("不能拆改共享阵列，请选独立零件")
        obj.update(deepcopy(edit.set))
        touched.add(edit.id)
    old = sculpture(lens, raw, framed=False)
    after = sculpture(lens, local, framed=False)
    result = deepcopy(hero)
    originals = {o["id"]: o for o in old["objects"]}
    changed = {o["id"]: o for o in after["objects"]}
    meshes = {m["id"]: m for m in after["meshes"]}
    # 共享模板改用独立副本，避免影响未选中的同形对象。
    for index, instance in enumerate(result["objects"]):
        key = instance["id"]
        if key not in touched:
            continue
        src = originals[key]
        new = deepcopy(changed[key])
        ratio = float(
            np.median(np.asarray(instance["scale"]) / np.asarray(src.get("scale", [1] * 3)))
        )
        new["position"] = (
            (
                np.asarray(instance["position"])
                + ratio * (np.asarray(new["position"]) - src["position"])
            )
            .round(6)
            .tolist()
        )
        new["scale"] = (np.asarray(new.get("scale", [1] * 3)) * ratio).round(6).tolist()
        target = meshes[new["mesh"]]
        if {k: v for k, v in target.items() if k != "id"} == {
            k: v
            for k, v in next(m for m in hero["meshes"] if m["id"] == instance["mesh"]).items()
            if k != "id"
        }:
            new["mesh"] = instance["mesh"]
        else:
            new["mesh"] = f"revised.{index}"
            result["meshes"].append({**target, "id": new["mesh"]})
        result["objects"][index] = new
    used = {p["mesh"] for p in result["objects"] + result.get("arrays", [])}
    result["meshes"] = [m for m in result["meshes"] if m["id"] in used]
    if sha(encode(result)) == sha(encode(hero)):
        raise ValueError("局部几何没有变化")
    if len(prepare_rest(result)[1].triangles) > 18500:
        raise ValueError("改动后主体三角面超限")
    return result


_LOCAL = """
blade 允许修改 points（完整的3或4个三元弧线点）、thickness、twist，不能改 parent；basin 可改 at、radius、rotation。若修改母曲面也必须把受影响的连接部件纳入本次局部核验。
依据三维测量逐项消除断裂和遮挡，保留已接触的连接。对需要可见的薄件优先修正前后深度，而非强行放大，遇到遮挡应优先移动挡住其他件的大件或打开结构。rail只允许改edges、camber、thickness。参考图的剪影按长轴给出绝对边缘，截面注意半径和直径区别，若areaRatio偏大，削减外扩膨胀部分。切勿用直硬体积模拟发光带或烟雾。
你已拿到实拍正面、斜侧面和上次审图遗留问题，实施局部三维修形。只修真实的结构问题，优先比例、连接、识别特征、悬空、穿插和过薄的轮廓。
只输出 {diagnosis:哪处缺陷及证据,edits:[{id:原件ID,set:{仅需修改的几何字段}}]}。最多6个独立零件，不改阵列和材质、原件ID、类型、机位。控制点按原始装配中的1200×700画板，右下为正，z向观者为正。保持连接点。优先修最关键的少数几处，不必重写其他物件。
box/sphere/cylinder/cone/torus只改at、size或rotation；torus默认正对屏幕，宽、高、管径，水平躺放用rotation:[90,0,0]。
loft可改points完整的[x,y,z,正面半径,厚度半径]序列或twist和roundStart/roundEnd。tube为三元点列和radius。patch用grid覆盖完整3至4行等列三元控制点，避免交叉；可调thickness。lathe用profile、at和rotation，不用size。保留首尾的连接关系。只给修改的属性，不生成JSON路径。
"""


def refine_parts(
    task: CreativeSession,
    lens: Lens,
    raw: Record,
    hero: Record,
    issues: list[str],
    plan: Record | None = None,
) -> tuple[Record, Record]:
    """将首轮遗留问题变成实测多机位局部候选。选片和失败均保留证据。"""
    from toolkits.studio_chat.craft_critic import compare, metrics, save_version

    ids = {o.id for o in prepare_rest(hero)[0].objects}
    initial = inspect_form(hero, plan or {}, task.reference, lens.rect)
    task.save("local-measured", initial)
    first = save_version(task, "local-before", hero)
    oblique = render_scene(_side(hero))
    task.journal("local-side-before.png", oblique)
    report = scene_report({**hero, "width": 384, "height": 224, "samples": 1})
    objects = report["objects"]
    assert isinstance(objects, list)
    evidence = [[o["id"], o["bounds"], o["visiblePixels"]] for o in objects][:48]

    def trial(data: Record) -> Record:
        return operate(lens, raw, hero, Surgery.model_validate(data))

    def validate(data: Record) -> None:
        trial(data)

    if task.calls + 12 > task.budget:
        return hero, {"changed": False, "reason": "保留后续布景与审查预算"}
    try:
        proposal = task.ask(
            "geometry-edit",
            _LOCAL,
            {
                "目标": lens.silhouette,
                "审图问题": issues,
                "三维测量": brief_evidence(initial),
                "原始装配": raw["pieces"],
                "正面实际外框和可见像素": evidence,
            },
            validate,
            (("正面", first), ("斜侧", oblique)),
        )
        candidate = trial(proposal)
        second = save_version(task, "local-after", candidate)
        side = render_scene(_side(candidate))
        task.journal("local-side-after.png", side)
        measured = inspect_form(candidate, plan or {}, task.reference, lens.rect)
        task.save("local-remeasured", measured)
        stats: Record = {
            "geometryBlockers": guard_form(initial, measured),
            "before": metrics(hero, first, ids, task.reference),
            "after": metrics(candidate, second, ids, task.reference),
        }
        a = metrics(_side(hero), oblique, ids)
        b = metrics(_side(candidate), side, ids)
        stats["oblique"] = {"before": a, "after": b}
        if second == first and oblique == side:
            raise ValueError("修改没有可见效果")
        accepted, vote = compare(
            task,
            "geometry-review",
            first,
            second,
            stats,
            "正面和斜侧面的造型、装配与轮廓，忽略背景和色调",
            (oblique, side),
        )
        vote["editedIds"] = [e["id"] for e in proposal["edits"]]
        vote["unchangedIds"] = sorted(ids - set(vote["editedIds"]))
    except (InvalidCandidate, ValueError) as err:
        if not isinstance(err, InvalidCandidate) and str(err) != "修改没有可见效果":
            raise
        accepted = False
        vote = {"changed": False, "reason": str(err)[:150]}
    task.save("geometry-decision", vote)
    return (candidate if accepted else hero), vote
