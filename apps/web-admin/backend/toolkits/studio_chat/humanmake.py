"""HumanMake 独立入口。只读随包携带的 CC0 资产，产物为 DSH 标准可重绘场景。"""

from functools import lru_cache
from importlib.resources import files
from io import BytesIO
from math import cos, radians, sin, tan

import numpy as np

from toolkits.studio_chat.candidate import make_scene
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_boots import footwear
from toolkits.studio_chat.humanmake_design import HumanDesign
from toolkits.studio_chat.humanmake_fabric import folds
from toolkits.studio_chat.humanmake_face import refine_face
from toolkits.studio_chat.humanmake_garment import Points, dress, tailor
from toolkits.studio_chat.humanmake_lace import pull_laces
from toolkits.studio_chat.humanmake_portrait import portrait
from toolkits.studio_chat.humanmake_pose import pose_body, pose_frames
from toolkits.studio_chat.workspace import Workspace, sha

_ASSET = "dd8c598bfea00af13754a1fb1f72536d0aec0b806964e2bc84ed01f3f9fe6b93"


@lru_cache(maxsize=1)
def _data() -> Record:
    data = files("toolkits.studio_chat").joinpath("assets", "humanmake.npz").read_bytes()
    if sha(data) != _ASSET:
        raise ValueError("HumanMake 内置资产摘要不一致")
    with np.load(BytesIO(data), allow_pickle=False) as packed:
        arrays = dict(packed)
    for array in arrays.values():
        array.setflags(write=False)
    return arrays


def _emit(spec: Record, name: str, triangles: Points) -> None:
    # 以局部索引分块，不改变共享边位置。每块独立遵守场景的顶点和面数上限。
    vertices, indices = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    if len(vertices) > 2048 or len(triangles) > 4096:
        middle = len(triangles) // 2
        _emit(spec, name, triangles[:middle])
        _emit(spec, name, triangles[middle:])
        return
    prefix = "hm_" + name
    key = prefix + "_" + str(len(spec["objects"]))
    spec["meshes"].append(
        dict(
            id=key,
            type="mesh",
            smooth=True,
            vertices=vertices.tolist(),
            faces=indices.reshape(-1, 3).tolist(),
        )
    )
    spec["objects"].append(dict(id=key, mesh=key, material=prefix, position=[0, 0, 0]))


def _check(design: HumanDesign, joints: Record) -> Record:
    wrists = {
        s: round((joints["wrist." + s][1] - joints["shoulder." + s][1]) * 10, 2) for s in ("L", "R")
    }
    stride = round(abs(joints["ankle.L"][2] - joints["ankle.R"][2]) * 10, 2)
    if design.goal == "gesture" and max(wrists.values()) <= 0:
        raise ValueError(
            f"要求举手，但腕部相对肩部的高度 {wrists} 均不为正。请重算抬臂和屈肘朝向。"
        )
    if design.goal == "bend" and design.pose.bend < 25:
        raise ValueError("要求俯身，躯干前倾不足25度")
    if design.goal == "stride" and stride < 10:
        raise ValueError("要求迈步，两个踝关节前后分离不足")
    return dict(wristRise=wrists, ankleStride=stride)


def _settle(
    design: HumanDesign, rest: Points, body: Points, joints: Record, shoes: dict[str, list[Points]]
) -> float:
    """双足站立的小量鞋底误差在下肢内连续分配，步行或有意抬足时保留动作。"""
    if design.goal not in ("stand", "gesture"):
        return 0.0
    heights = np.asarray([p[:, :, 1].min() for p in shoes["sole"]])
    gap = float(np.ptp(heights))
    if not 0 < gap <= 0.12:
        return 0.0
    idx = int(np.argmax(heights))
    side = ".L" if idx == 0 else ".R"
    # 对髋至踝的静止参数用平滑阶跃，膝关节按相同函数取样。
    t = np.where(rest[:, 0] * (1 if idx == 0 else -1) > 0, np.clip(-rest[:, 1] / 6.2, 0, 1), 0)
    body[:, 1] -= gap * t * t * (3 - 2 * t)
    for batch in shoes.values():
        batch[idx][:, :, 1] -= gap
    for name, point in zip(_data()["names"], _data()["bone_heads"], strict=True):
        if name.endswith(side) and point[1] < 0:
            weight = min(1.0, -float(point[1]) / 6.2)
            joints[name][1] -= gap * weight**2 * (3 - 2 * weight)
    joints["ankle" + side] = joints["foot" + side].copy()
    joints["knee" + side] = joints["lowerleg01" + side].copy()
    return gap


def actor(design: HumanDesign) -> tuple[Record, Record]:
    """按骨骼变换编译完整衣着、头发、眼睛与皮肤。只在最后统一身高和落地点。"""
    rig = _data()
    garment, regions = dress(rig, design)
    body, joints = pose_body(garment, rig, design.pose)
    body = folds(rig, garment, body, design)
    frames = pose_frames(rig, design.pose)
    groups = portrait(design.hair, frames["head"])
    shoes = footwear(frames, design.outfit)
    adjustment = _settle(design, rig["vertices"], body, joints, shoes)
    for name, patches in shoes.items():
        groups.setdefault(name, []).extend(patches)
    pieces = tailor(rig["vertices"].astype(float), body, regions["surface"], design)
    for name, patch in refine_face(pieces, frames["head"]).items():
        groups.setdefault(name, []).append(patch)
    # 用静止身高这一固定尺度，弯腰不能被重新放大回整个人的高度。
    scale = design.stature / float(np.ptp(rig["vertices"][:, 1])) / 10
    sizes = scale * np.array([design.build, 1, design.build])
    laces, grip_check = pull_laces(design.grip_map(), frames, joints, sizes)
    if laces:
        groups.setdefault("edge", []).extend(laces)
    origin = np.array([0, min(p[:, :, 1].min() for p in groups["sole"]), 0])
    joints = {k: ((np.asarray(v) - origin) * sizes).round(5).tolist() for k, v in joints.items()}
    evidence = _check(design, joints)
    if grip_check:
        evidence["grips"] = grip_check
    evidence["groundAdjustmentCm"] = round(adjustment * scale * 10, 3)
    evidence["strideCm"] = round((joints["ankle.L"][2] - joints["ankle.R"][2]) * 10, 2)
    evidence["armSwingCm"] = round((joints["hand.L"][2] - joints["hand.R"][2]) * 10, 2)
    evidence["headYawDeg"] = round(
        float(np.degrees(np.arctan2(frames["head"][0, 2], frames["head"][2, 2]))), 2
    )
    evidence["soleGapCm"] = {
        side: round(float((p[:, :, 1].min() - origin[1]) * scale * 10), 2)
        for side, p in zip(("L", "R"), groups["sole"], strict=True)
    }
    colors = design.palette()
    spec: Record = dict(meshes=[], materials=[], objects=[])
    bounds = []
    for name, patches in groups.items():
        spec["materials"].append(
            dict(
                id="hm_" + name,
                color=colors[name],
                roughness=0.34 if name in ("eyes", "iris") else 0.73,
            )
        )
        tri = ((np.concatenate(patches) - origin) * sizes).round(3)
        # 裁片经过原顶点时会留下零面积的边，量化后剔除它们，不改变其余面的绕序。
        cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        tri = tri[np.linalg.norm(cross, axis=1) > 1e-8]
        bounds.append([tri.min(axis=(0, 1)), tri.max(axis=(0, 1))])
        _emit(spec, name, tri)
    low, high = np.min(bounds, axis=0)[0], np.max(bounds, axis=0)[1]
    faces_count = sum(len(m["faces"]) for m in spec["meshes"])
    if faces_count > 18500 or len(spec["meshes"]) > 48:
        raise ValueError("HumanMake 主体超过三角面或实例预算")
    evidence.update(
        asset=_ASSET, faces=faces_count, joints=joints, bounds=[low.tolist(), high.tolist()]
    )
    return spec, evidence


def camera(bounds: list[list[float]], view: str, width: int, height: int) -> Record:
    """依照实际姿态的包围盒和成图宽高比，为独立预览选取完整全身机位。"""
    low, high = np.asarray(bounds)
    center = (low + high) / 2
    a = radians({"front": 0, "side": 90, "back": 180, "threeQuarter": 25}[view])
    direction = np.array([sin(a), 0, cos(a)])
    dx, dy, dz = high - low
    span = max(dy, (abs(cos(a)) * dx + abs(sin(a)) * dz) * height / width)
    distance = span * 0.535 / tan(radians(15)) + (abs(sin(a)) * dx + abs(cos(a)) * dz) / 2
    return dict(
        eye=(center + direction * distance + [0, 0.04 * dy, 0]).tolist(),
        target=center.tolist(),
        fov=30,
    )


def studio(design: HumanDesign, width: int, height: int) -> tuple[Record, Record]:
    """生成独立人物工作稿，保留角色可供后续机位编辑和复核。"""
    spec, audit = actor(design)
    spec.update(
        camera=camera(audit["bounds"], design.view, width, height),
        width=width,
        height=height,
        samples=4 if width * height <= 1048576 else 1,
        background=design.background,
        horizon=design.background,
        ambient=0.55,
        light=dict(direction=[-0.48, 0.7, 0.86], intensity=1.16, color="#fff4e7", shadows=True),
    )
    return spec, audit


def make_human(space: Workspace, args: Record) -> Record:
    """仅接收当前工作稿与结构化设计，沿用普通三维候选的预览、锁定与交付检查。"""
    if set(args) - {"draftRef", "design"}:
        raise ValueError("HumanMake 仅接收工作稿和人物设计")
    ref = str(args["draftRef"])
    draft = space.get(ref, "draft")
    design = HumanDesign.model_validate(args["design"])
    if design.grips:
        from toolkits.studio_chat.humanmake_lace import lace_targets
        from toolkits.studio_chat.humanmake_reach import solve_contacts

        design.pose, solved = solve_contacts(
            _data(),
            design.pose,
            design.grip_map(),
            grips=lace_targets(design.grip_map()),
        )
        if not solved["adopted"]:
            raise ValueError("未找到符合支撑与指腹间距的抓握姿态")
    spec, audit = studio(design, int(str(draft["width"])), int(str(draft["height"])))
    if any(not g["contact"] for g in audit.get("grips", {}).values()):
        raise ValueError("鞋带无法接触双指，请重新设计接触姿态")
    result = make_scene(space, dict(action="build", draftRef=ref, spec=spec))
    return {**result, "humanmake": {k: v for k, v in audit.items() if k != "joints"}}
