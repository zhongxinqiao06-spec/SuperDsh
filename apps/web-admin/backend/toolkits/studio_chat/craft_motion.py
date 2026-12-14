"""模型编舞，按实际装配边界换算为世界空间骨架，定机位复核全体部件的运动。"""

from copy import deepcopy
from typing import Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import motion_report, prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry


class Gesture(Contract):
    """幅度按装配体最大边长的百分数表达，保证单位变化时动画尺度不变。"""

    spine: Literal["+x", "-x", "+y", "-y", "+z", "-z"]
    direction: list[float] = Field(min_length=3, max_length=3)
    angle: float = Field(ge=0, le=48)
    cycles: float = Field(ge=0, le=3)
    ramp: float = Field(ge=0, le=4)
    period: float = Field(ge=0.5, le=15)
    phase: float = Field(ge=-360, le=360)
    travel: list[float] = Field(min_length=3, max_length=3)
    sway: list[float] = Field(min_length=3, max_length=3)


_MOVE = """
你是三维动作指导。根据真实造型和分镜设计一段3秒动作。只给 JSON {spine,direction,angle,period,cycles,ramp,phase,travel,sway}。
spine取+x/-x/+y/-y/+z/-z表示沿哪一方向从稳定端向末端传递摆动，正X向右，正Y向上，正Z朝向观众。根据实际朝向选择！
motion=wave时 direction=[x,y,z]单位向量为受力弯曲方向，须与spine垂直，angle为最大摆动角1~48度，cycles为全长上的波数0~3，ramp为随长度增强的指数0~4。要让摆动可见、避免抖头与僵硬。
motion=rigid时 direction是整体摆动转轴，angle最大摇摆角0~48度，cycles和ramp填0。稳定结构不应失重翻滚。
period为每次往复秒数0.5~15，phase为初相位-360~360度，travel为整个3秒沿XYZ直线移动的百分数三元组，sway为周期往复平移幅度百分数三元组，100表示与主体长度相同的距离。单项绝对值不得超过30。方向要符合题意，保持完整入画。"""


def rig(hero: Record, lens: Lens, gesture: Gesture) -> Record:
    scene, rest = prepare_rest(hero)
    vertices = rest.triangles.reshape(-1, 3)
    lower, upper = vertices.min(axis=0), vertices.max(axis=0)
    center = (lower + upper) * 0.5
    length = float((upper - lower).max())
    if max(abs(c) for c in gesture.travel + gesture.sway) > 30:
        raise ValueError("运动位移超出装配体长度的30%")
    axis = "xyz".index(gesture.spine[-1])
    delta = np.zeros(3)
    delta[axis] = float(upper[axis] - lower[axis]) * (0.5 if gesture.spine[0] == "+" else -0.5)
    spec: Record = {
        "type": lens.motion,
        "objects": [o.id for o in scene.objects],
        "angle": gesture.angle,
        "phase": gesture.phase,
        "period": gesture.period,
        "offset": (np.asarray(gesture.sway) * length / 100).tolist(),
        "travel": (np.asarray(gesture.travel) * length / 300).tolist(),
    }
    if lens.motion == "wave":
        spec.update(
            start=(center - delta).tolist(),
            end=(center + delta).tolist(),
            direction=gesture.direction,
            cycles=gesture.cycles,
            ramp=gesture.ramp,
        )
    else:
        spec.update(pivot=center.tolist(), axis=gesture.direction)
    return {**hero, "motions": [spec]}


_VIEWS = (0.0, 0.75, 1.5, 2.25, 2.95)


def _fit_motion(hero: Record, lens: Lens, gesture: Gesture) -> tuple[Record, Record]:
    """从全段动态顶点求共同视锥约束。固定场地和机位，只移动或等比缩放整组装配。"""
    scene, rest = prepare_rest(rig(hero, lens, gesture))
    plane = Projection(scene.camera)
    points = rest.triangles.reshape(-1, 3)
    pivot = (points.min(axis=0) + points.max(axis=0)) * 0.5
    # 保留原始支撑高度，避免后续地面、倒影和静态布景与主体错位。
    pivot[1] = points[:, 1].min()
    center = (pivot - plane.eye) @ plane.axes
    # 以既有 192×112 审图边界内缩两像素。每帧仅保留四个半空间极值，避免堆叠动画。
    slope = (np.array([600.0, 350.0]) - 2 * 1200 / 192) / plane.focal
    moments = sorted(set(_VIEWS) | {i / 10 for i in range(31)})
    lower, upper = np.full(2, -np.inf), np.full(2, np.inf)
    for time in moments:
        vertices = deform_geometry(scene, rest, time).triangles.reshape(-1, 3)
        xyz = (vertices - plane.eye) @ plane.axes
        if np.min(xyz[:, 2]) <= 0.015:
            raise ValueError("动作越过近裁切面")
        reach = xyz[:, 2:] * slope
        lower = np.maximum(lower, np.max(-reach - xyz[:, :2], axis=0))
        upper = np.minimum(upper, np.min(reach - xyz[:, :2], axis=0))

    # 相似变换后各视锥面约束仍为线性式。优先保留原尺寸，选最小水平位移，
    # 禁止垂直平移。当原尺寸不可行时才围绕支撑中心缩小。
    for scale in np.linspace(1.0, 0.7, 61):
        lo = scale * lower + (1 - scale) * (-center[2] * slope - center[:2])
        hi = scale * upper + (1 - scale) * (center[2] * slope - center[:2])
        if lo[0] > hi[0] or not lo[1] <= 0 <= hi[1]:
            continue
        delta = plane.axes[:, 0].astype(float) * np.clip(0.0, lo[0], hi[0])
        if np.linalg.norm(delta) > center[2] * slope[0] * 0.4:
            continue
        corrected = deepcopy(hero)
        for obj in [*corrected.get("objects", []), *corrected.get("arrays", [])]:
            obj["position"] = (
                pivot + (np.asarray(obj["position"]) - pivot) * scale + delta
            ).tolist()
            for field in ("scale", "step", "rowStep"):
                if field == "scale" or field in obj:
                    obj[field] = (np.asarray(obj.get(field, [1, 1, 1])) * scale).tolist()
        return rig(corrected, lens, gesture), {
            "cameraBefore": hero["camera"],
            "cameraAfter": corrected["camera"],
            "pivot": pivot.tolist(),
            "scale": float(scale),
            "translation": delta.tolist(),
            "samples": moments,
            "gesture": gesture.model_dump(),
        }
    raise ValueError("保持支撑与机位无法安全收纳整个运动范围")


def choreograph(task: CreativeSession, lens: Lens, hero: Record) -> Record:
    """保留原动作提案与检查流程，仅在多次出框且所有提案耗尽后复核整体构图。"""
    clipped: list[Gesture] = []

    def verify(moving: Record, proposal: Gesture | None = None) -> None:
        report = motion_report(moving, [i / 10 for i in range(31)])
        digests = report["geometrySha256"]
        if not report["passed"] or not isinstance(digests, list) or len(set(digests)) < 6:
            raise ValueError("主体的实际几何变化不足")
        for seconds in _VIEWS:
            observed = scene_report({**moving, "width": 192, "height": 112, "time": seconds})
            items = observed["objects"]
            assert isinstance(items, list)
            if any(item["touchesFrame"] for item in items) or not observed["visibleObjects"]:
                if proposal is not None:
                    clipped.append(proposal)
                raise ValueError(f"{seconds}秒时主体超出画框，减少位移或摆角")

    def check(data: Record) -> None:
        gesture = Gesture.model_validate(data)
        verify(rig(hero, lens, gesture), gesture)

    try:
        data = task.ask(
            "gesture",
            _MOVE,
            {"运动类型": lens.motion, "主角": lens.silhouette, "概念": lens.concept},
            check,
            (("刚完成的主角", render_scene(hero)),),
        )
    except InvalidCandidate:
        if len(clipped) < 2:
            raise
        rejected = []
        for gesture in reversed(clipped):
            try:
                result, log = _fit_motion(hero, lens, gesture)
                verify(result)
            except ValueError as exc:
                rejected.append(str(exc)[:160])
                continue
            task.save("gesture-recovery", {**log, "outOfFrame": len(clipped), "rejected": rejected})
            break
        else:
            task.save("gesture-recovery", {"outOfFrame": len(clipped), "rejected": rejected})
            raise
    else:
        result = rig(hero, lens, Gesture.model_validate(data))
    task.save("deformation", motion_report(result, [i / 20 for i in range(0, 60, 2)] + [2.95]))
    return result
