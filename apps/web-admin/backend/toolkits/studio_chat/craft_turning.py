"""把已冻结的旋转轴和截面直接编译到原有网格协议。"""

from math import atan2, degrees, hypot
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record


class Turned(Contract):
    """轴向长度、外径和端部宽度由设计师决定，开放通孔保留内壁。"""

    id: str
    material: str
    kind: Literal["turned"]
    at: list[float] = Field(min_length=3, max_length=3)
    span: float = Field(gt=0, le=5000)
    diameter: float = Field(gt=0, le=5000)
    ends: list[float] = Field(min_length=2, max_length=2)
    bore: float = Field(default=0, ge=0, lt=1)
    segments: int = Field(default=24, ge=8, le=48)
    rotation: list[float] | None = Field(default=None, min_length=3, max_length=3)


def _turn(shape: FormTarget | None, raw: Record) -> Record:
    blank = Turned.model_validate(raw)
    if not all(0 <= x <= 1 for x in blank.ends):
        raise ValueError("ends 只接受两端相对直径0到1")
    if shape and (
        shape.cavity in ("bowl", "open") or bool(blank.bore) != (shape.cavity == "through")
    ):
        raise ValueError("贯穿孔必须填bore，实心件不填，开口凹腔用basin")
    # 次要件无独立截面目标时，按所给两端直径与中心最大直径建造双锥台。
    rings = shape.sections if shape else [[0.5, 1.0]]
    curve = [[0.0, blank.ends[0]], *rings, [1.0, blank.ends[1]]]
    profile = [[blank.diameter * w / 2, (u - 0.5) * blank.span] for u, w in curve]
    if blank.bore:
        if min(w for _, w in curve) <= blank.bore:
            raise ValueError("通孔直径必须小于每一截面的外径")
        inner = blank.diameter * blank.bore / 2
        profile.extend([[inner, blank.span / 2], [inner, -blank.span / 2], profile[0].copy()])
    else:
        # 有厚度的平端需要端盖，尖端本身已经落在极点。
        if blank.ends[0]:
            profile.insert(0, [0.0, -blank.span / 2])
        if blank.ends[1]:
            profile.append([0.0, blank.span / 2])
    return {
        "kind": "lathe",
        "id": blank.id,
        "at": blank.at,
        "material": blank.material,
        "profile": profile,
        "segments": blank.segments,
        **({"rotation": blank.rotation} if blank.rotation else {}),
    }


def apply_axes(data: Record, targets: Structure) -> Record:
    """旋转件沿契约世界轴建模。阵列只旋转原型，后续由编译器绕其公转轴实例化。"""
    lookup = {f.id: f for f in targets.forms}
    parts = []
    if not isinstance(data.get("pieces"), list):
        raise ValueError("需要主体实物数组")
    for raw in data["pieces"]:
        if not isinstance(raw, dict):
            raise ValueError("每个实物都需要对象和设计ID")
        if not isinstance(raw.get("id"), str) or not raw["id"]:
            raise ValueError("几何件需要有效的字符串 ID")
        target = lookup.get(raw["id"])
        piece = dict(raw)
        if raw.get("kind") == "turned":
            repeat = {k: piece.pop(k) for k in ("step", "count", "orbit") if k in piece}
            piece = {**_turn(target, piece), **repeat}
        if target and piece.get("kind") in {"lathe", "basin", "torus", "cylinder", "cone"}:
            x, y, z = target.axis
            # 网格统一使用局部 Y。画板 torus 编译时另有一次正向 90°。
            rx = degrees(atan2(z, hypot(x, y))) - (90 if piece["kind"] == "torus" else 0)
            piece["rotation"] = [rx, 0.0, degrees(atan2(-x, y))]
        parts.append(piece)
    return {**data, "pieces": parts}


TURNING = """
如 branches 声明 opposedAxis，两臂务必使用分立的控制点从同一根部向该世界轴负侧、正侧依次展开。按单枝尺寸建模，不能各自再做整组，禁止以一条曲线折返代替两枝。
核心件验收约束是冻结目标，所有核心件必须保留独立原ID。按size保持不同部件的相对比例、截面、连接，不得用独立装饰件冒充。世界Y向上，画板坐标y向下。核心旋转件的局部Y会自动对齐axis，torus孔轴也会自动对齐，无需重复旋转。cylinder、cone的size依次为局部直径、轴长、另一局部直径。
针对直轴旋转对称的核心件可用 kind=turned，提供 id,material,at:[画板中心x,y,z],span:轴向全长像素,diameter:最大直径像素,ends:[负端相对直径,正端相对直径]范围0~1。自动使用目标截面生成曲面和端盖。如果目标为through，补 bore:通孔直径/最大外径，该值必须小于所有截面和端部的相对直径。圆环仍用torus，凹腔用basin。非旋转体仍用独立控制点建模。重复组按count展开。"""
