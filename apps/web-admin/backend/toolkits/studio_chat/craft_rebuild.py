"""按实测世界坐标重建少数指定零件。编译器只生成候选，不替代审图和验收。"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_identity import _families
from toolkits.studio_chat.craft_rail import Point, loft_rail
from toolkits.studio_chat.craft_solid import _component, _Solid
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _distance_vector, joint_gaps
from toolkits.studio_chat.scene_geometry import Instance, _rotation, prepare_rest

REBUILD = """
只做一次局部重建。选择 editable 中一个问题件，可同时改动 linked 指定的相邻独立件，最多4件且必须连通。也可单独补建 missing 表中一个缺失件，严格使用设计ID，连接其 parent，继承父件材质。禁止其他新增或改阵列。
严格 JSON，键名必须双引号，结构 {"reason":"可见证据和做法","pieces":[{"id":"允许的ID","kind":"box","at":[0,1,0],"size":[1,1,1]}]}。只输出一次，不复述目录。示例数值不可照抄。
只给重做件，保留其ID和功能，材质自动继承，不写其他字段。世界坐标X右Y上Z向观众，禁用像素坐标。目录center和size为世界包围盒，outline为原控制点抽样，localSize为旋转之前的全尺寸。
以下四种按完整世界点列生成，不写at、rotation。beam 用 points:[起点,终点],width:方梁宽。tube 用 points:[2~12个三元点],radius:半径。
loft 用 points:[2~12个[x,y,z,半径1,半径2]],axis:[截面第一半径的方向]，首尾可用双零收尖，圆钝端可写 roundStart 或 roundEnd 为true。
rail 用 edges:[[左点,右点],...] 给3~4对同向边界控制点，thickness:厚度,camber:拱高。
端点可用表面锚点。tube和beam锚点格式为 {"on":"另一实例ID","near":[0,1,0]}。loft 锚点必须使用 {"on":"另一实例ID","near":[0,1,0],"radii":[0.1,0.1]}。用真实坐标替换示例数值。只在首末点锚定，同批先写基件再写依赖件。
box/sphere/cylinder/cone/torus 用 at:[中心x,y,z],size:[旋转前全宽,全高,全深],rotation:[绕X,Y,Z度数]。圆柱、圆环默认轴为Y，即使绕X转90度，圆柱轴长、圆环管径仍放在size第二位。正对观者用[90,0,0]。
同轴圆环或圆柱可用 coaxial:"圆柱、圆锥、圆环或旋转体ID",offset:沿轴位移 代替at与rotation，仍写size。
lathe 用 at:轴心,rotation:旋转角,profile:[[半径,相对轴心高度],...] 自下至上给出2~12个截面。
"""

type _Array = NDArray[np.float64]
type _Id = Annotated[str, Field(min_length=1, max_length=64)]
_ROTARY = {"torus", "cylinder", "cone", "lathe"}


class _Proposal(Contract):
    reason: str = Field(min_length=1, max_length=950)
    pieces: list[Record] = Field(min_length=1, max_length=6, fail_fast=True)


class _Component(Contract):
    shape: _Solid


class _Anchor(Contract):
    on: _Id
    near: Point
    radii: list[Annotated[float, Field(ge=0, le=1000)]] | None = Field(
        default=None, min_length=2, max_length=2
    )


class _Axis(Contract):
    coaxial: _Id
    offset: float = Field(default=0, ge=-1000, le=1000)


class _PointHints(Contract):
    at: Point = Field(default_factory=lambda: [0.0] * 3)
    rotation: Point = Field(default_factory=lambda: [0.0] * 3)


@dataclass
class _Part:
    item: Instance
    kind: str
    faces: _Array

    def axis(self) -> _Array:
        return _rotation(self.item.rotation)[:, 1].astype(float)

    def describe(self, mesh: Record | None) -> Record:
        low, high = self.faces.min(axis=(0, 1)), self.faces.max(axis=(0, 1))
        row: Record = {
            "id": self.item.id,
            "kind": self.kind,
            "center": ((low + high) / 2).round(5).tolist(),
            "size": (high - low).round(5).tolist(),
        }
        if self.kind in _ROTARY:
            row["axis"] = self.axis().round(5).tolist()
        if mesh is None:
            return row
        scale = np.asarray(self.item.scale)
        turn = _rotation(self.item.rotation)
        # 还原已构图、已旋转和已装配的真实控制点。非等比缩放后截面可能倾斜，避免报告错误半径。
        if self.kind in {"tube", "loft", "patch"}:
            if self.kind == "patch":
                points = np.asarray(mesh["grid"])[:, [0, -1]]
            else:
                points = np.asarray(mesh.get("sections", mesh.get("path")))
                points = points[np.linspace(0, len(points) - 1, min(len(points), 8), dtype=int)]
            world = points[..., :3] * scale @ turn.T + self.item.position
            if self.kind == "loft" and np.allclose(scale, scale[0]):
                world = np.column_stack([world, points[:, 3:] * scale[0]])
                if mesh.get("axis") is not None:
                    row["axis"] = (turn @ mesh["axis"]).round(5).tolist()
            row["outline"] = world.round(5).tolist()
        else:
            if self.kind in {"box", "cylinder", "cone", "sphere", "torus"}:
                if self.kind == "torus":
                    diameter = 2 * mesh.get("tube", 0.14)
                    scale *= [1 + diameter, diameter, 1 + diameter]
                row["localSize"] = scale.round(5).tolist()
            if any(self.item.rotation):
                row["rotation"] = np.round(self.item.rotation, 4).tolist()
        return row

    def nearest(self, near: list[float]) -> list[float]:
        # 将点视为退化三角形。分块精确投影至三角面或边，空心环的包围盒不能当作接点。
        p = np.asarray(near)
        best = np.full(3, np.inf)
        for index in range(0, len(self.faces), 512):
            group = self.faces[index : index + 512]
            delta = _distance_vector(np.broadcast_to(p, group.shape), group)
            if delta @ delta < best @ best:
                best = delta
        return (p + best).tolist()


def _parts(hero: Record) -> dict[str, _Part]:
    scene, geo = prepare_rest(hero)
    kinds = {m.id: m.type for m in scene.meshes}
    return {
        o.id: _Part(o, kinds[o.mesh], geo.triangles[geo.owner == i].astype(float))
        for i, o in enumerate(scene.objects)
    }


def _allowed(hero: Record, editable: set[str]) -> set[str]:
    _, families = _families(hero)
    fixed = {name for group in families.values() for name in group}
    return editable.intersection(o["id"] for o in hero.get("objects", [])) - fixed


def catalogue(hero: Record, editable: set[str]) -> Record:
    """给模型提供装配后所有部件的世界包围盒与可重建名单，阵列只可作为锚点。"""
    allowed = _allowed(hero, editable)
    meshes = {m["id"]: m for m in hero["meshes"]}
    return {
        "editable": sorted(allowed),
        "parts": [
            p.describe(meshes[p.item.mesh] if name in allowed else None)
            for name, p in _parts(hero).items()
        ],
    }


def _resolve(piece: Record, available: dict[str, _Part], pairs: set[tuple[str, str]]) -> Record:
    key = piece["id"]
    kind = piece.get("kind")

    def reference(name: str) -> _Part:
        if name not in available:
            raise ValueError(f"{key} 引用了缺失、自身或尚未重建的锚点 {name}")
        return available[name]

    def point(value: object) -> object:
        if not isinstance(value, dict):
            return value
        anchor = _Anchor.model_validate(value)
        if (kind == "loft") != (anchor.radii is not None):
            raise ValueError("只有 loft 锚点须提供 radii")
        pairs.add((key, anchor.on))
        if len(pairs) > 32:
            raise ValueError("锚点连接最多 32 组")
        return reference(anchor.on).nearest(anchor.near) + (anchor.radii or [])

    row = dict(piece)
    if not isinstance(kind, str) or {"material", "orbit", "caps"} & row.keys():
        raise ValueError("须指定类型，禁止修改材质、端盖或阵列")
    if kind == "lathe" and (
        not isinstance(row.get("profile"), list) or not 2 <= len(row["profile"]) <= 12
    ):
        raise ValueError("旋转体需要 2 至 12 个截面")
    if "coaxial" in row:
        if kind not in {"cylinder", "torus"} or {"at", "rotation"} & row.keys():
            raise ValueError("同轴仅适用于圆柱与圆环，不能另指定位置或旋转")
        request = _Axis(coaxial=row.pop("coaxial"), offset=row.pop("offset", 0))
        base = reference(request.coaxial)
        if base.kind not in _ROTARY:
            raise ValueError("同轴参照须有确定的旋转轴")
        row["at"] = (base.item.position + base.axis() * request.offset).tolist()
        row["rotation"] = list(base.item.rotation)
    if kind in {"beam", "loft", "tube", "rail"}:
        # 点列本身已是世界坐标。允许冗余的中心备注和零旋转，不二次平移或猜测非零旋转枢轴。
        hints = _PointHints.model_validate({k: row.pop(k) for k in ("at", "rotation") if k in row})
        if any(hints.rotation):
            raise ValueError("世界控制点不得另加旋转，请直接给出旋转后的点列")
    if kind in {"beam", "loft", "tube"}:
        points = row.get("points")
        if not isinstance(points, list) or not 2 <= len(points) <= 20:
            raise ValueError("控制点数须在 2 至 20 之间")
        row["points"] = [point(p) for p in points]
    if kind == "rail":
        edges = row.get("edges")
        if (
            not isinstance(edges, list)
            or not 3 <= len(edges) <= 4
            or not all(isinstance(pair, list) and len(pair) == 2 for pair in edges)
        ):
            raise ValueError("薄面须指定 3 至 4 对控制点")
        row["edges"] = [[point(p) for p in pair] for pair in edges]
    return row


def _build(row: Record, material: str) -> tuple[Record, Record]:
    source = {**row, "material": material}
    if source["kind"] == "rail":
        patch = loft_rail(source)
        grid = np.asarray(patch["grid"])
        origin = grid[0, 0]
        return (
            {
                "type": "patch",
                "grid": (grid - origin).tolist(),
                "steps": patch["steps"],
                "thickness": patch["thickness"],
            },
            {"id": row["id"], "position": origin.tolist(), "material": material},
        )
    return _component(_Component.model_validate({"shape": source}).shape)


def rebuild(hero: Record, editable: set[str], data: Record) -> Record:
    """原子编译局部重建提案。拒绝越权、退化、越界及锚点断开，失败时不修改输入。"""
    return _compile(hero, editable, data, {})


def _compile(hero: Record, editable: set[str], data: Record, missing: dict[str, str]) -> Record:
    # 补建权限由上游根据冻结身份和设计关系单独授予，模型载荷不能自报缺件或父件。
    plan = _Proposal.model_validate(data)
    keys = [p.get("id") for p in plan.pieces]
    ids, families = _families(hero)
    if (
        len(missing) > 1
        or (missing.keys() & (ids | families.keys()))
        or not set(missing.values()) <= ids
    ):
        raise ValueError("补建身份冲突或父件不唯一")
    allowed = _allowed(hero, editable) | missing.keys()
    if any(not isinstance(k, str) or k not in allowed for k in keys) or len(set(keys)) != len(keys):
        raise ValueError("只能选 editable 内不重复的原实例 ID")
    original = _parts(hero)
    available = {k: v for k, v in original.items() if k not in keys}
    lower = np.min([p.faces.min(axis=(0, 1)) for p in original.values()], axis=0)
    upper = np.max([p.faces.max(axis=(0, 1)) for p in original.values()], axis=0)
    margin = float(np.linalg.norm(upper - lower)) * 0.25
    result = deepcopy(hero)
    positions = {item["id"]: i for i, item in enumerate(result["objects"])}
    pairs: set[tuple[str, str]] = set()
    # 严格按提交顺序解析依赖。禁止锚到本批即将废弃的旧表面；共享网格只给改件分配副本。
    for piece in plan.pieces:
        key = piece["id"]
        old = original.get(key)
        resolved = _resolve(piece, available, pairs)
        source = old if old else original[missing[key]]
        shape, obj = _build(resolved, source.item.material)
        name = source.item.mesh
        if (
            not old
            or any(o["id"] != key and o["mesh"] == name for o in result["objects"])
            or any(a["mesh"] == name for a in result.get("arrays", []))
        ):
            used = {m["id"] for m in result["meshes"]}
            name = next(f"rebuild.{n}" for n in range(len(used) + 1) if f"rebuild.{n}" not in used)
            result["meshes"].append({"id": name, **shape})
        else:
            index = next(i for i, mesh in enumerate(result["meshes"]) if mesh["id"] == name)
            result["meshes"][index] = {"id": name, **shape}
        obj["mesh"] = name
        if old:
            result["objects"][positions[key]] = obj
        else:
            result["objects"].append(obj)
        fresh = _parts(result)[key]
        if np.any(fresh.faces < lower - margin) or np.any(fresh.faces > upper + margin):
            raise ValueError(f"{key} 超出原主体邻域，检查世界坐标与尺寸")
        if old and np.array_equal(fresh.faces, old.faces):
            raise ValueError(f"{key} 没有几何变化")
        available[key] = fresh
    if sum(len(p.faces) for p in available.values()) > 18500:
        raise ValueError("重建后主体面数超限，请减少控制点或细分")
    # 曲线内部截面与薄面中间控制点未必经过接点，必须复验实际曲面间隙。
    links = sorted(pairs)
    for (child, parent), gap in zip(links, joint_gaps(result, links), strict=True):
        if gap > max(1e-6, margin * 1e-5):
            raise ValueError(f"{child} 与 {parent} 仍有间隙，请用端点或边角作为锚点")
    return result
