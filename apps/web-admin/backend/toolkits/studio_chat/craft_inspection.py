"""识别真实零件间的三维间隙、投影遮挡和参考形态偏差。仅记录有几何依据的关系。"""

from math import cos, radians, sin

import numpy as np

from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_reference import profile
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import contact_report, joint_gaps
from toolkits.studio_chat.scene_geometry import Geometry, Scene, prepare_rest
from toolkits.studio_chat.scene_occlusion import occlusion_report


def side_view(hero: Record) -> Record:
    """相机围绕原目标旋转，在不改变几何的情况下揭示纵深和夹层。"""
    camera = hero["camera"]
    target = np.asarray(camera["target"])
    a = radians(38)
    turn = np.array([[cos(a), 0, sin(a)], [0, 1, 0], [-sin(a), 0, cos(a)]])
    return {
        **hero,
        "width": 480,
        "height": 280,
        "samples": 1,
        "camera": {
            **camera,
            "eye": (target + turn @ (np.asarray(camera["eye"]) - target)).tolist(),
        },
    }


def coincident_pairs(scene: Scene, geometry: Geometry) -> list[list[str]]:
    """设计 ID 尚未对齐也能按世界三角面查找完全重叠的实例及其阵列起点。"""
    occupied: dict[bytes, str] = {}
    coincident = []
    for i, instance in enumerate(scene.objects):
        signature = geometry.triangles[geometry.owner == i].tobytes()
        original = occupied.setdefault(signature, instance.id)
        if original != instance.id:
            coincident.append([original, instance.id])
    return coincident


def inspect_form(hero: Record, plan: Record, reference: bytes | None, rect: list[float]) -> Record:
    """以真实展开实例为依据，非接触式套合件不强制吸附。"""
    scene, geometry = prepare_rest(hero)
    objects = scene.objects
    coincident = coincident_pairs(scene, geometry)
    ids = {o.id for o in objects}
    notes = plan.get("members", [])
    identities = identity_report(plan, hero)
    links = [(child, parent) for child, parent in identities["pairs"]]
    gaps = joint_gaps(hero, links)
    sizes = contact_report(hero, ids)["parts"]
    table = {r["id"]: r for r in sizes}
    joints = []
    for (child, parent), gap in zip(links, gaps, strict=True):
        span = min(table[child]["size"], table[parent]["size"])
        joints.append(
            {
                "child": child,
                "parent": parent,
                "gap": round(gap, 6),
                "relative": round(gap / max(1e-6, span), 5),
            }
        )
    front = occlusion_report(hero, ids)
    side = occlusion_report(side_view(hero), ids)
    critical = {r["id"] for r in notes if r["show"]}
    names = {m["id"]: m["instances"] for m in identities["members"]}
    priority = {key for item in critical for key in names[item]}
    hidden = []
    for a, b in zip(front["objects"], side["objects"], strict=True):
        key = a["id"]
        if key not in priority or max(a["projected"], b["projected"]) < 3:
            continue
        if max(a["transmission"], b["transmission"]) < 0.1:
            hidden.append(key)
    return {
        "front": front,
        "coincident": coincident,
        "side": side,
        "near": sizes,
        "joints": joints,
        "hidden": hidden,
        "absent": sorted(key for key in critical if not names[key]),
        "identity": identities,
        "frozen": "identity" in plan,
        "silhouette": profile(reference, rect, hero),
    }


def brief_evidence(report: Record) -> Record:
    """摘要供模型依据零件标识和量测修改；完整投影表留在私有日志内。"""

    def blockers(row: Record) -> list[str]:
        return [v["id"] for v in row["blockers"][:2]]

    rows = []
    for a, b in zip(report["front"]["objects"], report["side"]["objects"], strict=True):
        if ".radial." in a["id"]:
            continue
        if min(a["transmission"], b["transmission"]) < 0.52:
            rows.append(
                [
                    a["id"],
                    a["projected"],
                    round(a["transmission"], 2),
                    blockers(a),
                    round(b["transmission"], 2),
                    blockers(b),
                ]
            )
    return {
        "遮挡[id,正面投影像素,正面透过率,挡在前面的件,侧面透过率,侧遮挡件]": rows[:32],
        "两面均严重受挡的关键件": report["hidden"],
        "缺失、合并或尚未对应的关键特征": report["absent"],
        "设计到真实零件的对应关系": [
            [item["id"], item["instances"][:12]]
            for item in report["identity"]["members"]
            if item["status"] in {"alias", "split", "array"}
        ],
        "计划硬接触的表面间隙占短件长度比例": [
            [p["child"], p["parent"], p["relative"]]
            for p in report["joints"]
            if p["relative"] > 0.001
        ],
        "离群件和最近邻": [
            [p["id"], p["nearest"]] for p in report["near"] if p["gap"] > 0.05 * p["size"]
        ][:16],
        "主体剪影与参考（error越小越好，areaRatio以1为准）": report["silhouette"],
    }


def guard_form(before: Record, after: Record) -> list[str]:
    """对同名部件验证新缺陷，允许独立重构更换拓扑；判定以实测投影为准。"""
    blocks = []
    if len(after.get("coincident", [])) > len(before.get("coincident", [])):
        blocks.append("重构后新增完全重叠的实体")
    old, new = before["silhouette"], after["silhouette"]
    # 与多端复测、重建和主轴选择共用同一误差边界，避免多轮局部返修累积损失。
    if old and old["confidence"] >= 0.6 and (not new or new["error"] > old["error"] + 0.003):
        blocks.append("可靠参考剪影的交并比下降或证据缺失")
    common = {r["id"] for r in before["front"]["objects"]} & {
        r["id"] for r in after["front"]["objects"]
    }
    if (set(after["hidden"]) - set(before["hidden"])) & common:
        blocks.append("关键零件新增双机位严重遮挡")
    if before.get("frozen"):
        removed = set(after["absent"]) - set(before["absent"])
        lost = {tuple(pair) for pair in before["identity"]["pairs"]} - {
            tuple(pair) for pair in after["identity"]["pairs"]
        }
        if removed or lost:
            blocks.append("已跟踪的关键件或接合关系丢失")
    linked = {(r["child"], r["parent"]) for r in before["joints"] if r["relative"] <= 0.005}
    if any((r["child"], r["parent"]) in linked and r["relative"] > 0.04 for r in after["joints"]):
        blocks.append("已接合的部件新增明显断缝")
    return blocks
