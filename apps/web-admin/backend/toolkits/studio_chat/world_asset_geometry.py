"""局部原型装配、真实外包络归一及分叉融合。"""

from collections import defaultdict

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Instance, _rotation, prepare_rest
from toolkits.studio_chat.workspace import encode
from toolkits.studio_chat.world_asset_shapes import Part, face_count, template


def _instances(
    parts: list[Part], prefix: str, quality: float
) -> tuple[list[Record], list[Record], int]:
    templates: dict[bytes, Record] = {}
    instances: list[Record] = []
    total = 0
    for part in parts:
        sign = np.ones(3)
        for flipped in range(2 if part.mirror else 1):
            if flipped and part.mirror:
                sign["xyz".index(part.mirror)] = -1
            decl = template(part, sign, quality)
            total += face_count(decl) * part.count
            shared = templates.setdefault(
                encode(decl), {**decl, "id": f"{prefix}.g{len(templates)}"}
            )
            for i in range(part.count):
                center = (np.asarray(part.center) + i * np.asarray(part.step)) * sign
                scale = np.asarray(part.size or [1.0, 1.0, 1.0])
                if part.kind in {"loft", "tube", "lathe"}:
                    scale = np.ones(3)
                if part.kind == "torus":
                    scale = scale / [1.28, 0.28, 1.28]
                tag = (".mirror" if flipped else "") + (f".{i}" if i else "")
                instances.append(
                    {
                        "id": prefix + "." + part.id + tag,
                        "mesh": shared["id"],
                        "material": prefix + "." + part.mat,
                        "position": center.tolist(),
                        "rotation": (np.asarray(part.rotation) * sign * sign.prod()).tolist(),
                        "scale": scale.tolist(),
                    }
                )
    return list(templates.values()), instances, total


def _probe(meshes: list[Record], instances: list[Record], forks: list[Record]) -> list[np.ndarray]:
    # 只制网测量，采用与正式渲染完全相同的变换与面数校验。
    _, g = prepare_rest(
        {
            "width": 64,
            "height": 64,
            "camera": {"eye": [0, 0, 1], "target": [0, 0, 0]},
            "meshes": meshes,
            "objects": instances,
            "forks": forks,
            "materials": [
                {"id": k, "color": "#ffffff"} for k in sorted({o["material"] for o in instances})
            ],
        }
    )
    offset = np.searchsorted(g.owner, np.arange(len(instances) + 1))
    return [g.triangles[i:j] for i, j in zip(offset[:-1], offset[1:], strict=True)]


def _ports(meshes: list[Record], instances: list[Record]) -> list[Record]:
    # 精确重合的非零放样端环是模型声明的共根点，普通交叠部件不强制融合。
    table = {m["id"]: m for m in meshes}
    groups: dict[tuple[float, ...], list[Record]] = defaultdict(list)
    for o in instances:
        m = table[o["mesh"]]
        if m["type"] != "loft":
            continue
        for i, end in [(0, "start"), (-1, "end")]:
            p = m["sections"][i]
            if min(p[3:]) > 0:
                point = np.asarray(o["position"]) + _rotation(o["rotation"]) @ np.array(p[:3])
                groups[tuple(point.round(7))].append({"id": o["id"], "end": end})
    return [{"ports": v} for v in groups.values() if 3 <= len(v) <= 4]


def _bake(points: np.ndarray, smooth: bool) -> Record:
    verts, idx = np.unique(points.reshape(-1, 3), axis=0, return_inverse=True)
    if len(verts) > 2048 or len(points) > 4096:
        raise ValueError("非均匀缩放的旋转构件或分叉过密，请降低 segments/steps")
    return {
        "type": "mesh",
        "smooth": smooth,
        "vertices": verts.tolist(),
        "faces": idx.reshape(-1, 3).tolist(),
    }


def _fit(
    meshes: list[Record], instances: list[Record], size: np.ndarray, origin: np.ndarray, prefix: str
) -> Record:
    forks = _ports(meshes, instances)
    baked = {p["id"] for fork in forks for p in fork["ports"]}
    surfaces = _probe(meshes, instances, forks)
    lo = np.min([s.min(axis=(0, 1)) for s in surfaces], axis=0)
    hi = np.max([s.max(axis=(0, 1)) for s in surfaces], axis=0)
    if np.min(hi - lo) < 1e-7:
        raise ValueError("资产需要真实三维体积")
    factors = size / (hi - lo)
    center = (lo + hi) * 0.5
    library = {m["id"]: m for m in meshes}
    packed: dict[bytes, Record] = {}
    for o, points in zip(instances, surfaces, strict=True):
        mesh = library[o["mesh"]]
        rotation = _rotation(o["rotation"]).astype(float)
        # 非均匀缩放作用在旋转之后时会产生剪切，不能把世界缩放直接写入局部 scale。
        local = rotation.T @ (factors[:, None] * rotation)
        pos = np.asarray(o["position"])
        if o["id"] in baked or not np.allclose(local, np.diag(local.diagonal()), atol=1e-7):
            hard = mesh["type"] in ("box", "mesh", "cone", "cylinder")
            mesh = _bake((points - pos) * factors, not hard)
            o["scale"] = [1.0, 1.0, 1.0]
            o["rotation"] = [0.0, 0.0, 0.0]
        else:
            o["scale"] = (np.array(o["scale"]) * local.diagonal()).tolist()
        o["position"] = (origin + (pos - center) * factors).tolist()
        decl = {k: v for k, v in mesh.items() if k != "id"}
        shared = packed.setdefault(encode(decl), {**decl, "id": f"{prefix}.g{len(packed)}"})
        o["mesh"] = shared["id"]
        Instance.model_validate(o)
    return {"meshes": list(packed.values()), "objects": instances}


def assemble_asset(
    parts: list[Part],
    prefix: str,
    size: np.ndarray,
    origin: np.ndarray,
    triangles: int,
    meshes: int,
) -> Record:
    """按可用三角预算降低采样密度，保留设计的所有实例和控制截面。"""
    if len({p.id for p in parts}) != len(parts):
        raise ValueError("实例 id 不可重复")
    for q in [
        1.0,
        0.94,
        0.88,
        0.82,
        0.75,
        0.68,
        0.62,
        0.56,
        0.5,
        0.44,
        0.38,
        0.32,
        0.26,
        0.2,
        0.125,
        0.0,
    ]:
        library, instances, count = _instances(parts, prefix, q)
        if count > triangles:
            continue
        if len(library) > meshes and q > 0:
            continue
        try:
            result = _fit(library, instances, size, origin, prefix)
        except ValueError as exc:
            if "过密" not in str(exc) or q == 0:
                raise
            continue
        if len(result["meshes"]) > meshes:
            raise ValueError(
                f"展开后用了 {len(result['meshes'])} 个网格，限 {meshes}。减少曲面种类或旋转"
            )
        return result
    raise ValueError(f"最低细分后仍需 {count} 面，限 {triangles}；减少重复件或截面数")
