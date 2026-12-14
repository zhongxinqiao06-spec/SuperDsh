"""声明式图层的严格输入和绘制预算。任何文本都只作为字形数据使用。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

MAX_SIDE = 4096
MAX_PIXELS = 4_194_304
_MAX_LAYER_PIXELS = 32 * 1024 * 1024

Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")]
_Coord = Annotated[int, Field(ge=0, le=MAX_SIDE)]
_Point = Annotated[list[_Coord], Field(min_length=2, max_length=2)]
_Box = Annotated[list[_Coord], Field(min_length=4, max_length=4)]
_REGION = TypeAdapter(_Box)


def checked_region(region: list[int], width: int, height: int) -> tuple[int, int, int, int]:
    """验证左上角和宽高，保证区域完全落在方向校正后的像素内。"""
    try:
        x, y, w, h = _REGION.validate_python(region, strict=True)
    except ValidationError:
        raise ValueError("选区需要四个非负整数 [x,y,width,height]") from None
    if not w or not h or x + w > width or y + h > height:
        raise ValueError("选区为空或超出画布")
    return x, y, w, h


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Layer(_Strict):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    fill: Color


class Rectangle(_Layer):
    """圆角半径以原始画布像素计。"""

    type: Literal["rect"]
    box: _Box
    radius: _Coord = 0


class Ellipse(_Layer):
    """椭圆边界框使用左上角及宽高。"""

    type: Literal["ellipse"]
    box: _Box


class Gradient(_Layer):
    """矩形渐变从左向右或从上向下插值，起止颜色可各自含透明度。"""

    type: Literal["gradient"]
    box: _Box
    end_fill: Color = Field(alias="endFill")
    axis: Literal["x", "y"]


class Polygon(_Layer):
    """多边形按输入顺序连线并闭合。"""

    type: Literal["polygon"]
    points: list[_Point] = Field(min_length=3, max_length=128)


class Polyline(_Layer):
    """折线宽度以源图像素计。"""

    type: Literal["line"]
    points: list[_Point] = Field(min_length=2, max_length=128)
    width: int = Field(ge=1, le=128, default=1)


class TextLayer(_Layer):
    """单行文字，不接受字体路径或富文本标记语义。"""

    type: Literal["text"]
    x: _Coord
    y: _Coord
    size: int = Field(ge=8, le=256)
    text: str = Field(min_length=1, max_length=256)


Layer = Annotated[
    Rectangle | Ellipse | Gradient | Polygon | Polyline | TextLayer, Field(discriminator="type")
]


def shape_bounds(
    layer: Rectangle | Ellipse | Gradient | Polygon | Polyline, width: int, height: int
) -> tuple[int, int, int, int]:
    """计算局部绘制范围，折线在画布边缘只裁掉超出边界的笔画。"""
    if isinstance(layer, Rectangle | Ellipse | Gradient):
        x, y, w, h = checked_region(layer.box, width, height)
        if isinstance(layer, Rectangle) and layer.radius * 2 > min(w, h):
            raise ValueError("圆角半径不能超过图层短边的一半")
        if isinstance(layer, Gradient) and (w if layer.axis == "x" else h) < 2:
            raise ValueError("渐变方向至少需要两个像素")
        return x, y, w, h
    xs = [p[0] for p in layer.points]
    ys = [p[1] for p in layer.points]
    if max(xs) >= width or max(ys) >= height:
        raise ValueError("图层顶点超出画布")
    if len({tuple(p) for p in layer.points}) < (2 if isinstance(layer, Polyline) else 3):
        raise ValueError("有效顶点数不足")
    padding = (layer.width + 1) // 2 if isinstance(layer, Polyline) else 0
    left = max(0, min(xs) - padding)
    top = max(0, min(ys) - padding)
    right = min(width, max(xs) + padding + 1)
    bottom = min(height, max(ys) + padding + 1)
    return left, top, right - left, bottom - top


class GraphicSpec(_Strict):
    """白名单图元和稳定图层 ID 构成可再次渲染的源稿。"""

    width: int = Field(ge=1, le=MAX_SIDE)
    height: int = Field(ge=1, le=MAX_SIDE)
    background: Color = "#00000000"
    layers: list[Layer] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_budget(self) -> "GraphicSpec":
        """分配像素前先验累计负载，避免大量全幅图层绕过单图上限。"""
        if self.width * self.height > MAX_PIXELS:
            raise ValueError("画布总像素超限")
        if len({layer.id for layer in self.layers}) != len(self.layers):
            raise ValueError("图层 ID 不能重复")
        pixels = vertices = characters = 0
        for layer in self.layers:
            if isinstance(layer, TextLayer):
                if not layer.text.isprintable() or not layer.text.strip():
                    raise ValueError("文字图层必须是非空可打印单行")
                characters += len(layer.text)
                pixels += min(self.width, len(layer.text) * layer.size) * layer.size
            else:
                _, _, w, h = shape_bounds(layer, self.width, self.height)
                pixels += w * h
                if isinstance(layer, Polygon | Polyline):
                    vertices += len(layer.points)
        if pixels > _MAX_LAYER_PIXELS or vertices > 2048 or characters > 2048:
            raise ValueError("图层累计面积、顶点或文字总量超限")
        return self


def parse_spec(spec: dict[str, object]) -> GraphicSpec:
    """仅报告可操作的首处错误，不将原始图层内容带入工具错误。"""
    layers = spec.get("layers") if isinstance(spec, dict) else None
    if not isinstance(layers, list) or not 1 <= len(layers) <= 128:
        raise ValueError("画布需要一到一百二十八个图层")
    for item in layers:
        if not isinstance(item, dict) or len(item) > 12:
            raise ValueError("图层字段过多或类型无效")
        if any(
            isinstance(item.get(key), list) and len(item[key]) > limit
            for key, limit in (("points", 128), ("box", 4))
        ):
            raise ValueError("图层几何数据过长")
    try:
        return GraphicSpec.model_validate(spec)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_url=False)[0]
        if issue["type"] == "value_error":
            raise ValueError(issue["msg"].removeprefix("Value error, ")) from None
        path = issue["loc"]
        target = (
            f"第 {path[1] + 1} 个图层"
            if len(path) >= 2 and path[0] == "layers" and isinstance(path[1], int)
            else "画布规格"
        )
        raise ValueError(f"{target}不符合声明式绘图约束（{issue['type']}）") from None
