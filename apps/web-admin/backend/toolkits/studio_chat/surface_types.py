"""面向 CPU 光栅器的可复现程序材质，不接收脚本和外部纹理地址。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Surface(BaseModel):
    """局部投影图案。repeat 按水平和垂直方向计数，density 控制点亮的单元比例。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    kind: Literal["grid", "stripes", "dots", "label", "grain", "gradient", "radial", "band"]
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    repeat: list[Annotated[int, Field(ge=1, le=128)]] = Field(
        default_factory=lambda: [8, 12], min_length=2, max_length=2
    )
    fill: float = Field(default=0.62, gt=0, le=1)
    density: float = Field(default=0.75, ge=0, le=1)
    emission: float = Field(default=0, ge=0, le=8)
    seed: int = Field(default=0, ge=0, le=999999)
    text: str | None = Field(default=None, min_length=1, max_length=12)
    # 单条环带以静止实体的局部高度为基准。省略该字段时保留原有工程的序列化结果。
    span: list[Annotated[float, Field(ge=0, le=1)]] | None = Field(
        default=None, min_length=2, max_length=2, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_pattern(self) -> Self:
        if self.kind == "band":
            if self.span is None or self.span[0] >= self.span[1]:
                raise ValueError("band 需要从底至顶递增的相对高度 span，范围为 0 到 1")
        elif "span" in self.model_fields_set:
            raise ValueError("只有 band 材质可指定 span")
        if self.kind == "label" and (
            not self.text or not self.text.strip() or not self.text.isprintable()
        ):
            raise ValueError("label 需提供 1 到 12 个可打印字符")
        return self
