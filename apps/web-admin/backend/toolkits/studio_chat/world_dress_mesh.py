"""在原件的局部单位框内生成可复用细节。实例继续使用原有姿态、缩放和支点。"""

from dataclasses import dataclass, field
from math import cos, pi, sin, sqrt
from random import Random

from toolkits.studio_chat.creative_session import Record

type Point = tuple[float, float, float]


@dataclass
class _Mesh:
    vertices: list[list[float]] = field(default_factory=list)
    faces: list[list[int]] = field(default_factory=list)

    def solid(self, points: list[Point], faces: list[list[int]]) -> None:
        start = len(self.vertices)
        self.vertices.extend([round(n, 6) for n in p] for p in points)
        self.faces.extend([start + i for i in face] for face in faces)

    def beam(self, start: Point, end: Point, width: float, depth: float) -> None:
        """XY 面内定宽斜撑。封闭截面让侧视、反射、背光都能呈现实物轮廓。"""
        dx, dy = end[0] - start[0], end[1] - start[1]
        factor = 0.5 * width / sqrt(dx * dx + dy * dy)
        points = [
            (x - s * dy * factor, y + s * dx * factor, z + t * depth * 0.5)
            for x, y, z in (start, end)
            for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]
        faces = [[0, 2, 1], [2, 0, 3], [4, 5, 6], [6, 7, 4]]
        for a in range(4):
            b = (a + 1) % 4
            faces.extend([[a, b, b + 4], [a, b + 4, a + 4]])
        self.solid(points, faces)

    def export(self, axes: tuple[int, int, int] = (0, 1, 2)) -> Record:
        # 局部置换后保持外法线。最薄方向作为装饰面的法线，适应地面、侧墙和横梁。
        if axes[1] != (axes[0] + 1) % 3:
            for f in self.faces:
                f.reverse()
        order = [axes.index(i) for i in range(3)]
        return dict(
            type="mesh", vertices=[[p[i] for i in order] for p in self.vertices], faces=self.faces
        )


def relief(style: str, axes: tuple[int, int, int], count: int) -> Record:
    """窗间层线、格构或带有双道收口的边框，均在双面构造，复用到阵列的每件。"""
    mesh = _Mesh()
    if style == "facade":
        # 环绕四面，隔层加宽腰线；竖肋和水平分隔避开共面闪烁。
        for i in range(count + 1):
            y = (i / count - 0.5) * 0.99
            w = (0.16 if i % 4 == 0 else 0.08) / count
            mesh.beam((-0.507, y, 0), (0.507, y, 0), w, 1.014)
        for z in (-0.5, 0.5):
            for x in (-0.48, -0.17, 0.17, 0.48):
                mesh.beam((x, -0.49, z), (x, 0.49, z), 0.016, 0.03)
    else:
        for side in (-1, 1):
            z = side * 0.5
            for y in (-0.44, 0.44):
                mesh.beam((-0.503, y, z), (0.503, y, z), 0.056, 0.095)
                mesh.beam((-0.495, y * 0.86, z), (0.495, y * 0.86, z), 0.019, 0.072)
            for i in range(count + 1):
                x = (i / count - 0.5) * 0.968
                mesh.beam((x, -0.46, z), (x, 0.46, z), 0.045 / count, 0.075)
                if i < count and style == "lattice":
                    for sign in (1, -1):
                        mesh.beam(
                            (x, 0.418 * sign, z),
                            (x + 0.968 / count, -0.418 * sign, z),
                            0.033 / count,
                            0.065,
                        )
    return mesh.export(axes)


def collars(count: int) -> Record:
    """圆柱腰线沿局部截面闭合，内缘嵌入最低八边柱，避免侧视悬空。"""
    mesh = _Mesh()
    n = 16
    for i in range(count):
        y = (i / (count - 1) - 0.5) * 0.9
        profile = [(0.455, -0.015), (0.527, -0.009), (0.527, 0.009), (0.455, 0.015)]
        points = [
            (r * cos(2 * pi * j / n), y + h, r * sin(2 * pi * j / n))
            for r, h in profile
            for j in range(n)
        ]
        faces = []
        for band in range(len(profile)):
            for j in range(n):
                a, b = band * n + j, band * n + (j + 1) % n
                c, d = (a + n) % len(points), (b + n) % len(points)
                faces.extend([[a, c, b], [b, c, d]])
        mesh.solid(points, faces)
    return mesh.export()


def canopy(seed: int, rounded: bool, levels: int) -> Record:
    """锥形或圆冠原件的等高替换。分层枝簇带独立叶脊、错位尖端和背面，保留透光间隙。"""
    mesh = _Mesh()
    rng = Random(seed)
    mesh.beam((0, -0.5, 0), (0, 0.46, 0), 0.073, 0.074)
    for i in range(levels):
        fraction = i / levels
        width = 0.48 * (sqrt(1 - (1.68 * fraction - 0.8) ** 2) if rounded else 1 - fraction * 0.91)
        bottom = -0.395 + 0.81 * fraction
        top = min(0.5, bottom + 1.78 / levels)
        n = round(8 + 9 * width)
        offset = i * 2.39996
        for j in range(n):
            a = offset + (j + rng.uniform(-0.18, 0.18)) * (2 * pi / n)
            r = rng.uniform(0.72, 1.04) * width
            y = bottom + rng.uniform(-0.35, 0.2) / levels

            def point(angle: float, length: float, height: float) -> Point:
                return (cos(angle) * length, height, sin(angle) * length)

            # 各支沿树干相交，末端外伸；同层缺口由上下层错开遮掩。
            mesh.solid(
                [
                    (0, top, 0),
                    point(a - 4 / n, r * 0.69, y + 0.22 / levels),
                    point(a, r, y),
                    point(a + 4 / n, r * 0.72, y + 0.17 / levels),
                    point(a, r * 0.62, y + 0.54 / levels),
                    (0, bottom + 0.1 / levels, 0),
                ],
                [
                    [0, 4, 1],
                    [0, 3, 4],
                    [1, 4, 2],
                    [2, 4, 3],
                    [1, 2, 5],
                    [2, 3, 5],
                    [0, 1, 5],
                    [0, 5, 3],
                ],
            )
    return mesh.export()
