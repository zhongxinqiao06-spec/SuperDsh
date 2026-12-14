"""布景自然层。连续山脊和成组树冠均为可从任意视角重绘的世界空间三角面。"""

from dataclasses import dataclass, field
from math import ceil, cos, sin, tau
from random import Random

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Course, Layout
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera


@dataclass
class _Shape:
    vertices: list[list[float]] = field(default_factory=list)
    faces: list[list[int]] = field(default_factory=list)

    def point(self, x: float, y: float, z: float) -> int:
        self.vertices.append([round(x, 6), round(y, 6), round(z, 6)])
        return len(self.vertices) - 1

    def mesh(self, name: str) -> Record:
        return {"type": "mesh", "id": name, "vertices": self.vertices, "faces": self.faces}


def _color(a: str, b: str, mix: float, gain: float = 1) -> str:
    values = zip(bytes.fromhex(a[1:]), bytes.fromhex(b[1:]), strict=True)
    return "#" + bytes(min(255, round((x * (1 - mix) + y * mix) * gain)) for x, y in values).hex()


def _surface(course: Course, name: str, weight: float) -> Record:
    # 采用用户指定的两种色相；低处较暗，上方和朝光面保留明度。
    return {
        "id": name,
        "color": _color(course.base, course.accent, weight),
        "roughness": 0.91,
        "surface": {"kind": "gradient", "color": _color(course.base, course.accent, 0.04, 0.55)},
    }


def _sides(course: Course) -> list[int]:
    return {"left": [-1], "right": [1], "both": [-1, 1], "cross": [0], "back": [0]}[course.side]


def _span(course: Course) -> tuple[float, float]:
    return min(course.near, course.far), max(course.near, course.far)


def _line(rng: Random, peaks: int) -> list[float]:
    return [
        rng.uniform(0.54, 1.33) if i % 2 else rng.uniform(0.16, 0.62) for i in range(peaks * 2 + 1)
    ]


def _height(line: list[float], t: float) -> float:
    p = max(0, min(1, t)) * (len(line) - 1)
    i = min(len(line) - 2, int(p))
    return line[i] + (line[i + 1] - line[i]) * (p - i)


def _ridge(
    rng: Random, course: Course, width: float, side: int, depth: float, budget: int
) -> _Shape:
    # 沿山脊布置多频峰谷，横向采样侵蚀坡面。所有邻格共用顶点，切换镜头不会露出拼缝。
    result = _Shape()
    near, far = _span(course)
    if far - near < 0.12 * near:
        near *= 0.86
        far *= 1.14
    rows = 8 if budget >= 800 else 4
    cols = min(170, budget // (2 * rows))
    major = _line(rng, min(max(1, cols // 3), course.count))
    detail = _line(rng, max(2, cols // 3))
    phase = rng.uniform(0, tau)
    irregular = course.irregularity
    for i in range(cols + 1):
        t = (i + rng.uniform(-0.26, 0.26)) / cols if 0 < i < cols else i / cols
        peak = 0.87 + irregular * (0.71 * _height(major, t) + 0.4 * _height(detail, t) - 0.78)
        d = near * (far / near) ** t if side else depth
        full = width * d
        # 保留指定侧面的外缘，同时让坡脚进入最近的可视锥；与主体中轴保持间隙。
        edge = min(0.585 * full, max(width * course.gap, 0.14 * full))
        roll = sin(phase + t * 13) + 0.43 * sin(t * 29 - phase)
        crest = edge * (0.93 + 0.074 * roll)
        for j in range(rows + 1):
            u = 2 * j / rows - 1
            v = u + (rng.uniform(-0.45, 0.45) / rows if 0 < abs(u) < 1 else 0)
            relief = (1 - abs(v) ** 1.25) ** 1.26
            y = relief * max(0.08, peak + irregular * rng.uniform(-0.11, 0.11))
            if side:
                span = crest - min(0.74 * crest, 0.352 * full) if v < 0 else 0.82 * full - crest
                x = side * (crest + span * v)
                z = -20 * d
                if i in (0, cols):
                    y = 0
            else:
                x = full * (t - 0.5) * 1.31
                z = -20 * d * (1 + 0.06 * roll + 0.28 * v)
            result.point(x, y, z)
        if i:
            for j in range(rows):
                a = (i - 1) * (rows + 1) + j
                b = a + rows + 1
                # 选择较短的对角线，减少顺着规则网格方向的长折痕。
                h = result.vertices
                if abs(h[a][1] - h[b + 1][1]) < abs(h[a + 1][1] - h[b][1]):
                    result.faces.extend(([a, b, b + 1], [a, b + 1, a + 1]))
                else:
                    result.faces.extend(([a, b, a + 1], [a + 1, b, b + 1]))
    return result


def _ring(shape: _Shape, top: int, base: int | None, ring: list[int]) -> None:
    for i, p in enumerate(ring):
        shape.faces.append([top, p, ring[i - 1]])
        if base is not None:
            shape.faces.append([base, ring[i - 1], p])


def _tree(
    shape: _Shape, rng: Random, offset: float, h: float, limit: int, irregular: float, bank: bool
) -> None:
    # 躯干渐细，枝条依黄金角错开，各层径向长短交错以形成通透的树梢剪影。
    lean = rng.uniform(-0.105, 0.105) * irregular
    bend = rng.uniform(-0.065, 0.065) * irregular

    def point(y: float, r: float = 0, angle: float = 0) -> int:
        return shape.point(
            offset + h * (lean * y * y + r * cos(angle)), h * y, h * (bend * y + r * sin(angle))
        )

    stem = 5 if limit >= 42 else 3
    foot = [point(0, 0.028, i * tau / stem) for i in range(stem)]
    _ring(shape, point(0.9), None, foot)
    available = limit - stem
    if bank and available >= 18:
        # 仅在树根附近形成小片岸石，不重复建立地面或水面。
        shore = [point(0, rng.uniform(0.18, 0.34), tau * i / 6) for i in range(6)]
        _ring(shape, point(0.047), None, shore)
        available -= 6
    closed = available >= 152
    sides = 2 if closed else 1
    tiers = min(12, max(2, int((available / sides) ** 0.5 * 0.91)))
    points = min(28, available // (tiers * sides))
    root = rng.uniform(0.14, 0.26)
    width = rng.uniform(0.155, 0.245)
    phase = rng.uniform(0, tau)
    for layer in range(tiers):
        t = layer / tiers
        y = root + (1 - root) * t
        radius = width * (1 - 0.92 * t) ** 0.76
        top = point(1 if layer == tiers - 1 else min(0.96, y + (1 - root) * 1.74 / tiers))
        base = point(y - 0.02) if closed else None
        ring = []
        for i in range(points):
            a = phase + 2.4 * layer + tau * (i + rng.uniform(-0.16, 0.16)) / points
            r = radius * rng.uniform(0.8, 1.21) * (1 if i % 2 else 0.53)
            ring.append(point(y + rng.uniform(-0.12, 0.5) * radius, r, a))
        _ring(shape, top, base, ring)


def _grove(
    result: Record,
    rng: Random,
    course: Course,
    index: int,
    width: float,
    height: float,
    budget: int,
    bank: bool,
) -> None:
    sides = _sides(course)
    near, far = _span(course)
    if sides != [0] and far - near < 0.12 * near:
        near *= 0.86
        far *= 1.14
    trees = course.count * len(sides)
    # 每个实例最多打包两棵树，两个方向共 72 棵仍只需 36 个实例。
    group = 2 if trees > 42 else 1
    groups = ceil(course.count / group)
    cost = min(380, budget // trees)
    variants = min(4, groups * len(sides))
    templates: dict[int, list[str]] = {}
    for slot in range(variants):
        n = 1 if group == 2 and course.count % 2 and slot == 0 else group
        mesh = _Shape()
        for j in range(n):
            _tree(
                mesh,
                rng,
                (j - (n - 1) * 0.5) * 0.39,
                1 if j == 0 else rng.uniform(0.7, 1.08),
                cost,
                course.irregularity,
                bank,
            )
        name = f"land_{index}_{slot}"
        result["meshes"].append(mesh.mesh(name))
        result["materials"].append(_surface(course, name, 0.2 + 0.16 * slot))
        templates.setdefault(n, []).append(name)
    for side in sides:
        for i in range(groups):
            n = min(group, course.count - group * i)
            name = rng.choice(templates[n])
            t = (i + 0.5 + rng.uniform(-0.31, 0.31) * course.irregularity) / groups
            d = near * (far / near) ** t if side else rng.uniform(near, far)
            h = height * (1 + rng.uniform(-0.45, 0.39) * course.irregularity)
            if side:
                x = side * max(
                    min(0.16 * h, 0.08 * width * d),
                    min(course.gap * width, 0.38 * width * d)
                    + rng.uniform(-0.26, 0.11) * h * course.irregularity,
                )
                angle = rng.uniform(56, 124) if n > 1 else rng.uniform(0, 360)
            else:
                x = (t - 0.5) * width * d * 1.14
                angle = rng.uniform(-28, 28) if n > 1 else rng.uniform(0, 360)
            result["objects"].append(
                {
                    "id": f"land_{index}_{len(result['objects'])}_tree",
                    "mesh": name,
                    "material": name,
                    "position": [x, 0, -20 * d],
                    "scale": [h, h, h],
                    "rotation": [0, angle, 0],
                }
            )


def terrain(lens: Lens, plan: Layout, course: Course, index: int, budget: int) -> Record:
    """为自然布景生成独立可合并的材料、网格及实例；三角面预算计入所有实例。"""
    if course.kind not in {"ridge", "grove"}:
        raise ValueError("自然层只接受 ridge 或 grove")
    if budget < max(48, course.count * len(_sides(course)) * 12 if course.kind == "grove" else 48):
        raise ValueError("自然层可用三角面过少")
    rng = Random(plan.seed * 65537 + index)
    focal = Projection(Camera.model_validate(lens.world()["camera"])).focal
    width = 1200 * 20 / focal
    height = max(0.01, course.height * 700 * 20 / focal)
    result: Record = {"materials": [], "meshes": [], "objects": []}
    if course.kind == "grove":
        _grove(result, rng, course, index, width, height, budget, lens.ground == "water")
        return result
    near, far = _span(course)
    banks = _sides(course)
    if banks == [0] and far > near * 1.1:
        banks = [0] * min(4, 1 + ceil((far / near - 1) * 2), max(1, budget // 360))
    for layer, side in enumerate(banks):
        name = f"land_{index}_{layer}"
        t = layer / max(1, len(banks) - 1) if not side else 0
        depth = near * (far / near) ** t
        shape = _ridge(rng, course, width, side, depth, budget // len(banks))
        result["meshes"].append(shape.mesh(name))
        result["materials"].append(_surface(course, name, 0.3 + 0.32 * t))
        gain = (0.56 + 0.61 * t) * (depth / far) ** 0.61 if len(banks) > 1 and not side else 1
        result["objects"].append(
            {
                "id": name + "_ridge",
                "mesh": name,
                "material": name,
                "position": [0, 0, 0],
                "scale": [1, max(0.001, height * gain), 1],
            }
        )
    return result
