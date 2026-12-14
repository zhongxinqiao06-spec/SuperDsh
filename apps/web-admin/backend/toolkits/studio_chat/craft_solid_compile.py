"""冻结骨架到单实例实体的编译器，复用原有放样、端环融合和真实网格复验。

参考 three.js TubeGeometry 的轴向与环向采样分工（MIT）和 SciPy PchipInterpolator
的保形约束（BSD-3-Clause）。不引入外部运行时，曲线插值与截面平移由 scene_sweep 实施。
"""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from math import atan2, degrees, hypot, sqrt
from typing import Annotated, Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.art_projection import Piece, Projection
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera

type _Vec = NDArray[np.float64]
type _Triplet = Annotated[list[float], Field(min_length=3, max_length=3)]


class _Guide(Contract):
    center: _Triplet
    start: _Triplet
    end: _Triplet
    radius: list[Annotated[float, Field(gt=0)]] = Field(min_length=2, max_length=2)


class _Surface(Contract):
    material: str = Field(min_length=1, max_length=60, pattern=r"^[\w.-]+$")
    kind: Literal["loft", "sphere", "box", "cylinder"] = "loft"
    bend: _Triplet = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    outline: list[Annotated[list[float], Field(min_length=2, max_length=2)]] | None = Field(
        default=None, min_length=3, max_length=9
    )


@dataclass
class _Solid:
    form: FormTarget
    design: _Surface
    start: _Vec
    end: _Vec
    radii: _Vec
    tips: _Vec
    budget: int
    fused: int = 0
    root: bool = False
    sheet_hub: bool = False
    seam: bool = False
    aperture: float | None = None
    reversed_port: bool = False
    sheet_depth: Literal["constant", "ellipsoid"] | None = None
    depth_samples: list[list[float]] | None = None

    @property
    def axis(self) -> _Vec:
        return self.end - self.start


def _project(point: _Vec, plane: Projection | None) -> tuple[list[float], float]:
    # 传入相机时按反投影的逆变换处理，空间位置及半径随深度同倍率变化。
    if plane is None:
        x, y, z = point
        scale = 1.0
    else:
        x, y, depth = np.linalg.solve(plane.axes.astype(float), point)
        z = -depth
        if plane.focal - z <= 1e-5:
            raise ValueError("实体越过相机，须重新整体缩放骨架")
        scale = float(plane.focal / (plane.focal - z))
    return [float(600 + x * scale), float(350 - y * scale), float(z)], scale


def _ends(form: FormTarget) -> _Vec:
    # 在已知相邻截面之间保持 shape 给定的单调性。不擅自把筒状件改为收尖。
    if all(abs(w * w - 4 * t * (1 - t)) < 1e-8 for t, w in form.sections):
        return np.zeros(2)

    def extrapolate(first: list[float], second: list[float], end: int) -> float:
        a, b = first
        c, d = second
        return min(b, max(0.0, b + (end - a) * (d - b) / (c - a)))

    return np.array(
        [
            extrapolate(form.sections[0], form.sections[1], 0),
            extrapolate(form.sections[-1], form.sections[-2], 1),
        ]
    )


def _solid(member: Record, form: FormTarget, part: Record, design: Record) -> _Solid:
    if form.cavity != "none" or (member.get("count") or 1) != 1:
        raise ValueError(f"{form.id} 必须是单实例实心件，空腔与阵列须使用专用工具")
    if not isinstance(part, dict):
        raise ValueError(f"{form.id} 没有空间锚点")
    guide = _Guide.model_validate({k: part[k] for k in _Guide.model_fields if k in part})
    chosen = _Surface.model_validate(design)
    depth: Literal["constant", "ellipsoid"] | None = None
    samples = None
    if chosen.outline is not None:
        if member.get("profile") != "sheet" or form.kind != "normal" or chosen.kind != "loft":
            raise ValueError(f"{form.id} 只有法向薄片放样可以指定弦向 outline")
        # 编译器的截面站位沿弦向，形态验收仍沿冻结的法向。只在此处构造局部副本。
        if all(w == 1 for _, w in form.sections):
            depth = "constant"
        elif all(abs(w * w - 4 * u * (1 - u)) < 1e-8 for u, w in form.sections):
            depth = "ellipsoid"
        else:
            samples = form.sections
        form = FormTarget.model_validate({**form.model_dump(), "sections": chosen.outline})
    if chosen.kind != "loft" and any(chosen.bend):
        raise ValueError(f"{form.id} 只有放样支持 bend")
    start, end, radii = map(np.asarray, (guide.start, guide.end, guide.radius))
    if np.linalg.norm(end - start) < 1e-5:
        raise ValueError(f"{form.id} 起止锚点重合")
    return _Solid(
        form,
        chosen,
        start,
        end,
        radii,
        _ends(form)[:, None] * radii,
        member.get("faces") or 800,
        sheet_depth=depth,
        depth_samples=samples,
    )


def _ports(refs: list[_Solid], plan: Record) -> None:
    """为宽薄分枝计算互不重叠的近根锥，保持弦向和端点不动。"""
    if not any(row.form.kind == "normal" for row in refs[1:]):
        return
    directions = np.stack(
        [row.axis * (-1 if row.root else 1) / np.linalg.norm(row.axis) for row in refs]
    )
    neighbors = directions @ directions.T - 2 * np.eye(len(refs))
    angles = np.arccos(np.clip(neighbors.max(axis=1), -1, 1))
    if np.min(angles) < 0.15 / 0.43:
        return  # 平行或退化交给真实焊接器报告实测夹角，不制造零宽口。
    for row, angle in zip(refs, angles, strict=True):
        side = int(row.root)
        length = float(np.linalg.norm(row.axis))
        extent = length * abs(side - row.form.sections[-side][0])
        # 相邻口的角平分面界定可用空间。留出插值余量，球图端口在第一个真实截面前退出。
        slope = float(np.tan(angle * 0.5))
        row.aperture = 0.74 * slope * length
        limit = 0.32 * extent * min(1.0, float(np.tan(min(angle * 0.43, 1.0))))
        row.tips[side] *= min(1, limit / max(row.tips[side]))
        if not row.root:
            declared = {
                j.get("end")
                for j in plan.get("joints", [])
                if j.get("child") == row.form.id
                and j.get("parent") == refs[0].form.id
                and not j.get("via")
            }
            row.reversed_port = "end" in declared and "start" not in declared
    tip = refs[0].tips[1]
    tip *= min(1, 1.3 * max(max(r.tips[0]) for r in refs[1:]) / max(tip))


def _join(plan: Record, targets: Structure, solids: dict[str, _Solid]) -> None:
    groups = [c["parts"] for c in plan.get("chains", [])]
    seams = [(m["parent"], m["id"]) for m in plan["members"] if m.get("continuous")]
    hubs = [[b.root, *b.arms] for b in targets.branches if b.fused]
    for keys in [*groups, *hubs, *seams]:
        if set(keys) & solids.keys() and not set(keys) <= solids.keys():
            raise ValueError(
                f"关节链、连续接缝或融合分叉须整组编译，缺少 {sorted(set(keys) - solids.keys())}"
            )
    for keys in hubs:
        if keys[0] not in solids:
            continue
        refs = [solids[key] for key in keys]
        refs[0].sheet_hub = all(x.design.outline for x in refs[1:])
        origin = refs[0].end
        for i, row in enumerate(refs):
            if row.design.kind != "loft":
                raise ValueError(f"{keys[i]} 的共根端必须用 loft")
            if i and np.linalg.norm(row.start - origin) > 1e-6 * min(row.radii):
                raise ValueError(f"{keys[i]} 的近端与 {keys[0]} 远端没有共点")
            row.fused = len(keys)
            row.root = i == 0
            side = int(row.root)
            # 共根端保留模型给出的最靠内一圈，避免零宽端口。最终鞍部由 scene_fork 生成。
            row.tips[side] = row.radii * row.form.sections[-side][1]
        # 粗干与细枝的交汇处容易鼓包。若一口面积超过其余之和，取原截面和等面积
        # 过渡截面的几何中值作为短颈，只在切除的端口中按同比例收束，不改模型采样站。
        areas = [float(np.prod(r.tips[int(r.root)])) for r in refs]
        largest = max(areas)
        others = sum(sorted(areas)[:-1])
        if largest > others:
            for row in refs:
                row.tips[int(row.root)] *= (others / largest) ** 0.25
        _ports(refs, plan)
    for parent, child in seams:
        if parent not in solids:
            continue
        a, b = solids[parent], solids[child]
        if a.fused or b.fused or a.design.kind != "loft" or b.design.kind != "loft":
            raise ValueError("连续接缝需要两个没有重复焊接的独立放样")
        distances = np.linalg.norm(
            np.stack((a.start, a.end))[:, None] - np.stack((b.start, b.end)), axis=-1
        )
        u, v = np.unravel_index(distances.argmin(), (2, 2))
        if distances[u, v] > 0.1 * min(*a.radii, *b.radii):
            raise ValueError(f"{parent}、{child} 的连续接缝未对齐")
        # 等权最小二乘选择两边共用的端环半轴，内部已承诺的截面保持不变。
        a.seam = b.seam = True
        shared = (a.radii * a.form.sections[-u][1] + b.radii * b.form.sections[-v][1]) / 2
        a.tips[u] = shared
        b.tips[v] = shared


def _density(s: _Solid, bands: int, coarse: bool) -> tuple[int, int]:
    # 半径、曲率和端盖都要留采样。共根整体的自交检查上限为 150 万候选对，
    # 以 n(n-1)/2 的保守上界分配，避免只因枝件过密而无法验算。
    cap = min(s.budget, int(sqrt(3_000_000)) // s.fused) if s.fused else s.budget
    if s.sheet_hub and s.root and s.fused and bands >= 8 and not coarse:
        # 主体可沿主轴分离的长环带不会全对相交。细分仅分配到长母件，
        # 下游按排序扫描的真实候选数严格执行检查预算。
        cap = min(s.budget, cap * 3)
    if coarse:
        return 8, 2 if (s.fused or s.seam) and bands < 6 else 1
    steps = max(1, min(6, int(sqrt(cap / (2 * bands * 6)))))
    if s.fused:
        steps = min(steps, max(1, (cap // 32 - 1) // bands))
    if (s.seam or s.fused) and bands < 6:
        steps = max(2, steps)
    segments = max(6, min(48, cap // (2 * (bands * steps + 1))))
    # 对称采样保留两条椭圆半轴的极点。
    return (segments // 4 * 4 if segments >= 8 else 6), steps


def _loft(s: _Solid, plane: Projection | None, coarse: bool) -> Record:
    ratios = np.array(s.form.sections)
    t = np.r_[0.0, ratios[:, 0], 1.0]
    axes = s.start + t[:, None] * s.axis
    bend = np.asarray(s.design.bend)
    if np.any(bend):
        # 中点的横向设计偏移。四次基函数两端值和导数均为零，保留共根展开方向。
        normal = bend - (bend @ s.axis) / (s.axis @ s.axis) * s.axis
        influence = (4 * t * (1 - t)) ** 2
        if s.seam or s.fused:
            influence[1] = influence[-2] = 0
        axes += influence[:, None] * normal
    widths = np.vstack((s.tips[0], ratios[:, 1, None] * s.radii, s.tips[1]))
    if s.depth_samples and not s.fused and np.linalg.norm(s.axis) > 2 * s.radii[0]:
        # 对法向厚度从两面向内实切得到的弦长曲线求逆。仅在截面呈单峰时有唯一厚度，
        # 非对称的正反两面取最小二乘中值，最终仍用原始各站单独验形。
        samples = np.asarray(s.depth_samples)
        peak = int(samples[:, 1].argmax())
        sides = (samples[: peak + 1], samples[peak:][::-1])
        if all(len(side) > 1 and np.all(np.diff(side[:, 1]) > 0) for side in sides):
            axial = abs(2 * t[1:-1] - 1)
            depths = [
                np.interp(axial, np.r_[0, side[:, 1]], np.r_[1, abs(2 * side[:, 0] - 1)])
                for side in sides
            ]
            widths[1:-1, 1] = s.radii[1] * np.mean(depths, axis=0)
    if s.sheet_depth:
        # 弦向轮廓只控制宽轴。法向厚度采用设计声明的解析包络，宽度变窄时才受局部上限裁切。
        depth = np.ones_like(t) if s.sheet_depth == "constant" else 2 * np.sqrt(t * (1 - t))
        selected = slice(0, -1) if s.root else slice(1, None) if s.fused else slice(None)
        widths[selected, 1] = np.minimum(widths[selected, 0], s.radii[1] * depth[selected])
        if s.sheet_depth == "ellipsoid":
            # 宽轴未收尖的外端仍须保留非退化截面；共根端由端口求解独立控制。
            widths[[0, -1]] = s.tips
    if s.fused:
        # 将焊口切除所需的三条独立环带集中在首个真实截面前，粗版也不跨过模型的首个采样站。
        side = -1 if s.root else 1
        path = axes[::side]
        extra = np.linspace(path[0], path[1], 4)[1:3]
        axes = np.vstack((path[0], extra, path[1:]))[::side]
        radii = widths[::side]
        if s.aperture is not None:
            # 只裁掉跨越分离面的部分，远端已能自立的截面不再缩小。插入的两圈组成连续渐变。
            u = abs(t[::side][1:] - int(s.root))
            if s.sheet_depth:
                radii[1:] = np.minimum(radii[1:], u[:, None] * s.aperture)
            else:
                radii[1:] *= np.minimum(1.0, u * s.aperture / radii[1:].max(axis=1).clip(1e-12))[
                    :, None
                ]
            extra = np.linspace(radii[0], radii[1], 4)[1:3]
        else:
            extra = np.repeat(radii[1:2], 2, axis=0)
        widths = np.vstack((radii[0], extra, radii[1:]))[::side]
    points = []
    for center, radius in zip(axes, widths, strict=True):
        board, scale = _project(center, plane)
        points.append([*board, *(radius * scale).tolist()])
    segments, steps = _density(s, len(points) - 1, coarse)
    if s.reversed_port:
        # 世界曲线与弦向轮廓不变，仅调整控制环遍历方向以兑现指定的连接端。
        points.reverse()
    return dict(points=points, segments=segments, steps=steps)


def _primitive(s: _Solid, plane: Projection | None, coarse: bool) -> Record:
    # 旋转顺序与 scene_geometry._rotation 一致，按 X 后 Z 使局部 +Y 精确指向远端。
    x, y, z = s.axis
    rotation = [degrees(atan2(z, hypot(x, y))), 0.0, degrees(atan2(-x, y))]
    size = np.array([2 * s.radii[0], np.linalg.norm(s.axis), 2 * s.radii[1]])
    at, scale = _project((s.start + s.end) / 2, plane)
    fields: Record = dict(at=at, size=(size * scale).tolist(), rotation=rotation)
    if s.design.kind != "box":
        n = sqrt(s.budget) if s.design.kind == "sphere" else s.budget / 4
        fields["segments"] = 8 if coarse else max(8, min(48, int(n) // 4 * 4))
    return fields


def compile_solids(
    plan: Record,
    targets: Structure,
    parts: Record,
    designs: Record,
    *,
    coarse: bool = False,
    lens: Lens | None = None,
) -> list[Record]:
    """将已解的世界锚点和独立的材质、形态选择编译成画板 pieces。只编译 designs 指定的单件。

    传入镜头可抵消落入既有透视画板时的深度缩放。粗版和精版共用位置、端环及控制截面。
    此处仅生成控制数据，不能代替后续拓扑、装配及真实三视图验收。
    """
    targets.bind(plan)
    forms = {f.id: f for f in targets.forms}
    members = {m["id"]: m for m in plan["members"]}
    if designs.keys() - forms.keys() or designs.keys() - parts.keys():
        raise ValueError("实体设计必须引用已解算的核心件 ID")
    solids = {
        k: _solid(members[k], forms[k], parts[k], designs[k]) for k in members if k in designs
    }
    _join(plan, targets, solids)
    plane = Projection(Camera.model_validate(lens.world()["camera"])) if lens else None
    pieces = []
    for key, s in solids.items():
        fields = (
            _loft(s, plane, coarse) if s.design.kind == "loft" else _primitive(s, plane, coarse)
        )
        item = dict(id=key, material=s.design.material, kind=s.design.kind, **fields)
        Piece.model_validate(item)
        if members[key].get("profile") == "sheet" and s.form.kind == "normal":
            if s.design.kind != "loft":
                raise ValueError(f"{key} 定向薄片需要独立 loft")
            normal = np.array(s.form.axis, float)
            normal /= np.linalg.norm(normal)
            direction = s.axis / np.linalg.norm(s.axis)
            if abs(direction @ normal) > 1e-4:
                raise ValueError(f"{key} 薄片弦向没有垂直于法向")
            item["sheetAxis"] = np.cross(normal, direction).tolist()
        pieces.append(item)
    return pieces


def isolate_seams(spec: Record, plan: Record, targets: Structure) -> Record:
    """为明示连续段隔离共享放样模板，保留实例 ID、位置与原采样。无共享时返回原稿。

    使用刚由雕刻器生成、尚未合并的场景。普通重复件与阵列继续共享，不以复制网格代替接缝复验。
    """
    targets.bind(plan)
    joined = {
        name for m in plan["members"] if m.get("continuous") for name in (m["id"], m["parent"])
    }
    if not joined:
        return spec
    templates = {m["id"]: m for m in spec["meshes"]}
    users = Counter(obj["mesh"] for obj in spec["objects"])
    users.update(row["mesh"] for row in spec.get("arrays", []))
    copies: dict[int, Record] = {}
    reserved = set(templates)
    counter = 0
    # 多个待焊实例共用一份网格时，最后一个仍能使用原模板。若还有外部实例，
    # 原模板留给外部实例，每个待焊实例分得自己的副本。
    for i, obj in enumerate(spec["objects"]):
        source = obj["mesh"]
        if obj["id"] not in joined or users[source] < 2:
            continue
        if templates[source]["type"] != "loft":
            raise ValueError(f"{obj['id']} 的连续接缝必须使用放样")
        if len(reserved) >= 48:
            raise ValueError("连续段隔离超出场景的 48 个网格预算")
        while (key := f"rig.seam.{counter}") in reserved:
            counter += 1
        reserved.add(key)
        copies[i] = {**deepcopy(templates[source]), "id": key}
        users[source] -= 1
    if not copies:
        return spec
    result = deepcopy(spec)
    for index, mesh in copies.items():
        result["meshes"].append(mesh)
        result["objects"][index]["mesh"] = mesh["id"]
    return result
