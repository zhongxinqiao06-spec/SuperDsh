"""成组的实体立面、平台和高架构件。按镜头景深分配细节，严守场景预算。"""

from math import atan2, degrees
from random import Random

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Course, Layout
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera

_WALLS = {"facade", "gable", "masonry"}


def mix(a: str, b: str, t: float) -> str:
    return (
        "#"
        + bytes(
            round(x * (1 - t) + y * t)
            for x, y in zip(bytes.fromhex(a[1:]), bytes.fromhex(b[1:]), strict=True)
        ).hex()
    )


class Structures:
    """墙面与装饰均由共享立方体实例生成，允许漫游中看到真实侧面和背面。"""

    def __init__(self, lens: Lens, layout: Layout, capacity: int, material_cap: int) -> None:
        self.capacity = capacity
        self.material_cap = material_cap
        self.plan = layout
        self.rand = Random(layout.seed)
        self.pixel = 20 / Projection(Camera.model_validate(lens.world()["camera"])).focal
        self.w, self.h = self.pixel * 1200, self.pixel * 700
        self.objects: list[Record] = []
        self.materials: list[Record] = []
        self.lights: list[Record] = []
        self.signs = 0
        self.level = layout.lampPower
        self.metal = self.material("#283142", metallic=0.6, roughness=0.35)

    def material(self, color: str, **extra: object) -> str:
        props = {"color": color, **extra}
        for item in self.materials:
            if all(item.get(k) == v for k, v in props.items()) and len(props) + 1 == len(item):
                return str(item["id"])
        if len(self.materials) >= self.material_cap:
            return str(
                min(
                    self.materials,
                    key=lambda m: sum(
                        abs(a - b)
                        for a, b in zip(
                            bytes.fromhex(color[1:]), bytes.fromhex(m["color"][1:]), strict=True
                        )
                    ),
                )["id"]
            )
        key = f"finish{len(self.materials)}"
        self.materials.append({"id": key, **props})
        return key

    def put(
        self,
        m: str,
        center: tuple[float, float, float],
        dims: tuple[float, float, float],
        yaw: float = 0,
    ) -> None:
        if len(self.objects) >= self.capacity:
            return
        self.objects.append(
            {
                "id": f"built{len(self.objects)}",
                "mesh": "unit.course",
                "material": m,
                "position": [round(x, 5) for x in center],
                "scale": [max(0.002, round(x, 5)) for x in dims],
                "rotation": [0, round(yaw, 4), 0],
            }
        )

    def palette(self, i: int) -> str:
        return self.plan.palette[i % len(self.plan.palette)]

    def lamp(self, color: str) -> str:
        return self.material(color, emission=min(3.0, self.level * 0.65), roughness=0.35)

    def badge(self, x: float, y: float, z: float, sign: int, span: float) -> None:
        """把有字标识装在可见的内侧墙，采用转角支架防止共面闪烁。"""
        labels = self.plan.lettering
        if self.signs >= len(labels):
            return
        i = self.signs
        self.signs += 1
        text = labels[i]
        color = self.palette(i)
        vertical = not text.isascii() and len(text) <= 8
        length = span * self.rand.uniform(0.52, 0.95)
        thick = length / max(2.2, len(text) * (0.9 if vertical else 0.55))
        w, h = (thick, length) if vertical else (length, thick)
        angle = degrees(atan2(-x, -z))
        x -= sign * w * 0.36
        bg = self.material(
            mix("#04081A", color, 0.08),
            emission=0.12,
            surface={
                "kind": "label",
                "color": color,
                "text": text,
                "emission": min(8.0, self.level * 1.35),
            },
        )
        self.put(bg, (x, y, z), (w, h, 0.16), angle)
        for shift in (-0.36, 0.36):
            self.put(
                self.metal, (x + sign * w * 0.36, y + shift * h, z - 0.06), (w * 0.84, 0.055, 0.055)
            )
        if len(self.lights) < 8:
            self.lights.append(
                {
                    "position": [x - sign * 0.5, y, z + 0.25],
                    "color": color,
                    "radius": max(1.0, min(25, length * 1.3)),
                    "intensity": min(18.0, self.level * 1.65),
                }
            )

    def facade(self, c: Course, side: int, near: float, far: float) -> None:
        width = self.w * c.gap
        across = not side
        spacing = ((near + far) * self.w / 20 if across else far - near) / max(c.count, 1)
        spacing = max(self.w * 0.03, spacing)
        if c.kind != "facade":
            self.low_rise(c, side, near, far, spacing)
            return
        walls = []
        for tier in range(3):
            accent = mix(c.accent, self.palette(tier), 0.36)
            wall = mix(c.base, c.accent, 0.04 + 0.032 * tier)
            walls.append(
                self.material(
                    wall,
                    roughness=0.42,
                    metallic=0.28,
                    emission=0.13,
                    surface={
                        "kind": "grid",
                        "color": accent,
                        "repeat": [self.rand.randint(7, 17), self.rand.randint(21, 49)],
                        "fill": self.rand.uniform(0.4, 0.71),
                        "density": self.rand.uniform(0.24, 0.64),
                        "emission": self.level * self.rand.uniform(0.09, 0.32),
                        "seed": self.rand.randrange(999999),
                    },
                )
            )
        frame = self.material(mix(c.base, c.accent, 0.11), metallic=0.25)
        for i in range(c.count):
            depth = near + spacing * (i + 0.5) if side else self.rand.uniform(near, far)
            w = spacing * self.rand.uniform(0.79, 1.14)
            d = spacing * self.rand.uniform(0.8, 1.0)
            h = max(0.2, self.h * c.height * (1 + self.rand.uniform(-0.83, 1) * c.irregularity))
            x = (
                side * (width + w * 0.5 + self.rand.uniform(-0.15, 0.27) * w)
                if side
                else (i - c.count * 0.5 + 0.5) * spacing
            )
            z = -depth
            if side and abs(x) - w * 0.5 > depth * self.w / 40 + d:
                continue
            self.put(self.rand.choice(walls), (x, h / 2, z), (w, h, d))
            self.put(frame, (x, h * 0.92, z), (w * 1.035, h * 0.025, d * 1.035))
            self.put(
                self.rand.choice(walls), (x + w * 0.04, h * 1.04, z), (w * 0.72, h * 0.09, d * 0.76)
            )
            if across or depth > near + (far - near) * 0.77:
                continue
            # 轮廓线、楼层分缝、裙楼与屋顶设备用实体分层。
            for frac in (0.18, 0.43, 0.71):
                self.put(frame, (x, h * frac, z), (w * 1.017, 0.115, d * 1.017))
            inner = x - side * w * 0.5
            self.put(self.metal, (inner, h / 2, z + d * 0.45), (0.13, h, d * 0.05))
            self.put(
                self.rand.choice(walls), (inner, h * 0.069, z), (w * 0.38, h * 0.138, d * 0.96)
            )
            self.put(
                self.lamp(self.palette(i)),
                (inner - side * w * 0.195, h * 0.135, z),
                (0.05, 0.05, d * 0.98),
            )
            if depth > width * 40 / self.w * 0.85 and depth < far * 0.73 and i % 2 == 0:
                self.badge(
                    inner - side * 0.13,
                    min(h * 0.66, self.h * self.rand.uniform(0.34, 0.73)),
                    z + d * 0.325,
                    side,
                    min(h * 0.52, depth * 0.285),
                )

    def low_rise(self, c: Course, side: int, near: float, far: float, spacing: float) -> None:
        """低层建筑共享墙体、檐口和窗洞。双坡屋面用两个实体斜面相交，漫游可见。"""
        wall = self.material(c.base, roughness=0.91)
        trim = self.material(mix(c.base, c.accent, 0.25), roughness=0.72)
        tile = self.material(mix(c.base, "#10131c", 0.48), roughness=0.64)
        window = self.lamp(c.accent)
        for i in range(c.count):
            if len(self.objects) + 10 > self.capacity:
                break
            t = (i + 0.5) / c.count
            z = -(near + (far - near) * t if side else self.rand.uniform(near, far))
            w = spacing * self.rand.uniform(0.67, 0.89)
            d = spacing * self.rand.uniform(0.73, 0.88)
            h = self.h * c.height * (1 + self.rand.uniform(-0.66, 0.66) * c.irregularity)
            x = side * (self.w * c.gap + w * 0.5) if side else (i + 0.5 - c.count / 2) * spacing
            self.put(wall, (x, h * 0.5, z), (w, h, d))
            self.put(trim, (x, h * 0.07, z), (w * 1.06, h * 0.14, d * 1.05))
            self.put(trim, (x, h, z), (w * 1.08, h * 0.08, d * 1.06))
            if c.kind == "gable":
                for sign in (-1, 1):
                    self.put(
                        tile,
                        (x + sign * w * 0.29, h + w * 0.135, z),
                        (w * 0.67, w * 0.05, d * 1.11),
                    )
                    self.objects[-1]["rotation"][2] = -sign * 25
            else:
                self.put(tile, (x, h * 1.08, z), (w * 0.84, h * 0.1, d * 0.86))
            for slot in (-1, 0, 1):
                self.put(
                    window,
                    (x + slot * w * 0.27, h * 0.61, z + d * 0.5),
                    (w * 0.12, h * 0.24, d * 0.018),
                )
            for slot in (-1, 1):
                self.put(
                    window,
                    (x - (side or 1) * w * 0.5, h * 0.59, z + slot * d * 0.23),
                    (w * 0.018, h * 0.28, d * 0.18),
                )

    def line(self, c: Course, side: int, near: float, far: float) -> None:
        solid = self.material(c.base, metallic=0.22)
        accent = self.lamp(c.accent)
        base = c.height * self.h
        x = side * c.gap * self.w
        if c.kind == "span" or c.side == "cross":
            # 横梁两端延伸到取景框外，支座与分段栏杆随实际跨度缩放。
            span = self.w * near / 20 * 1.4
            z = -near
            thickness = min(base * 0.12, span * 0.015)
            self.put(solid, (0, base, z), (span, thickness, thickness * 2))
            for v in (-0.43, 0.53, 0.98):
                self.put(
                    accent if v > 0 else self.metal,
                    (0, base + v * thickness, z + thickness),
                    (span, thickness * 0.065, 0.05),
                )
            for t in (-0.4, -0.25, -0.13, 0.13, 0.25, 0.4):
                self.put(solid, (t * span, base * 0.5, z), (thickness * 0.65, base, thickness))
                self.put(
                    self.metal,
                    (t * span, base - thickness * 0.7, z),
                    (thickness * 2.2, thickness * 0.55, thickness * 1.5),
                )
            panels = self.material(
                mix(c.base, c.accent, 0.25),
                metallic=0.25,
                surface={
                    "kind": "grid",
                    "color": self.palette(0),
                    "emission": self.level,
                    "repeat": [14, 1],
                    "fill": 0.78,
                    "density": 1.0,
                },
            )
            for j in range(8):
                self.put(
                    panels,
                    ((j - 3.5) * span / 15, base + thickness * 1.17, z),
                    (span / 15.5, thickness * 1.28, thickness * 1.4),
                )
            return
        if c.kind == "terrace":
            d = max(0.05, far - near)
            w = max(0.01, min(abs(x) * 0.45, self.w * 0.17))
            z = -(near + far) * 0.5
            self.put(solid, (x, base * 0.5, z), (w, base, d))
            for level in (1.0, 1.55, 1.85):
                self.put(
                    accent if level == 1 else self.metal,
                    (x - side * w * 0.5, base * level, z),
                    (0.052, 0.048, d),
                )
            for t in range(min(24, c.count * 5)):
                self.put(
                    self.metal,
                    (x - side * w * 0.49, base * 1.42, -near - d * t / min(24, c.count * 5)),
                    (0.059, base, 0.06),
                )
            return
        for j in range(c.count):
            t = (j + 0.5) / c.count
            px = x if side else (t - 0.5) * self.w * near / 20
            z = -near - (far - near) * t
            size = base * (1 + self.rand.uniform(-0.48, 0.48) * c.irregularity)
            thick = max(0.045, size * (0.125 if c.kind == "colonnade" else 0.024))
            self.put(solid, (px, size * 0.5, z), (thick, size, thick))
            self.put(accent, (px, size, z), (thick * 2.6, thick * 0.63, thick * 2.6))

    def build(self) -> Record:
        # 多组立面会按深度生成数百个实例。为后续跨度、栏杆和灯列预留预算，避免整层消失。
        total = self.capacity
        for index, c in enumerate(self.plan.courses):
            if c.kind in {"ridge", "grove"}:
                continue
            self.capacity = total
            if c.kind in _WALLS:
                pending = 0
                for later in self.plan.courses[index + 1 :]:
                    if later.kind not in {"ridge", "grove", *_WALLS}:
                        rows = 2 if later.side == "both" else 1
                        pending += rows * (
                            24
                            if later.kind == "span" or later.side == "cross"
                            else 4 + min(24, later.count * 5)
                            if later.kind == "terrace"
                            else 2 * later.count
                        )
                self.capacity = total - min(pending, total // 2)
            near, far = sorted((20 * c.near, 20 * c.far))
            for side in {"left": [-1], "right": [1], "both": [-1, 1], "cross": [0], "back": [0]}[
                c.side
            ]:
                if c.kind in _WALLS:
                    self.facade(c, side, near, far)
                else:
                    self.line(c, side, near, far)
        self.capacity = total
        return {
            "objects": self.objects,
            "materials": self.materials,
            "meshes": [{"id": "unit.course", "type": "box"}] if self.objects else [],
        }
