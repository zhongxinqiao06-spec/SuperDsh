"""独立重构后的材质复核。保持全部几何、动作、灯光与相机不变。"""

from copy import deepcopy

from pydantic import Field

from toolkits.studio_chat.art_direction import BAND
from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import prepare_rest


class Coat(Contract):
    """按原 ID 局部覆盖表面属性，只允许声明新主体的材质。"""

    reason: str = Field(min_length=1, max_length=800)
    materials: list[Record] = Field(max_length=32)
    hologram: list[str] = Field(max_length=32)


def _permitted(spec: Record, ids: set[str]) -> set[str]:
    scene, _ = prepare_rest(spec)
    return {o.material for o in scene.objects if o.id in ids} - {
        o.material for o in scene.objects if o.id not in ids
    }


def coat(spec: Record, ids: set[str], change: Coat) -> Record:
    """禁止编辑非主体的材质，即使模型给出了共享 ID。"""
    result = deepcopy(spec)
    permitted = _permitted(spec, ids)
    materials = {m["id"]: m for m in result["materials"]}
    if not set(change.hologram) <= permitted:
        raise ValueError(f"不能更改环境材质或引用旧材质，hologram 只能取自 {sorted(permitted)}")
    seen = set()
    for item in change.materials:
        key = item.get("id")
        if key not in permitted or key in seen:
            raise ValueError(f"只允许原有主体材质，每个ID一次，范围为 {sorted(permitted)}")
        seen.add(key)
        materials[key].update(item)
    fx = result["effects"]
    fx["hologram"] = [k for k in fx.get("hologram", []) if k not in permitted] + change.hologram
    if result == spec:
        raise ValueError("材质无实际改动")
    prepare_rest(result)
    return result


def restore_finish(
    task: CreativeSession, original: Record, hero: Record, spec: Record, history: list[Record]
) -> Record:
    """参考图逐次核色；无图时仅处理重构后丢失的材质。复查后才采用。"""
    tags = original["effects"].get("hologram", [])

    def transparent(s: Record) -> bool:
        return any(m.get("opacity", 1) < 1 for m in s["materials"])

    lost = (tags and not spec["effects"].get("hologram")) or (
        transparent(original) and not transparent(hero)
    )
    if (not lost and not task.reference) or task.budget - task.calls < 12:
        return spec
    ids = {o.id for o in prepare_rest(hero)[0].objects}
    permitted = _permitted(spec, ids)
    if not permitted:
        return spec
    front = save_version(task, "surface-before", spec)

    def validate(raw: Record) -> None:
        coat(spec, ids, Coat.model_validate(raw))

    try:
        raw = task.ask(
            "finish-repair",
            BAND
            + "按参考图与实拍对照，核对局部过曝、偏色、错误的实心色块和表层叠加。只修主体材质，复原层次、纹理、明暗与表面通透感。"
            "输出{reason:缺陷分析,materials:[{id,需要覆盖的字段}],hologram:[需要真实全息点阵的当前材质ID]}。"
            "materials和hologram中只能出现白名单中的ID。旧样本已移除名称，按外观功能映射到新结构。全息效果必须在hologram列表显式绑定，普通场景不要求则空数组。材料按id合并，允许color:#RRGGBB、opacity:0.05~1、emission:0~3、roughness:0~1、metallic:0~1、gain:0.0625~32、surface:{kind:gradient,color:#RRGGBB,emission:0~8,repeat:[1,1]}。基色偏上、第二色偏下。"
            "若无依据的内层造型抢眼、遮挡外壳，降低其不透明度和增益。避免发光材质叠加格窗纹理，点阵会自动生成，可用gradient实现上下不同色相，不要二次叠加grid。避免细条光源太亮。不同方向的介质叠加，按最终整体画面定色，不加新材质。",
            {
                "白名单": sorted(permitted),
                "旧外观样本": [
                    {"全息": m["id"] in tags, "属性": {k: v for k, v in m.items() if k != "id"}}
                    for m in original["materials"]
                ],
                "当前材质": [m for m in spec["materials"] if m["id"] in permitted],
                "当前引用": [[o["id"], o["material"]] for o in hero["objects"]],
            },
            validate,
            (("完整实拍", front),),
        )
        updated = coat(spec, ids, Coat.model_validate(raw))
        second = save_version(task, "surface-after", updated)
        use, vote = compare(
            task,
            "finish-review",
            front,
            second,
            {
                "before": metrics(spec, front, ids, task.reference),
                "after": metrics(updated, second, ids, task.reference),
            },
            "完整三维画面",
        )
        # 组合返修未获选时只保留模型明确指定的表面效果建议，独立核对，绝不恢复已否决的整组材料。
        if not use and task.reference and not vote["blockers"] and raw["hologram"]:
            vote["surfaceProposal"] = raw["hologram"]
        history.append(vote)
        return updated if use else spec
    except InvalidCandidate:
        history.append({"changed": False, "passed": False, "remaining": ["材质修订未通过校验"]})
        return spec
