"""局部双端延展、行列方向修正与共轴多支撑重排，所有候选均来自副本。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_bridge import _editable
from toolkits.studio_chat.scene_contacts import _Array, _closest, _shell
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.scene_radial import _euler


def _tips(probe: Probe, key: str, targets: list[tuple[str, str]]) -> dict[str, _Array]:
    result: dict[str, _Array] = {}
    for parent, end in targets:
        vector = probe.vector(key, parent, end)
        gap = float(np.linalg.norm(vector))
        if gap <= 1e-5:
            continue
        if end not in ("start", "end"):
            ends = {name: probe.vector(key, parent, name) for name in ("start", "end")}
            end = min(ends, key=lambda x: float(np.linalg.norm(ends[x])))
            vector = ends[end]
            if np.linalg.norm(vector) > gap + 0.01 * probe.shell(key).size:
                raise ValueError("最近接点位于构件中段")
        if end in result and np.linalg.norm(result[end] - vector) > 0.002 * probe.shell(key).size:
            raise ValueError("同一端面需要相互冲突的位移")
        result[end] = vector
    return result


def fit_ends(spec: Record, key: str, targets: list[tuple[str, str]], note: Record) -> Record:
    """一次求解一根构件的两个端面，保持远端、截面、内部曲率控制点及其他网格引用。"""
    candidate = deepcopy(spec)
    probe = Probe(candidate)
    source = probe.items[key]
    item = next((o for o in candidate["objects"] if o["id"] == key), None)
    if item is None:
        raise ValueError("不能拆分阵列")
    kind = probe.meshes[source.mesh]["type"]
    frame = _rotation(source.rotation).astype(float)
    size = probe.shell(key).size
    totals: dict[str, _Array] = {}
    mesh = _editable(candidate, key, targets[0][0]) if kind in ("tube", "loft") else None
    for _ in range(5):
        vectors = _tips(probe, key, targets)
        if not vectors:
            break
        for end, delta in vectors.items():
            sign = -1 if end == "start" else 1
            totals[end] = totals.get(end, np.zeros(3)) + delta
            if np.linalg.norm(totals[end]) > 0.55 * size:
                raise ValueError("端面累计延展超出构件长度预算")
            # 显式端盖必须落在支撑表面。整体接触可有微小咬合，端盖过冲则会完全没入支撑体内。
            if not any(label == end for _, label in targets):
                delta = delta * 1.002
            if mesh:
                path = mesh["path"] if kind == "tube" else mesh["sections"]
                i, j = (0, 1) if sign < 0 else (-1, -2)
                direction = (np.subtract(path[i][:3], path[j][:3]) * source.scale) @ frame.T
                if delta @ direction <= 0.08 * np.linalg.norm(delta) * np.linalg.norm(direction):
                    raise ValueError("接触目标偏离端部切向，可能导致局部折叠")
                path[i][:3] = (np.asarray(path[i][:3]) + delta @ frame / source.scale).tolist()
            elif kind in ("box", "cylinder"):
                axis = int(np.argmax(source.scale)) if kind == "box" else 1
                forward = sign * frame[:, axis]
                fraction = float(forward @ delta)
                if fraction < 0.75 * np.linalg.norm(delta):
                    raise ValueError("刚性支撑需沿自身长轴延展")
                length = float(delta @ delta) / fraction
                scale = list(item.get("scale", [1, 1, 1]))
                scale[axis] += length
                if scale[axis] > 1.55 * source.scale[axis]:
                    raise ValueError("端面伸长比例过大")
                item.update(
                    scale=scale,
                    position=(np.asarray(item["position"]) + forward * length / 2).tolist(),
                )
            else:
                raise ValueError("未识别的支撑截面")
        probe = Probe(candidate)
    note["displacements"] = {k: v.tolist() for k, v in totals.items()}
    if any(np.linalg.norm(probe.vector(key, p, e)) > 1e-5 for p, e in targets):
        raise ValueError("首尾端面未同时接合")
    return candidate


def incline_row(spec: Record, key: str, parent: str, note: Record) -> Record:
    """由末端离缝估计等距阵列朝向，固定首件与节距，并复验全部而非只验首尾。"""
    candidate = deepcopy(spec)
    array = next(a for a in candidate["arrays"] if a["id"] == key)
    if array.get("rows", 1) != 1 or not 3 <= array["count"] <= 32:
        raise ValueError("要求一维完整阵列")
    probe = Probe(candidate)
    origin = np.asarray(array["step"], float)
    step = origin.copy()
    pitch = float(np.linalg.norm(origin))
    support = probe.shell(parent)
    parts = [probe.shell(f"{key}.0.{i}") for i in range(array["count"])]
    if np.linalg.norm(_closest(parts[0], support, 4096)) > 1e-5:
        raise ValueError("缺少固定首接点")
    for _ in range(6):
        changes = []
        for index, part in enumerate(parts[1:], 1):
            moved = _shell(part.faces + (step - origin) * index)
            delta = _closest(moved, support, 4096)
            if np.linalg.norm(delta) > 1e-5:
                changes.append(delta / index)
        if not changes:
            break
        correction = max(changes, key=lambda x: float(np.linalg.norm(x)))
        step += 1.005 * correction
        if np.linalg.norm(step) < 1e-7:
            raise ValueError("阵列节距退化")
        step *= pitch / np.linalg.norm(step)
        if (
            origin @ step < 0.94 * pitch * pitch
            or np.linalg.norm(step - origin) * (len(parts) - 1) > 0.8 * parts[-1].size
        ):
            raise ValueError("方向或末端位移变化过大")
    array["step"] = step.tolist()
    note.update(oldStep=origin.tolist(), newStep=step.tolist())
    return candidate


def spread_columns(spec: Record, keys: list[str], base: str, top: str, note: Record) -> Record:
    """仅在共轴圆座与上圈之间展开中心完全重合的轴对称支柱，禁止搬动已分布的支架。"""
    result = deepcopy(spec)
    objects = {o["id"]: o for o in result["objects"]}
    meshes = {m["id"]: m for m in result["meshes"]}
    if not {base, top, *keys} <= objects.keys() or len(keys) < 3:
        raise ValueError("缺少独立的双支撑")
    low, high = objects[base], objects[top]
    if meshes[low["mesh"]]["type"] != "cylinder" or meshes[high["mesh"]]["type"] != "torus":
        raise ValueError("双接触支撑需要圆柱基面与完整边圈")
    frame = _rotation(low.get("rotation", [0, 0, 0])).astype(float)
    normal = frame[:, 1]
    bottom = np.asarray(low["position"])
    offset = np.asarray(high["position"]) - bottom
    if normal @ offset < 0:
        normal = -normal
    a, b = np.asarray(low.get("scale", [1] * 3)), np.asarray(high.get("scale", [1] * 3))
    span = float(offset @ normal)
    widths = b[[0, 2]]
    if (
        abs(normal @ _rotation(high.get("rotation", [0, 0, 0]))[:, 1]) < 0.99
        or np.linalg.norm(offset - normal * span) > 0.08 * widths.min()
        or np.ptp(widths) > 0.03 * widths.min()
        or abs(a[0] - a[2]) > 0.03 * a[0]
    ):
        raise ValueError("支撑面非共轴")
    h = span - a[1] / 2
    tube = meshes[high["mesh"]].get("tube", 0.14)
    # 对离散环体优先落在每段弦的中点，避免低边数网格在角点只产生单点相切。
    rim_frame = _rotation(high.get("rotation", [0, 0, 0])).astype(float)
    phase = np.pi / meshes[high["mesh"]].get("segments", 24)
    rods = [objects[k] for k in keys]
    if any(meshes[o["mesh"]]["type"] != "cylinder" for o in rods):
        raise ValueError("只有直柱支持重排")
    # 圆座同样可能是低边数多边形。将上下接触带各扩大一根柱的半径，再取交集中心。
    foot = min(min(o.get("scale", [1, 1, 1])[::2]) for o in rods) * 0.5
    chord = min(a[0], a[2]) * 0.5 * np.cos(np.pi / meshes[low["mesh"]].get("segments", 24))
    eccentricity = float(np.linalg.norm(offset - normal * span))
    inner = widths.max() * (0.5 - tube) * np.cos(phase) + eccentricity - foot
    outer = min(chord + foot, widths.min() * (0.5 + tube) * np.cos(phase) - eccentricity + foot)
    if outer <= inner:
        raise ValueError("两支撑面没有共同承接区间")
    radius = (inner + outer) * 0.5
    for i, o in enumerate(rods):
        scale = np.asarray(o.get("scale", [1, 1, 1]), float)
        position = np.asarray(o["position"]) - bottom
        if (
            np.linalg.norm(position - normal * (position @ normal)) > 0.08 * radius
            or abs(position @ normal - a[1] / 2 - h / 2) > 0.16 * h
            or abs(h - scale[1]) > 0.17 * scale[1]
            or scale[1] < 3 * max(scale[0], scale[2])
            or scale[0] * len(rods) > 4 * radius
        ):
            raise ValueError("原件跨距或中心不符合重叠支柱条件")
        angle = phase + 2 * np.pi * i / len(rods)
        ray = np.cos(angle) * rim_frame[:, 0] + np.sin(angle) * rim_frame[:, 2]
        ray -= normal * (ray @ normal)
        ray /= np.linalg.norm(ray)
        scale[1] = h
        o.update(
            scale=scale.tolist(),
            position=(bottom + normal * (a[1] + h) / 2 + radius * ray).tolist(),
            rotation=_euler(np.column_stack((ray, normal, np.cross(ray, normal)))),
        )
    note.update(radius=float(radius), height=float(h), upper=top)
    return result
