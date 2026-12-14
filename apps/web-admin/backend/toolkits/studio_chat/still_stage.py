"""只处理静态摆件的几何约束。构件身份、连接关系、注视方向、景别均由创作方案提供。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, _rotation, prepare_rest


def _angles(r: np.ndarray) -> list:
    return np.degrees(
        [
            np.arctan2(r[2, 1], r[2, 2]),
            np.arcsin(np.clip(-r[2, 0], -1, 1)),
            np.arctan2(r[1, 0], r[0, 0]),
        ]
    ).tolist()


def _rod(part: Record, start: np.ndarray, end: np.ndarray) -> None:
    """旋转局部 Y 轴并设定两个锚点间的有效长度，避免单独平移导致另一端脱开。"""
    delta = start - end
    length = float(np.linalg.norm(delta))
    if length < 1e-6:
        raise ValueError("同址关节无法定义杆件")
    x, y, z = delta / length
    part["position"] = ((start + end) / 2).tolist()
    part["rotation"] = np.degrees([np.arcsin(np.clip(z, -1, 1)), 0, -np.arctan2(x, y)]).tolist()
    part["scale"][1] = length


def _tilt(parts: dict, rig: Record) -> None:
    root = np.array(parts[rig["pivot"]]["position"])
    matrix = _rotation(rig["angles"])
    for key in dict.fromkeys(rig["group"]):
        part = parts[key]
        part["position"] = (matrix @ (np.array(part["position"]) - root) + root).tolist()
        part["rotation"] = _angles(matrix @ _rotation(part["rotation"]))


def _bridge(parts: dict, meshes: dict, plan: Record) -> None:
    for key, top, bottom in plan["rods"]:
        part = parts[key]
        if meshes[part["mesh"]]["type"] != "cylinder":
            # 已成型的弯曲放样和曲管不能降级为直杆。
            continue
        a, b = parts[top], parts[bottom]
        start, end = np.array(a["position"]), np.array(b["position"])
        if meshes[a["mesh"]]["type"] == "sphere":
            # 在椭球内保留独立插口，相邻成对支架不会缩并为同一个点。
            radii = np.array(a["scale"]) / 2
            offset = (end - start) / radii
            offset[1] = min(0.0, offset[1])
            start = start + offset / max(np.linalg.norm(offset), 1.0) * radii * 0.66
        _rod(part, start, end)
    for child, parent in plan["attach"]:
        a, b = parts[child], parts[parent]
        if any(meshes[p["mesh"]]["type"] != "sphere" for p in (a, b)):
            continue
        center = np.array(b["position"])
        diff = np.array(a["position"]) - center
        r = _rotation(b["rotation"])
        norm = np.linalg.norm((r.T @ diff) / (np.array(b["scale"]) / 2))
        if norm > 1.0:
            # 沿椭球径向限幅，将漂浮的装饰件根部压入支撑面。
            a["position"] = (center + diff / norm * 0.99).tolist()


def _scatter(parts: dict, meshes: dict, plan: Record) -> None:
    base = parts[plan["surface"]]
    if meshes[base["mesh"]]["type"] != "sphere" or any(base["rotation"]):
        raise ValueError("当前布景需要轴对齐的椭球支撑面")
    origin = np.array(base["position"])
    axes = np.array(base["scale"]) / 2
    rng = np.random.default_rng(0)
    for key, part in parts.items():
        array = key.rsplit(".", 2)[0]
        if array in plan["stars"]:
            part["position"] = (np.array(part["position"]) + rng.normal(0, 0.67, 3)).tolist()
            part["scale"] = (np.array(part["scale"]) * rng.uniform(0.15, 0.77)).tolist()
        if array not in plan["grounded"]:
            continue
        p = np.array(part["position"], dtype=float)
        s = np.array(part["scale"])
        if array in plan["scatter"]:
            s *= rng.uniform(0.63, 1.22)
            p += rng.normal(0, max(s) * 0.32, 3)
            part["rotation"] = rng.uniform([-24, -180, -24], [24, 180, 24]).tolist()
        u, _, v = (p - origin) / axes
        if u * u + v * v >= 1:
            continue
        p[1] = origin[1] + axes[1] * np.sqrt(1 - u * u - v * v) + s[1] * 0.34
        part["position"], part["scale"] = p.tolist(), s.tolist()


def _frame(view: Record, points: dict) -> Record:
    """核验必须入画集合。先在镜头允许范围内转向，再求能完整容纳主体的最小后退距离。"""
    c = Camera.model_validate(view["camera"])
    eye, target = np.array(c.eye), np.array(c.target)
    p = np.concatenate([points[k] for k in view["include"]]) - eye
    f = target - eye
    length = np.linalg.norm(f)
    f /= length
    vf = np.tan(np.radians(c.fov * 0.5)) * 0.91
    for _ in range(5):
        right = np.cross(f, [0, 1, 0])
        right /= max(np.linalg.norm(right), 1e-9)
        up = np.cross(right, f)
        depth = p @ f
        delta = np.zeros(3)
        for axis, span in [(right, vf * 16 / 9), (up, vf)]:
            a = np.arctan2(p @ axis, depth)
            low, high = a.max() - np.arctan(span), a.min() + np.arctan(span)
            turn = (low + high) * 0.5 if low > high else np.clip(0.0, low, high)
            delta += axis * np.tan(np.clip(turn, -0.55, 0.55))
        if np.linalg.norm(delta) < 1e-4:
            break
        f += delta
        f /= np.linalg.norm(f)
    right = np.cross(f, [0, 1, 0])
    right /= max(np.linalg.norm(right), 1e-9)
    rho = np.maximum(abs(p @ right) / (16 / 9), abs(p @ np.cross(right, f)))
    back = max(0.0, float(np.max(rho / vf - p @ f)))
    return {
        "name": view["name"],
        "camera": {
            **c.model_dump(),
            "target": (eye + f * length).tolist(),
            "eye": (eye - f * back).tolist(),
        },
    }


def _seat(result: Record, parts: dict, plan: Record) -> None:
    """根据实际三角面计算高度差。所有随动件做同一次刚性平移。"""
    base = parts[plan["surface"]]
    axes = np.array(base["scale"]) / 2
    scene, g = prepare_rest(result)
    ownership = set()
    for group in plan.get("seats", []):
        members = set(group["members"])
        if members.intersection(plan["tilt"]["group"]):
            members.update(plan["tilt"]["group"])
        # 杆和其端点必须继承同一组位移。
        for stem, head, foot in plan["rods"]:
            if foot in members or head in members:
                members.update((stem, head, foot))
        if ownership & members or not set(group["feet"]) <= members:
            raise ValueError("支撑点的随动组重复或不完整")
        ownership.update(members)
        foot_ids = [i for i, p in enumerate(scene.objects) if p.id in group["feet"]]
        support = g.triangles[
            g.owner == next(i for i, p in enumerate(scene.objects) if p.id == base["id"])
        ].astype(float)
        a, b, c = support.transpose(1, 0, 2)
        e1, e2 = b - a, c - a
        det = e1[:, 0] * e2[:, 2] - e1[:, 2] * e2[:, 0]
        valid = abs(det) > 1e-9
        det[~valid] = 1.0
        offsets = []
        for i in foot_ids:
            samples = np.unique(g.triangles[g.owner == i].reshape(-1, 3), axis=0)
            for point in samples:
                delta = point - a
                u = (delta[:, 0] * e2[:, 2] - delta[:, 2] * e2[:, 0]) / det
                v = (e1[:, 0] * delta[:, 2] - e1[:, 2] * delta[:, 0]) / det
                inside = valid & (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1.000001)
                if inside.any():
                    offsets.append(
                        float((a[:, 1] + e1[:, 1] * u + e2[:, 1] * v)[inside].max() - point[1])
                    )
        if not offsets or abs(max(offsets)) > axes[1]:
            raise ValueError("支撑物与落地点没有可信交集")
        for key in members:
            p = parts[key]
            p["position"] = [p["position"][0], p["position"][1] + max(offsets), p["position"][2]]


def solve_still(spec: Record, plan: Record) -> tuple[Record, list[Record]]:
    """将模型声明编译回原生场景契约。求解后重新生成网格校核，不接受外部脚本。"""
    scene, _ = prepare_rest(spec)
    if scene.motions or scene.forks or scene.seams:
        raise ValueError("只支持无动画的独立组件")
    result = deepcopy(spec)
    result.pop("arrays", None)
    result["objects"] = [p.model_dump() for p in scene.objects]
    parts = {p["id"]: p for p in result["objects"]}
    meshes = {p["id"]: p for p in result["meshes"]}
    _bridge(parts, meshes, plan)
    _tilt(parts, plan["tilt"])
    _scatter(parts, meshes, plan)
    _seat(result, parts, plan)
    orbit = plan["planet"]
    for key in ("body", "annulus"):
        parts[orbit[key]]["position"] = orbit["position"]
    parts[orbit["annulus"]]["rotation"] = orbit["rotation"]
    result.update(background=plan["cosmos"]["zenith"], horizon=plan["cosmos"]["horizon"])
    built, geo = prepare_rest(result)
    spans = np.searchsorted(geo.owner, np.arange(len(built.objects) + 1))
    points = {
        obj.id: geo.triangles[spans[i] : spans[i + 1]].reshape(-1, 3)
        for i, obj in enumerate(built.objects)
    }
    cameras = []
    for view in plan["views"]:
        included = set(view["include"])
        if plan["tilt"]["pivot"] in included:
            included.update(plan["tilt"]["group"])
        if orbit["body"] in included:
            included.add(orbit["annulus"])
        cameras.append(_frame({**view, "include": sorted(included)}, points))
    result["camera"] = cameras[0]["camera"]
    return result, cameras
