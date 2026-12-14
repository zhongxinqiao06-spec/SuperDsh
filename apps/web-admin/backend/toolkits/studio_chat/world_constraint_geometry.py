"""通过最终实例的三角面测量局部约束，将世界位移反解回原始参数。"""

from dataclasses import dataclass

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _bound, _closest, _distance_vector, _Shell, _shell
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.world_asset import compile_asset
from toolkits.studio_chat.world_asset_geometry import _instances, _probe
from toolkits.studio_chat.world_asset_shapes import Asset, Part, face_count


@dataclass
class _Copy:
    part: Part
    position: np.ndarray
    sign: np.ndarray
    shell: _Shell


def _scale(parts: list[Part], scene: Record, faces: list[np.ndarray]) -> np.ndarray:
    # 反向还原世界轴缩放。未烘焙网格的局部矩阵满足 Dlocal = Rᵀ Dworld R。
    _, raw, _ = _instances(parts, "probe", 1.0)
    library = {m["id"]: m for m in scene["meshes"]}
    for item, base in zip(scene["objects"], raw, strict=True):
        if library[item["mesh"]]["type"] != "mesh":
            rot = _rotation(base["rotation"]).astype(float)
            return ((rot * (np.asarray(item["scale"]) / base["scale"])) @ rot.T).diagonal()
    # 全部为旋转后烘焙的网格时，优先取中心点对应关系；共轴时用单构件实测外形。
    old = np.array([o["position"] for o in raw])
    new = np.array([o["position"] for o in scene["objects"]])
    hi = old.argmax(axis=0)
    lo = old.argmin(axis=0)
    axis = np.arange(3)
    width = old[hi, axis] - old[lo, axis]
    delta = new[hi, axis] - new[lo, axis]
    scale = np.divide(delta, width, out=np.zeros(3), where=width > 1e-9)
    if np.any(scale <= 0):
        # 编译预算可能降低细分。按单件三角数反查采样密度，避免用满细分的边界猜缩放。
        source = parts[0].model_copy(update={"mirror": None, "count": 1})
        lib, objs, _ = _instances([source], "probe", 1.0)
        lower, upper = 0.0, 1.0
        for _ in range(20):
            if face_count(lib[0]) == len(faces[0]):
                break
            mid = (lower + upper) / 2
            lib, objs, count = _instances([source], "probe", mid)
            if count > len(faces[0]):
                upper = mid
            else:
                lower = mid
        sample = _probe(lib, objs, [])[0]
        span = np.ptp(sample, axis=(0, 1)).astype(float)
        estimate = np.divide(
            np.ptp(faces[0], axis=(0, 1)), span, out=np.zeros(3), where=span > 1e-9
        )
        scale = np.where(scale > 0, scale, estimate)
    if np.any(scale <= 0) or not np.isfinite(scale).all():
        raise ValueError("无法还原整体三轴比例")
    return scale


class Snapshot:
    """同一轮所有关系共用一次完整编译，保留偏心轮廓、旋转、镜像和实际细分。"""

    def __init__(self, data: Record, params: Record):
        scene = compile_asset(data, **params)
        parts = Asset.model_validate(data).parts
        faces = _probe(scene["meshes"], scene["objects"], [])
        self.scale = _scale(parts, scene, faces)
        self.groups: dict[str, list[_Copy]] = {}
        i = 0
        for p in parts:
            copies = []
            for index in range(p.count * (2 if p.mirror else 1)):
                sign = np.ones(3)
                if index >= p.count and p.mirror:
                    sign["xyz".index(p.mirror)] = -1
                copies.append(
                    _Copy(
                        p,
                        np.asarray(scene["objects"][i]["position"]),
                        sign,
                        _shell(faces[i].astype(float)),
                    )
                )
                i += 1
            self.groups[p.id] = copies

    def pairs(self, child: str, parent: str) -> list[tuple[_Copy, _Copy]]:
        a, b = self.groups[child], self.groups[parent]
        if len(b) == 1:
            b = b * len(a)
        if len(a) != len(b):
            raise ValueError(f"{child} 与 {parent} 重复或镜像数量不匹配")
        return list(zip(a, b, strict=True))

    def report(self) -> Record:
        """给出展开件联合的完整尺寸、实际中心和占整体各轴的比例。"""
        groups = list(self.groups.values())
        lo = np.array([np.min([p.shell.low for p in copies], axis=0) for copies in groups])
        hi = np.array([np.max([p.shell.high for p in copies], axis=0) for copies in groups])
        low, high = lo.min(axis=0), hi.max(axis=0)
        size = high - low
        return {
            "size": size.tolist(),
            "center": ((low + high) / 2).tolist(),
            "scale": self.scale.tolist(),
            "parts": {
                key: {
                    "low": a.tolist(),
                    "high": b.tolist(),
                    "size": (b - a).tolist(),
                    "center": ((a + b) / 2).tolist(),
                    "relativeSize": ((b - a) / size).tolist(),
                }
                for key, a, b in zip(self.groups, lo, hi, strict=True)
            },
        }


def _separate(child: _Shell, parent: _Shell, goal: float) -> np.ndarray:
    direction = child.low + child.high - parent.low - parent.high
    if np.linalg.norm(direction) < 1e-9:
        direction = np.eye(3)[int(np.argmin(child.high - child.low + parent.high - parent.low))]
    direction /= np.linalg.norm(direction)
    return direction * ((parent.faces @ direction).max() - (child.faces @ direction).min() + goal)


def measure(
    frame: Snapshot,
    child: str,
    parents: list[str],
    targets: list[np.ndarray],
    kind: str,
    goal: float,
    tolerance: float,
) -> tuple[Record, np.ndarray]:
    """逐实例验证端点或表面距离，按最差副本反向纠偏；下一轮仍须所有副本达标。"""
    steps = []
    gaps = []
    errors = []
    surface_gaps = []
    for index, (parent, target) in enumerate(zip(parents, targets, strict=True)):
        candidates: list[tuple[float, np.ndarray]] = []
        for a, b in frame.pairs(child, parent):
            inherited = a.sign * b.sign * target
            source = a.shell
            if kind == "bridge":
                path = a.part.path if a.part.kind == "tube" else a.part.sections
                assert path is not None
                end = np.asarray(path[0 if index == 0 else -1][:3])
                point = a.position + frame.scale * a.sign * (_rotation(a.part.rotation) @ end)
                source = _shell(np.broadcast_to(point, (1, 3, 3)))
            delta = _closest(source, b.shell, 4096)
            gap = float(np.linalg.norm(delta))
            error = abs(gap - goal) if kind != "follow" else 0.0
            if kind == "bridge":
                # 端轴贴合不保证最终帽面或拓扑融合后的实体也接触。同时验收实际网格。
                surface = float(np.linalg.norm(_closest(a.shell, b.shell, 4096)))
                surface_gaps.append(surface)
                if gap <= tolerance and surface > tolerance:
                    raise ValueError(
                        f"{child} 到 {parent} 的端点已对齐，真实表面仍相距 {surface:.6g}"
                    )
                error = max(error, surface)
            if (
                kind == "follow"
                and candidates
                and np.linalg.norm((candidates[0][1] - inherited) * frame.scale) > tolerance
            ):
                raise ValueError(f"{child} 镜像或重复件无法共同跟随 {parent} 的位移")
            if error <= tolerance:
                shift = np.zeros(3)
            elif gap > 1e-10:
                shift = delta * (1 - goal / gap)
            else:
                shift = _separate(source, b.shell, goal)
            gaps.append(gap)
            errors.append(error)
            candidates.append((error, inherited + a.sign * shift / frame.scale))
        steps.append(max(candidates, key=lambda pair: pair[0])[1])
    row: Record = {
        "kind": kind,
        "child": child,
        "parent": parents[0],
        "target": goal,
        "gap": max(gaps),
        "gaps": gaps,
        "error": max(errors),
        "passed": max(errors) <= tolerance,
    }
    if kind == "bridge":
        row["to"] = parents[1]
        row["surfaceGaps"] = surface_gaps
    return row, np.array(steps) if kind == "bridge" else steps[0]


def verify_gap(frame: Snapshot, child: str, parent: str, goal: float, tolerance: float) -> None:
    """最近候选仅提供距离上界；正间距再扫描所有可能过近的三角对，超限拒收。"""
    limit = max(0.0, goal - tolerance) ** 2
    total = 0
    for first, second in frame.pairs(child, parent):
        a, b = first.shell, second.shell
        i, j = np.nonzero(
            _bound(a.group_low[:, None], a.group_high[:, None], b.group_low, b.group_high) < limit
        )
        for k in range(0, len(i), 64):
            left = a.faces[i[k : k + 64, None] * a.stride + np.arange(a.stride)]
            right = b.faces[j[k : k + 64, None] * b.stride + np.arange(b.stride)]
            coarse = _bound(
                left.min(axis=2)[:, :, None],
                left.max(axis=2)[:, :, None],
                right.min(axis=2)[:, None],
                right.max(axis=2)[:, None],
            )
            pair, u, v = np.nonzero(coarse < limit)
            total += len(pair)
            if total > 120000:
                raise ValueError(f"{child} 与 {parent} 间距候选过多，请简化曲面")
            if (
                len(pair)
                and np.linalg.norm(_distance_vector(left[pair, u], right[pair, v])) ** 2 < limit
            ):
                raise ValueError(f"{child} 与 {parent} 存在局部间距冲突")
