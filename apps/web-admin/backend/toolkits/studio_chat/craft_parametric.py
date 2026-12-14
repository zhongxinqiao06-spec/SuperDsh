"""将冻结的世界尺寸、相对尺寸、定位约束和剖面编译成常规控制点，不消耗模型轮次。"""

from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from toolkits.studio_chat.art_projection import Piece, Projection
from toolkits.studio_chat.craft_anchor_solver import solve_anchors, solve_span
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_expectations import RoleId
from toolkits.studio_chat.craft_mounts import infer_mounts
from toolkits.studio_chat.craft_targets import FormTarget, Structure, seat_depth
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera

type _Vector = Annotated[list[float], Field(min_length=3, max_length=3)]
type _Ratio = Annotated[float, Field(ge=0, le=1)]
type _Table = dict[str, list[float]]


class _Mount(Contract):
    parent: RoleId
    side: Literal["x+", "x-", "y+", "y-", "z+", "z-"]
    offset: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    gap: float = Field(default=0, ge=0, le=10000)
    seat: bool = False


class Parameter(Contract):
    """参数化件与普通手绘件可共存。位置按画板锚定，尺寸和约束统一使用世界轴。"""

    id: RoleId
    kind: Literal["param"]
    material: RoleId
    shape: Literal["box", "sphere", "cylinder", "loft"]
    at: _Vector | None = None
    mount: list[_Mount] = Field(default_factory=list, max_length=8)
    size: _Vector | None = None
    relative: RoleId | None = None
    ratio: _Vector | None = None
    span: bool = False
    tips: list[_Ratio] | None = Field(default=None, min_length=2, max_length=2)
    thickness: list[_Ratio] | None = Field(default=None, min_length=3, max_length=9)
    segments: int | None = Field(default=None, ge=8, le=48)


def _sizes(parts: dict[str, Parameter], forms: dict[str, FormTarget]) -> _Table:
    sizes: _Table = {}
    pending = set()
    for key, p in parts.items():
        if p.shape != "loft" and (p.tips is not None or p.thickness is not None):
            raise ValueError(f"{key} 仅放样可用 tips 或 thickness")
        if p.shape == "box" and p.segments is not None:
            raise ValueError(f"{key} 长方体无 segments")
        if key in forms:
            f = forms[key]
            if f.cavity != "none":
                raise ValueError(f"{key} 空腔件请用带孔或凹腔造型")
            if (p.size is not None and p.size != f.size) or p.relative or p.ratio or p.span:
                raise ValueError(f"{key} 使用冻结尺寸，不能另设尺寸或自动伸缩")
            sizes[key] = f.size.copy()
        elif p.shape == "loft":
            raise ValueError(f"{key} 参数放样须有核心截面，次要件用普通 loft")
        elif p.relative and p.ratio and min(p.ratio) > 0 and p.size is None:
            pending.add(key)
        elif p.size is not None and p.relative is None and p.ratio is None:
            sizes[key] = p.size.copy()
        else:
            raise ValueError(f"{key} 次要件需要 size 或 relative 和正数 ratio")
    # 每轮至少解析一个依赖，顶点上限定为 26。禁止以未定长度的伸缩件作尺寸基准。
    while pending:
        ready = {key for key in pending if parts[key].relative in sizes}
        if not ready:
            raise ValueError(f"尺寸循环依赖或缺少原型 {sorted(pending)}")
        for key in ready:
            p = parts[key]
            assert p.relative and p.ratio
            if parts[p.relative].span:
                raise ValueError("伸缩件长度尚未确定，不能作为比例基准")
            sizes[key] = [v * r for v, r in zip(sizes[p.relative], p.ratio, strict=True)]
        pending -= ready
    return sizes


def _link(
    p: Parameter,
    mount: _Mount,
    parts: dict[str, Parameter],
    sizes: _Table,
    forms: dict[str, FormTarget],
) -> Record:
    """求椭圆柱端面贴合椭球的最浅深度。用两个截面方向中较大的归一化半径。"""
    edge = dict(child=p.id, **mount.model_dump(exclude={"seat"}))
    if not mount.seat:
        return edge
    parent = parts.get(mount.parent)
    j = "xyz".index(mount.side[0])
    if (
        not parent
        or parent.shape != "cylinder"
        or parent.span
        or p.shape != "sphere"
        or mount.gap
        or any(mount.offset)
        or j != (_direction(forms[parent.id]) if parent.id in forms else 1)
    ):
        raise ValueError(f"{p.id} 端面嵌合只适用于同轴直柱与椭球")
    edge["inset"] = seat_depth(sizes[parent.id], sizes[p.id], j)
    return edge


def _solve(
    parts: dict[str, Parameter], sizes: _Table, plane: Projection, forms: dict[str, FormTarget]
) -> _Table:
    fixed: _Table = {}
    links = []
    spans = []
    for key, p in parts.items():
        if p.at is not None:
            x, y, z = p.at
            if max(map(abs, p.at)) > 10000 or z >= plane.focal:
                raise ValueError(f"{key} 锚点越界或穿过相机")
            # 以画幅中心深度处为公共原点。先求世界相对位置，再投影回旧的可编辑控制点。
            fixed[key] = (
                plane.axes
                @ [(x - 600) * (1 - z / plane.focal), (350 - y) * (1 - z / plane.focal), -z]
            ).tolist()
        edges = [_link(p, link, parts, sizes, forms) for link in p.mount]
        if p.span:
            if len(edges) != 2 or p.shape not in {"box", "cylinder"}:
                raise ValueError(f"{key} 伸缩直件必须指定两个相向的安装面")
            spans.append((key, edges))
        links.extend(edges)
    for key, edges in spans:
        if any(parts.get(e["parent"]) is None or parts[e["parent"]].span for e in edges):
            raise ValueError("伸缩基准须为已知固定件")
        fixed[key], sizes[key] = solve_span(sizes, fixed, edges[0], edges[1])
    return solve_anchors(sizes, fixed, links)


def _unit_scale(parts: dict[str, Parameter], sizes: _Table, centers: _Table, lens: Lens) -> float:
    """只有一个锚点的独立装配若出现亚像素尺寸，统一放大再制网，避免微小面退化。"""
    fixed = [key for key, p in parts.items() if p.at is not None]
    if len(fixed) != 1 or min(min(x) for x in sizes.values()) >= 1:
        return 1.0
    origin = centers[fixed[0]].copy()
    extent = max(
        2 * abs(v - origin[j]) + sizes[k][j] for k, c in centers.items() for j, v in enumerate(c)
    )
    x, y, r, b = lens.rect
    factor = max(1.0, min(r - x, b - y) / extent)
    for key, c in centers.items():
        centers[key] = [origin[i] + (v - origin[i]) * factor for i, v in enumerate(c)]
        sizes[key] = [v * factor for v in sizes[key]]
    return factor


def _canvas(center: list[float], plane: Projection) -> tuple[list[float], float]:
    # 这里使用与 Projection.world 完全相同的基。转置对 float32 非严格正交，改用逆变换。
    x, y, z = np.linalg.solve(plane.axes.astype(float), center)
    if plane.focal + z <= 1e-5:
        raise ValueError("装配后的控制点穿过相机")
    ratio = float(plane.focal / (plane.focal + z))
    return [float(600 + x * ratio), float(350 - y * ratio), -float(z)], ratio


def _direction(form: FormTarget) -> int:
    j = int(np.argmax(np.abs(form.axis)))
    if any(v != 0 for i, v in enumerate(form.axis) if i != j):
        raise ValueError(f"{form.id} 斜轴请用普通控制点")
    return j


def _loft(p: Parameter, form: FormTarget, center: list[float], plane: Projection) -> Record:
    # 第一半径在正视图内垂直主轴。沿 Z 扫掠时用世界 X 作首截面方向。
    j = _direction(form)
    if form.kind != "long":
        raise ValueError(f"{p.id} 参数放样须沿已知长轴")
    a, b = [(1, 2), (0, 2), (0, 1)][j]
    if p.thickness is not None and (
        len(p.thickness) != len(form.sections) or min(p.thickness) <= 0
    ):
        raise ValueError(f"{p.id} 厚度曲线应逐个对应内部截面，且全部为正")
    tips = p.tips or [0.0, 0.0]
    rows = [[0.0, tips[0]], *form.sections, [1.0, tips[1]]]
    second = [tips[0], *(p.thickness or [r[1] for r in form.sections]), tips[1]]
    points = []
    for (u, w), h in zip(rows, second, strict=True):
        c = center.copy()
        c[j] += (u - 0.5) * form.size[j] * (1 if form.axis[j] > 0 else -1)
        at, factor = _canvas(c, plane)
        points.append([*at, w * form.size[a] * factor / 2, h * form.size[b] * factor / 2])
    return dict(kind="loft", points=points, segments=p.segments or 24, steps=3)


def _fixed_assembly(
    rows: list[Record], plan: Record, targets: Structure, plane: Projection
) -> list[Record]:
    """已审的双端方案给出唯一同轴位置。端件的绝对画板坐标只用于原始构图，不能覆盖安装方式。"""
    rods = {m["id"]: m["endFit"] for m in plan.get("members", []) if m.get("endFit")}
    if not rods:
        return []
    if len(rows) > 32 or any(
        not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in rows
    ):
        raise ValueError("双端装配必须逐件提供造型")
    by_id = {r["id"]: r for r in rows}
    if len(by_id) != len(rows):
        raise ValueError("双端装配中零件 ID 重复")
    forms = {f.id: f for f in targets.forms}
    solved: dict[str, Record] = {}
    for root, mode in rods.items():
        edges = [e for e in plan["joints"] if e["child"] == root]
        if root not in forms or len(edges) != 2 or {e["end"] for e in edges} != {"start", "end"}:
            raise ValueError("双端安装需要已知轴件与两个有方向的端点")
        axis = _direction(forms[root])
        for key in [root, *(e["parent"] for e in edges)]:
            if key not in by_id or key in solved or key not in forms:
                raise ValueError("双端安装件须完整且不可重复约束")
            r = by_id[key]
            if r.get("kind") == "param":
                p = Parameter.model_validate(r)
                _sizes({key: p}, forms)
            else:
                plain = Piece.model_validate(r)
                if plain.count != 1 or (
                    plain.kind != "cylinder" and plain.rotation and any(plain.rotation)
                ):
                    raise ValueError("双端安装需使用单个无偏转原型")
                p = Parameter.model_validate(
                    dict(
                        id=key,
                        kind="param",
                        shape=plain.kind,
                        at=plain.at,
                        material=plain.material,
                        segments=plain.segments,
                    )
                )
            if p.at is not None and (max(map(abs, p.at)) > 10000 or p.at[2] >= plane.focal):
                raise ValueError("双端安装锚点无效")
            if mode == "seat":
                if p.shape != ("cylinder" if key == root else "sphere"):
                    raise ValueError("seat 要求中央为 cylinder，两个端件为 sphere")
            elif p.shape not in ({"box", "cylinder"} if key == root else {"box", "sphere"}):
                raise ValueError("face 要求直杆为 box/cylinder，端件为 box/sphere")
            item = p.model_dump(exclude_none=True)
            if key == root:
                if not p.at or p.mount:
                    raise ValueError("双端安装仅在直杆中心给出 at 基准")
            else:
                link = next(e for e in edges if e["parent"] == key)
                pos = (link["end"] == "end") == (forms[root].axis[axis] > 0)
                side = "xyz"[axis] + ("+" if pos else "-")
                if p.mount and (
                    len(p.mount) != 1
                    or p.mount[0].parent != root
                    or p.mount[0].side != side
                    or p.mount[0].gap
                    or any(p.mount[0].offset)
                    or (p.mount[0].seat and mode != "seat")
                ):
                    raise ValueError(f"{key} 与审核通过的双端安装方式冲突")
                item.pop("at", None)
                item["mount"] = [dict(parent=root, side=side, seat=mode == "seat")]
            solved[key] = item
    return [solved.get(r["id"], r) for r in rows]


def compile_parameters(
    data: Record, targets: Structure, lens: Lens, plan: Record | None = None
) -> tuple[Record, Record]:
    """显式参数件优先。旧稿只转换已审核的无歧义安装关系，另存求解证据。"""
    rows = data.get("pieces")
    if not isinstance(rows, list):
        return data, {}
    plane = Projection(Camera.model_validate(lens.world()["camera"]))
    fixed = _fixed_assembly(rows, plan, targets, plane) if plan else []
    inferred = bool(fixed)
    if fixed:
        rows = fixed
    elif not any(isinstance(p, dict) and p.get("kind") == "param" for p in rows):
        rows = infer_mounts(rows, targets, plan, plane) if plan else []
        if not rows:
            return data, {}
        inferred = True
    if not 1 <= len(rows) <= 32 or not all(
        isinstance(p, dict) and isinstance(p.get("id"), str) for p in rows
    ):
        raise ValueError("造型件必须具备唯一身份，最多32件")
    if len({p["id"] for p in rows}) != len(rows):
        raise ValueError("参数化装配中零件 ID 重复")
    parts = {r["id"]: Parameter.model_validate(r) for r in rows if r.get("kind") == "param"}
    if len(parts) > 26:
        raise ValueError("参数化组件不能多于26件")
    forms = {f.id: f for f in targets.forms}
    sizes = _sizes(parts, forms)
    if (
        not inferred
        and plan
        and targets.supports
        and parts.keys() == forms.keys()
        and len(parts) == len(rows)
        and all(p.at and not p.mount and p.shape in {"box", "sphere"} for p in parts.values())
    ):
        # 仅在没有自定义安装面的整组旧式画板锚点中，允许经审批的明确支承覆盖轴向位置。
        proxies = [
            dict(
                id=k, material=p.material, kind=p.shape, at=p.at, size=sizes[k], segments=p.segments
            )
            for k, p in parts.items()
        ]
        if mounted := infer_mounts(proxies, targets, plan, plane):
            rows = mounted
            parts = {r["id"]: Parameter.model_validate(r) for r in rows}
            inferred = True
    centers = _solve(parts, sizes, plane, forms)
    factor_units = _unit_scale(parts, sizes, centers, lens) if len(parts) == len(rows) else 1.0
    compiled = {}
    for key, p in parts.items():
        form = forms.get(key)
        if p.shape == "loft":
            assert form
            shape = _loft(p, form.model_copy(update={"size": sizes[key]}), centers[key], plane)
        else:
            at, factor = _canvas(centers[key], plane)
            size = [v * factor for v in sizes[key]]
            shape = dict(kind=p.shape, at=at, size=size)
            if p.segments is not None:
                shape["segments"] = p.segments
            if p.shape == "cylinder":
                j = _direction(form) if form else ("xyz".index(p.mount[0].side[0]) if p.span else 1)
                size[1], size[j] = size[j], size[1]
                if j != 1 or (form and form.axis[j] < 0):
                    sign = -1 if form and form.axis[j] < 0 else 1
                    shape["rotation"] = [
                        [0.0, 0.0, -90.0 * sign],
                        [180.0, 0.0, 0.0],
                        [90.0 * sign, 0.0, 0.0],
                    ][j]
        compiled[key] = {"id": key, "material": p.material, **shape}
    result = {**data, "pieces": [compiled.get(row["id"], row) for row in rows]}
    return result, {
        "inferred": inferred,
        "unitScale": factor_units,
        "parameters": [r for r in rows if r["id"] in parts],
        "centers": centers,
        "sizes": sizes,
    }


PARAMETRIC = """
核心件若为正交实心件，优先用 {id,material,kind:"param",shape:"box"或"sphere"或"cylinder"或"loft"}。自动读取已定世界三边，勿另写size。成组参数件只给基准件写at:[画板x,y,z]，其余用 mount:[{parent:另一param的ID,side:"x+"}] 贴在父件对应面中心。side 为世界 x+/x-/y+/y-/z+/z-，y+表示上方。可加offset三元切向偏移（父件半长倍数，法向0）、gap正间隙。次要param另填size或relative:原型ID及ratio:[三边倍率]，伸缩直件可填span:true及两个相向固定父面。正交long主轴param放样直接用目标截面，可加tips:[起止相对宽度]默认双尖、thickness:[逐站相对厚度]。非正交或弯曲件用原控制点。"""
