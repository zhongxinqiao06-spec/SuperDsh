"""绘本式演示的受限矢量画笔。内部统一用设计坐标，输出原生形状与可编辑路径。"""

import math
from collections.abc import Sequence

from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.slide import Slide
from pptx.util import Inches

Point = tuple[float, float]


def mix(a: str, b: str, k: float) -> str:
    """在主题色间插值，用于衣物褶面、光照与远景。"""
    return "".join(
        f"{round(int(a[i : i + 2], 16) * (1 - k) + int(b[i : i + 2], 16) * k):02X}"
        for i in (0, 2, 4)
    )


class Pen:
    """每个部件独立绘制。镜像仅变换轮廓顶点，不翻转文字。"""

    def __init__(
        self,
        slide: Slide,
        x: float = 0,
        y: float = 0,
        scale: float = 1,
        flip: int = 1,
        group: str = "环境",
    ):
        self.slide, self.x, self.y, self.scale, self.flip, self.group = (
            slide,
            x,
            y,
            scale,
            flip,
            group,
        )
        self.count = 0

    def point(self, x: float, y: float) -> Point:
        return self.x + self.flip * x * self.scale, self.y + y * self.scale

    def child(
        self, x: float, y: float, scale: float = 1, flip: int = 1, group: str = "细节"
    ) -> "Pen":
        return Pen(self.slide, *self.point(x, y), scale * self.scale, self.flip * flip, group)

    def _paint(self, shape, color: str) -> None:
        self.count += 1
        shape.name = f"{self.group} {self.count:02d}"
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(color)
        shape.line.fill.background()

    def oval(
        self, color: str, x: float, y: float, rx: float, ry: float | None = None, angle: float = 0
    ) -> None:
        cx, cy = self.point(x, y)
        a, b = rx * self.scale, (ry or rx) * self.scale
        shape = self.slide.shapes.add_shape(
            MSO_SHAPE.OVAL,
            Inches((cx - a) / 120),
            Inches((cy - b) / 120),
            Inches(2 * a / 120),
            Inches(2 * b / 120),
        )
        shape.rotation = angle * self.flip
        self._paint(shape, color)

    def path(self, color: str, *points: Point, smooth: bool = False) -> None:
        """周期 Catmull-Rom 采样只接受内部有限坐标，不执行外来绘图指令。"""
        coords: Sequence[Point] = points
        if smooth:
            samples = []
            for i, p in enumerate(points):
                a, b, c = (
                    points[i - 1],
                    points[(i + 1) % len(points)],
                    points[(i + 2) % len(points)],
                )
                for n in range(6):
                    t = n / 6

                    def component(
                        j: int, t: float = t, a: Point = a, p: Point = p, b: Point = b, c: Point = c
                    ) -> float:
                        return p[j] + 0.5 * t * (
                            b[j]
                            - a[j]
                            + t
                            * (
                                2 * a[j]
                                - 5 * p[j]
                                + 4 * b[j]
                                - c[j]
                                + t * (3 * p[j] - 3 * b[j] + c[j] - a[j])
                            )
                        )

                    samples.append((component(0), component(1)))
            coords = samples
        positions = [tuple(round(v * 20) for v in self.point(x, y)) for x, y in coords]
        builder = self.slide.shapes.build_freeform(
            positions[0][0], positions[0][1], scale=Inches(1) / 2400
        )
        builder.add_line_segments(positions[1:], close=True)
        self._paint(builder.convert_to_shape(), color)

    def star(self, x: float, y: float, r: float, color: str) -> None:
        self.path(
            color,
            (x, y - r),
            (x + r * 0.16, y - r * 0.17),
            (x + r * 0.73, y),
            (x + r * 0.16, y + r * 0.16),
            (x, y + r),
            (x - r * 0.16, y + r * 0.16),
            (x - r * 0.73, y),
            (x - r * 0.16, y - r * 0.17),
        )

    def limb(self, color: str, a: Point, b: Point, r: float, end: float | None = None) -> None:
        angle = math.atan2(b[1] - a[1], b[0] - a[0])
        u, v = math.sin(angle), -math.cos(angle)
        s = end or r
        self.path(
            color,
            (a[0] + r * u, a[1] + r * v),
            (b[0] + s * u, b[1] + s * v),
            (b[0] - s * u, b[1] - s * v),
            (a[0] - r * u, a[1] - r * v),
        )
        self.oval(color, *a, r)
        self.oval(color, *b, s)
