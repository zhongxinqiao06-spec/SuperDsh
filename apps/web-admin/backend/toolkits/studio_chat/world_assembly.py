"""将有版本的原型放入同一世界。模型不直接写公共列表、重复实例或他组轨道。"""

from dataclasses import dataclass
from math import radians, tan
from random import Random

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import validate_scene
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_plan import Slot, WorldPlan


@dataclass(frozen=True)
class Prototype:
    """分支结果必须来自当前布局下这个槽位的确切委托。"""

    revision: str
    slot: str
    source: str
    fragment: Record


def revision(plan: WorldPlan) -> str:
    return sha(encode(plan.model_dump()))


def assignments(plan: WorldPlan) -> dict[str, Record]:
    """先扣除未精修的分布组，再按装配次数反推可分配的单体上限。"""
    detail = [s for s in plan.slots if s.detail]
    rest = [s for s in plan.slots if not s.detail]
    flat_cost = sum(
        s.count * {"sphere": 80, "cone": 32, "cylinder": 64, "box": 12}[s.shape] for s in rest
    )
    copies = sum(s.count for s in rest)
    if flat_cost > 24500:
        raise ValueError("远景面数占用过高，请减少原型副本")
    # 每组先保证基础外形，余量按显著性和重复次数分配。
    weights = [(5.0 if i == 0 else s.count**0.45) for i, s in enumerate(detail)]
    extra = 40000 - flat_cost - 32 * sum(s.count for s in detail)
    result = {}
    for i, s in enumerate(detail):
        share = weights[i] / sum(weights)
        result[s.id] = dict(
            prefix=s.id,
            size=s.size,
            origin=[0.0, 0.0, 0.0],
            triangles=32 + int(extra * share / s.count),
            objects=min(
                80, 1 + int((512 - copies - sum(x.count for x in detail)) * share / s.count)
            ),
            meshes=16 if i == 0 else (48 - 4 - 16) // max(len(detail) - 1, 1),
            materials=14 if i == 0 else (64 - len(rest) - 14) // max(len(detail) - 1, 1),
        )
    return result


def _base(slot: Slot) -> Record:
    mat: Record = dict(id=slot.id + ".paint", color=slot.color, emission=slot.emission)
    if slot.surface:
        mat["surface"] = slot.surface.model_dump(exclude_none=True)
    mesh: Record = {"type": slot.shape, "id": "block." + slot.shape}
    if slot.shape != "box":
        mesh["segments"] = 10 if slot.shape == "sphere" else 16
    return dict(
        materials=[mat],
        meshes=[mesh],
        objects=[
            dict(
                id=slot.id + ".proxy",
                mesh=mesh["id"],
                material=mat["id"],
                scale=slot.size,
                position=[0.0, 0.0, 0.0],
            )
        ],
    )


def _instances(
    item: Slot, prototype: Record, seed: int, supports: dict[str, list[tuple[np.ndarray, float]]]
) -> list[Record]:
    rng = Random(f"{seed}/{item.id}")
    targets = []
    result = []
    for i in range(item.count):
        scale = 1 + rng.uniform(-item.variation, item.variation) if item.count > 1 else 1.0
        offset = (
            np.array([rng.uniform(-a, a) for a in item.jitter]) if item.count > 1 else np.zeros(3)
        )
        base = np.asarray(item.base) + np.asarray(item.step) * i + offset
        if item.on:
            anchors = supports[item.on]
            delta, y = anchors[i % len(anchors)]
            # 成对阵列沿用支撑组的水平扰动，不能让屋顶和底座分别抽样。
            if len(anchors) > 1:
                base += delta - offset
                offset = delta
            base[1] = y
        targets.append((offset, float(base[1] + item.size[1] * scale)))
        center = base + np.array([0.0, item.size[1] * scale / 2, 0.0])
        for obj in prototype["objects"]:
            key = obj["id"] if item.count == 1 else f"{obj['id']}.{i}"
            pos = center + np.asarray(obj["position"]) * scale
            dims = np.asarray(obj.get("scale", [1.0, 1.0, 1.0])) * scale
            result.append({**obj, "id": key, "position": pos.tolist(), "scale": dims.tolist()})
    supports[item.id] = targets
    return result


def assemble(plan: WorldPlan, parts: list[Prototype]) -> tuple[Record, list[str]]:
    """按冻结布局的顺序装配；迟到、越权、串用资源以及重复结果一律拒绝。"""
    stamp = revision(plan)
    by_id = {p.slot: p for p in parts}
    if len(by_id) != len(parts) or not by_id.keys() <= assignments(plan).keys():
        raise ValueError("未知或重复分支")
    spec = plan.model_dump(
        include={"background", "horizon", "ambient", "light", "effects"}, exclude_none=True
    )
    spec.update(
        width=576, height=336, camera=plan.cameras[0].model_dump(), objects=[], materials=[]
    )
    # 粒子半径是世界单位。用相机角直径和总发光覆盖量限制密集粒子场，
    # 避免尺度变换后尘埃覆盖整个前景。原始设计仍完整保存在 plan。
    for cloud in spec["effects"]["particles"]:
        distance = np.linalg.norm(np.subtract(cloud["center"], plan.cameras[0].eye))
        height = 2 * distance * tan(radians(plan.cameras[0].fov / 2))
        cap = min(0.0025, 0.025 / max(1.0, cloud["count"] * cloud["intensity"]) ** 0.5)
        cloud["radius"] = max(0.001, min(cloud["radius"], float(height * cap)))
    meshes: dict[str, Record] = {}
    supports: dict[str, list[tuple[np.ndarray, float]]] = {}
    focus = []
    for index, s in enumerate(plan.slots):
        part = by_id.get(s.id)
        if part:
            if part.revision != stamp or part.source != sha(encode(part.fragment)):
                raise ValueError("过期或已变更的资产分支")
            frag = part.fragment
            if set(frag) != {"objects", "materials", "meshes"} or not all(frag.values()):
                raise ValueError("资产必须是非空的独立装配组")
            for group in frag.values():
                if any(not obj["id"].startswith(s.id + ".") for obj in group):
                    raise ValueError("分支越权写入")
            if any(
                not o[key].startswith(s.id + ".")
                for o in frag["objects"]
                for key in ("mesh", "material")
            ):
                raise ValueError("分支引用其他组资源")
        else:
            frag = _base(s)
        for mesh in frag["meshes"]:
            if mesh["id"] in meshes and (part or meshes[mesh["id"]] != mesh):
                raise ValueError("装配网格身份冲突")
            meshes[mesh["id"]] = mesh
        spec["materials"].extend(frag["materials"])
        if s.hologram:
            spec["effects"]["hologram"].extend(m["id"] for m in frag["materials"])
        group = _instances(s, frag, plan.seed, supports)
        if index == 0:
            focus = [o["id"] for o in group]
        spec["objects"].extend(group)
    # 先核对各分支自己的命名空间，再跨组共用相同模板。身份始终在实例上。
    unique: dict[bytes, Record] = {}
    aliases = {}
    for name, mesh in meshes.items():
        key = encode({k: v for k, v in mesh.items() if k != "id"})
        aliases[name] = unique.setdefault(key, mesh)["id"]
    for instance in spec["objects"]:
        if instance["mesh"] not in aliases:
            raise ValueError("局部实例引用不存在的网格")
        instance["mesh"] = aliases[instance["mesh"]]
    spec["meshes"] = list(unique.values())
    return validate_scene(spec), focus
