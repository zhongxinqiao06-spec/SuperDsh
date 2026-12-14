"""主体实测。仅把身份缺失等可证实的错误列为违规，几何线索交由独立判读。"""

from typing import TYPE_CHECKING

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.world_evidence_geometry import measure_geometry
from toolkits.studio_chat.world_evidence_views import HEIGHT, WIDTH, measure_view, view_delta

if TYPE_CHECKING:
    from toolkits.studio_chat.world_direction import Stage


def _signals(part: Record) -> list[str]:
    views = part["views"]
    front = views[0]
    long, middle, thin = part["spans"]
    flags = []
    if part["lengthShare"] >= 0.09 and middle < 0.16 * long:
        flags.append("细长")
    if part["lengthShare"] >= 0.09 and thin < 0.04 * long:
        flags.append("薄片")
    if max(v["pixels"] for v in views) < 4:
        flags.append("采样不足")
    elif front["pixels"] >= 4 and front["visibility"] is not None and front["visibility"] < 0.18:
        flags.append("主视遮挡")
    if max(v["exclusive"] for v in views) < 3 and max(v["pixels"] for v in views) >= 12:
        flags.append("轮廓内嵌")
    elif (
        front["pixels"] >= 4
        and front["exclusive"] <= 0.05 * front["pixels"]
        and max(v["exclusive"] for v in views[1:]) >= 6
    ):
        flags.append("侧视才突出")
    if 0.001 <= front["share"] <= 0.02 and 0 < front["exclusive"] < 10:
        flags.append("突出部小")
    if part["lengthShare"] >= 0.09 and max(v["effective"] for v in views) < 4:
        flags.append("多视角难辨")
    return flags


def _compact(part: Record) -> list[object]:
    front = part["views"][0]
    long, middle, thin = part["spans"]
    return [
        part["id"],
        round(100 * part["lengthShare"], 1),
        round(100 * middle / max(long, 1e-9), 1),
        round(100 * thin / max(long, 1e-9), 1),
        round(100 * front["share"], 2),
        front["exclusive"],
        round(100 * front["visibility"]) if front["visibility"] is not None else None,
        front["center"],
        front["occludedBy"],
        "/".join(part["signals"]),
    ]


def _summary(parts: list[Record], views: list[Record], components: list[list[str]]) -> Record:
    # 优先展示主体、显著附肢、近距离脱节和多角度遮挡，限制向推理模型转发的数据量。
    ranked = sorted(
        parts,
        key=lambda p: (
            p["areaShare"]
            + p["lengthShare"]
            + max(v["share"] for v in p["views"])
            + min(0.2, 4 * p["gapShare"])
            + 0.12 * bool(p["signals"])
        ),
        reverse=True,
    )
    return {
        "首帧证据": f"采样{WIDTH}×{HEIGHT}，比例用%。投影可能重合，占比不相加。独占是删除此件会消失的主体像素。可见按透射率计，中心相对主体左上[0,0]右下[1,1]。线索并非缺陷判定。",
        "构件数": len(parts),
        "构件列": "id,长/主体对角,宽/长,厚/长,主投影占比,主独占像素,主可见,主中心,前挡件,线索",
        "主要构件": [_compact(p) for p in ranked[:14]],
        "各机位独占较弱或仅侧视突出": [
            [p["id"], [v["exclusive"] for v in p["views"]]]
            for p in ranked
            if {"突出部小", "侧视才突出"} & set(p["signals"])
        ][:8],
        "面簇分离": "同组未证实相接，异组表面可分离，可能有意嵌套或悬浮。各组列前4件和离其余组的最小距离下界/主体对角%。",
        "组数": len(components),
        "分组": [
            [c[:4], round(100 * next(p["gapShare"] for p in parts if p["id"] == c[0]), 3)]
            for c in components[:8]
        ]
        if len(components) > 1
        else [],
        "各机位": [
            {
                "主轴角度": v["axisDeg"],
                "宽长比序列": v["widthProfile"],
                "轮廓像素": v["pixels"],
                "合成有效像素": v["effective"],
            }
            for v in views
        ],
        "方向": "无向主轴，右0上90，近圆不报角度。沿长轴五段宽度除全长，横向从左至右，竖向自下而上，不推断头尾。",
    }


def measure_subject(scene: "Stage") -> Record:
    """同一出场时刻以真实姿态和原定三机位测量，summary 可独立作为模型上下文。"""
    ids = list(scene.ids)
    by_id = {o["id"]: i for i, o in enumerate(scene.spec["objects"])}
    missing = sorted(set(ids) - by_id.keys())
    if not ids or missing or len(set(ids)) != len(ids):
        message = "缺少主演构件 " + ",".join(missing) if missing else "主演身份为空或重复"
        return {
            "violations": [message],
            "risks": [],
            "parts": [],
            "components": [],
            "views": [],
            "summary": {"违规": [message]},
        }
    model, rest = prepare_rest({**scene.spec, "samples": 1, "width": WIDTH, "height": HEIGHT})
    geo = deform_geometry(model, rest, model.time)
    indices = [by_id[k] for k in ids]
    parts: list[Record] = [{"id": k} for k in ids]
    groups = [geo.triangles[geo.owner == i] for i in indices]
    shape, components = measure_geometry(parts, groups)
    views = []
    for camera in scene.cameras():
        shot = model.model_copy(update={"camera": Camera.model_validate(camera)})
        views.append(measure_view(shot, geo, indices, parts))
    risks = []
    if len(components) > 1:
        risks.append(f"存在 {len(components)} 组表面可分离的零件，需核对悬空与嵌套设计")
    if not any(v["effective"] for v in views):
        risks.append("当前分辨率下各机位均未采到可见主体")
    for row in parts:
        row["signals"] = _signals(row)
        if row["signals"]:
            risks.append(f"{row['id']} {'/'.join(row['signals'])}")
    return {
        "time": model.time,
        "shape": shape,
        "parts": parts,
        "views": views,
        "components": components,
        "violations": [],
        "risks": risks,
        "summary": _summary(parts, views, components),
    }


def compare_subject(before: Record, after: Record) -> Record:
    """比较几何和投影，身份仅按确切 ID 继承，改名或拆件仍允许按整体轮廓比对。"""
    old, new = ({p["id"]: p for p in r["parts"]} for r in (before, after))
    added, removed, retained = (
        sorted(new.keys() - old.keys()),
        sorted(old.keys() - new.keys()),
        sorted(old.keys() & new.keys()),
    )
    cameras = [[v["camera"] for v in r["views"]] for r in (before, after)]
    same = bool(cameras[0]) and cameras[0] == cameras[1]
    comparable = same and before["time"] == after["time"]
    views, changes, risks = [], [], []
    if comparable:
        views = [view_delta(a, b) for a, b in zip(before["views"], after["views"], strict=True)]
        for key in retained:
            a, b = old[key]["views"][0], new[key]["views"][0]
            changes.append(
                {
                    "id": key,
                    "effective": [a["effective"], b["effective"]],
                    "exclusive": [a["exclusive"], b["exclusive"]],
                    "center": [a["center"], b["center"]],
                }
            )
            if a["effective"] >= 12 and b["effective"] < 0.25 * a["effective"]:
                risks.append(f"{key} 同名构件主视有效像素降至四分之一以下")
    else:
        risks.append("相机、时刻或输入不一致，跳过逐像素比较")
    counts = [len(r["components"]) for r in (before, after)]
    if counts[1] > counts[0]:
        risks.append("分离组增多，需核对装配意图")
    summary = {
        "同机位同时刻": comparable,
        "分离组数前后": counts,
        "同名数": len(retained),
        "新增或重命名": added[:12],
        "移除或重命名": removed[:12],
        "各机位": views,
        "释义": "iou 是独立主体轮廓交并比，shapeIou 消去画面平移和等比缩放，visibleIou 为实际可见轮廓交并比。越低变化越大，不代表改进。axisChangeDeg 为无向主轴转角。pixels 和 effective 为投影及合成有效像素前后值。改名不代表丢件。",
        "线索": risks[:6],
    }
    return {
        "sameCameras": same,
        "added": added,
        "removed": removed,
        "retained": retained,
        "changes": changes,
        "views": views,
        "violations": list(after["violations"]),
        "risks": risks,
        "summary": summary,
    }
