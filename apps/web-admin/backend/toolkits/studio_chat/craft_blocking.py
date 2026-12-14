"""场地接触和布景遮挡检查。保留主体相对几何，发生冲突时回退候选。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_occlusion import occlusion_report


def plant(task: CreativeSession, lens: Lens, hero: Record) -> Record:
    """修复应当落地的实体。等量移动主体和相机，保持构图与相对装配关系。"""
    if (
        task.reference
        or lens.ground != "solid"
        or hero.get("motions")
        or task.budget - task.calls < 12
    ):
        return hero
    scene, mesh = prepare_rest(hero)
    yy = mesh.triangles[:, :, 1]
    base = float(yy.min())
    height = float(np.ptp(yy))
    if height < 1e-6 or abs(base) < 0.003 * height or abs(base) > height * 0.5:
        return hero
    evidence: Record = {"base": base, "height": height, "changed": False}
    if float(scene.camera.eye[1]) - base <= 0.02:
        task.save("ground-check", {**evidence, "reason": "校正后相机低于地平面"})
        return hero
    try:
        data = task.ask(
            "ground-intent",
            "核对主体是否应该直接落在场地上。返回{contact:true或false,reason:简短依据}。只有承重底座、支架、建筑等实际站立于地面的主体填true，悬挂、飞行、展柜内部或应有离地间距时保留false。",
            {"镜头": lens.concept, "相对地面的坐标": evidence},
            lambda _: None,
            attempts=1,
        )
    except InvalidCandidate:
        task.save("ground-check", {**evidence, "reason": "未确认支撑关系"})
        return hero
    if data.get("contact") is not True:
        task.save("ground-check", evidence)
        return hero
    moved = deepcopy(hero)
    for item in [*moved["objects"], *moved.get("arrays", [])]:
        item["position"][1] -= base
    for key in ("eye", "target"):
        moved["camera"][key][1] -= base
    try:
        updated = prepare_rest(moved)[1]
    except ValueError:
        task.save("ground-check", {**evidence, "reason": "超出几何边界"})
        return hero
    if abs(float(updated.triangles[:, :, 1].min())) > max(1e-5, height * 1e-5):
        task.save("ground-check", {**evidence, "reason": "支撑面复验偏差过大"})
        return hero
    task.save(
        "ground-check",
        {**evidence, "changed": True, "after": float(updated.triangles[:, :, 1].min())},
    )
    return moved


def exposure(spec: Record, ids: set[str]) -> Record:
    """区分布景、主体自遮挡与水面，排除过小像素样本。"""
    rows = [r for r in occlusion_report(spec, ids)["objects"] if r["projected"] >= 5]
    total = sum(r["projected"] for r in rows)
    external: dict[str, int] = {}
    hidden = []
    for row in rows:
        if row["transmission"] < 0.1:
            hidden.append(row["id"])
        for b in row["blockers"]:
            if b["id"] not in ids and b["id"] != "@water":
                external[b["id"]] = external.get(b["id"], 0) + int(b["pixels"] * b["opacity"])
    return {
        "pixels": total,
        "hidden": hidden,
        "transmission": round(
            sum(r["projected"] * r["transmission"] for r in rows) / max(1, total), 5
        ),
        "outside": round(sum(external.values()) / max(1, total), 5),
        "blockers": sorted(external, key=lambda k: -external[k])[:6],
    }


def visibility_guard(old: Record, new: Record) -> list[str]:
    """布景修订不得用新增遮挡或大面积丢失主体换取投票。"""
    reasons = []
    if old["pixels"] and new["pixels"] < 0.78 * old["pixels"]:
        reasons.append("布景返修丢失过多主体投影")
    if new["transmission"] < old["transmission"] - 0.045:
        reasons.append("主体透过率明显下降")
    if new["outside"] > old["outside"] + 0.025 or (
        new["outside"] > old["outside"] + 0.005 and set(new["hidden"]) - set(old["hidden"])
    ):
        reasons.append("环境构件新增遮挡")
    return reasons
