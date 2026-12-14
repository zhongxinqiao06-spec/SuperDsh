"""按建筑尺度重排连续街区，以地面、沿街面、街道设施和远景划分几何预算。"""

from math import atan2, degrees
from statistics import median

from toolkits.studio_chat.craft_architecture import Structures, mix
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Course, Layout
from toolkits.studio_chat.creative_session import Record


def neighborhoods(lens: Lens, layout: Layout) -> Layout:
    """把模型给出的街道宽度统一到同一条岸线，避免建筑、步道、灯柱悬空错层。"""
    old = layout.setting == "heritage"
    walls = {"facade", "gable", "masonry"}
    gaps = [r.gap for r in layout.courses if r.kind in walls and r.side not in {"back", "cross"}]
    if not gaps:
        return layout
    front = min(0.48, max(0.18, median(gaps)))
    border = max(0.12, front - min(front * 0.26, 0.11))
    groups = []
    # 水道的步道不能在第一排建筑中途消失，最后一段延续至最后一栋临水建筑。
    shore_end = max(
        c.far for c in layout.courses if c.kind in walls and c.side not in {"back", "cross"}
    )
    for c in layout.courses:
        changes: Record = {}
        if c.kind in walls:
            if c.side not in {"back", "cross"}:
                changes.update(gap=front + max(-0.025, min(0.04, (c.gap - front) * 0.28)))
            if old:
                changes.update(
                    kind="gable" if c.kind == "facade" else c.kind,
                    height=min(c.height, 0.23 + 0.18 * c.irregularity),
                )
        elif c.kind == "terrace":
            changes.update(gap=border + (front - border) / 2, height=min(0.06, c.height))
            if lens.ground == "water" and c.side in {"left", "right", "both"}:
                changes["far"] = max(c.far, shore_end)
        elif c.kind in {"beacons", "colonnade"} and c.side not in {"cross", "back"}:
            changes.update(gap=border + 0.015, height=min(c.height, 0.16))
        elif c.kind == "span":
            # 跨街构件在主物后方留出深度，不能从主体内部穿过。
            changes.update(near=max(c.near, 1.38), far=max(c.far, 1.38))
            if lens.ground == "water" and c.side == "cross":
                changes["height"] = min(c.height, (lens.groundY - lens.horizonY) / 700 * 0.76)
        groups.append(c.model_copy(update=changes))
    if lens.ground == "water" and not any(c.kind == "terrace" for c in groups):
        seen: set[int] = set()
        for c in layout.courses:
            if c.kind in walls and c.side in {"left", "right", "both"}:
                for sign, bank in ((-1, "left"), (1, "right")):
                    if c.side in {bank, "both"} and sign not in seen:
                        groups.append(
                            c.model_copy(
                                update={
                                    "kind": "terrace",
                                    "side": bank,
                                    "gap": (front + border) / 2,
                                    "height": min(0.03, c.height * 0.14),
                                    "far": shore_end,
                                }
                            )
                        )
                        seen.add(sign)
    if layout.setting == "urban" and not any(c.side == "back" and c.kind in walls for c in groups):
        # 延续实际临街立面的远端高度与色谱，空气透视由同一雾场计算。
        sources = [c for c in groups if c.kind in walls]
        far = min(13.0, max(2.6, max(c.far for c in sources)))
        groups.append(
            sources[0].model_copy(
                update={
                    "side": "back",
                    "near": far,
                    "far": far + 0.7,
                    "gap": 0,
                    "count": min(16, max(5, sum(c.count for c in sources))),
                    "height": median(c.height for c in sources) * 0.72,
                    "irregularity": max(c.irregularity for c in sources),
                }
            )
        )
    return layout.model_copy(update={"courses": groups})


class District(Structures):
    """先保留全部街区体量和横向连通，再按视角距离为建筑补细节。"""

    def __init__(self, lens: Lens, layout: Layout, capacity: int, material_cap: int) -> None:
        super().__init__(lens, layout, capacity, material_cap)
        self.lens = lens

    def build(self) -> Record:
        self.blocks: list[tuple[float, Course, int, float, float, float, float, float]] = []
        self.trim: list[tuple[Course, int, float, float]] = []
        total = self.capacity
        # 实体先占位，附件以可见性和距离排序，两侧同权分配余量。
        for c in self.plan.courses:
            near, far = sorted((20 * c.near, 20 * c.far))
            for side in {"both": [-1, 1], "left": [-1], "right": [1], "back": [0], "cross": [0]}[
                c.side
            ]:
                if c.kind in {"ridge", "grove"}:
                    continue
                if c.kind not in {"facade", "gable", "masonry"}:
                    self.trim.append((c, side, near, far))
                    continue
                across = side == 0
                step = max(0.03 * self.w, (near * self.w / 20 if across else far - near) / c.count)
                for i in range(c.count):
                    depth = self.rand.uniform(near, far) if across else near + step * (i + 0.5)
                    # 近处增加可见楼宇数量，远处合并尺度，避免屏幕边缘被单一平墙占满。
                    local_step = step
                    if not across and c.kind == "facade" and c.count > 1:
                        start = i / c.count
                        end = (i + 1) / c.count
                        first = start * (0.48 + 0.52 * start)
                        last = end * (0.48 + 0.52 * end)
                        local_step = (last - first) * step * c.count
                        depth = near + (first + last) * step * c.count / 2
                    w = min(local_step * self.rand.uniform(0.71, 1.09), self.w * 0.32)
                    d = local_step * self.rand.uniform(0.78, 0.96)
                    pivot = c.gap * self.w + self.rand.uniform(-0.09, 0.14) * w
                    x = (i + 0.5 - c.count / 2) * step if across else side * (pivot + w / 2)
                    if not across and pivot > self.w * (depth + d / 2) / 40:
                        continue
                    h = max(
                        0.2,
                        self.h * c.height * (1 + c.irregularity * self.rand.uniform(-0.72, 0.76)),
                    )
                    self.blocks.append((depth, c, side, x, h, -depth, w, d))
        self.blocks.sort(key=lambda r: r[0])
        low = self.plan.setting == "heritage"
        quota = max(
            1, min(len(self.blocks), int(total * (0.65 if low else 0.5)) // (10 if low else 3))
        )
        self.blocks = self.blocks[:quota]
        for index, (_, course, s, x, h, z, w, d) in enumerate(self.blocks):
            if course.kind == "facade":
                self._tower(index, course, x, h, z, w, d)
            else:
                self._house(course, s, x, h, z, w, d)
        nleft = max(0, total - len(self.objects))
        self.capacity = len(self.objects) + int(nleft * (0.67 if low else 0.51))
        for r, s, a, b in sorted(
            self.trim, key=lambda q: {"span": 0, "terrace": 1}.get(q[0].kind, 2)
        ):
            if r.kind == "terrace":
                self._promenade(r, s, a, b)
            elif r.kind == "span" and low:
                self._arc(r, a)
            else:
                self.line(r, s, a, b)
                if r.kind == "span" and not s:
                    self._truss(r, a)
        self.capacity = total
        for index, (_, course, s, x, h, z, w, d) in enumerate(self.blocks):
            if not s or len(self.objects) >= total:
                continue
            inner = x - s * w * 0.5
            if course.kind == "facade":
                self._shop(index, course, s, inner, h, z, w, d)
            else:
                self._balcony(course, s, inner, h, z, w, d)
        return {
            "objects": self.objects,
            "materials": self.materials,
            "meshes": [{"id": "unit.course", "type": "box"}] if self.objects else [],
        }

    def _truss(self, course: Course, depth: float) -> None:
        """在实际桥面和两主墩下设置连续受力弦杆。全跨预算不足时保留普通平桥。"""
        span = self.w * depth / 20 * 1.4
        level = self.h * course.height
        width = span * 0.26
        height = min(level * 0.32, width * 0.043)
        thick = min(level * 0.12, span * 0.015)
        if len(self.objects) + 16 > self.capacity or height < 0.02:
            return
        beam = self.material(mix(course.base, course.accent, 0.19), metallic=0.56)
        y = level - thick * 0.45
        z = -depth + thick * 0.34
        self.put(beam, (0, y - height, z), (width, height * 0.16, height * 0.26))
        step = width / 14
        for i in range(14):
            self.put(
                beam,
                ((i - 6.5) * step, y - height / 2, z),
                ((step * step + height * height) ** 0.5, height * 0.11, height * 0.18),
            )
            self.objects[-1]["rotation"][2] = degrees(atan2(height, step)) * (-1 if i % 2 else 1)
        self.put(
            self.lamp(course.accent),
            (0, y - height * 0.98, z + height * 0.13),
            (width, height * 0.025, height * 0.022),
        )

    def _tower(
        self, index: int, c: Course, x: float, h: float, z: float, w: float, d: float
    ) -> None:
        # 不同朝向及楼层共享同一组材质，每个塔楼体量与窗墙比独立变化。
        kind = index % 5
        accent = mix(mix(c.accent, self.palette(kind), 0.49), self.lens.sun.color, 0.30)
        wall = self.material(
            mix(c.base, c.accent, 0.015 * (kind + 1)),
            emission=0.1,
            metallic=0.38,
            roughness=0.44,
            surface={
                "kind": "grid",
                "color": accent,
                "repeat": [8 + kind * 2, 26 + kind * 7],
                "seed": (self.plan.seed + kind * 103) % 1000000,
                "density": 0.38 - kind * 0.041,
                "fill": 0.55 + kind * 0.074,
                "emission": self.level * (0.078 + kind * 0.023),
            },
        )
        self.put(wall, (x, h * 0.5, z), (w, h, d))
        self.put(self.metal, (x, h * 0.90, z), (w * 1.015, h * 0.012, d * 1.012))
        ratio = self.rand.uniform(0.06, 0.27)
        self.put(wall, (x + w * 0.06, h * (1 + ratio / 2), z), (w * 0.70, ratio * h, d * 0.84))
        if index % 3 == 0:
            self.put(self.metal, (x, h * (1.12 + ratio), z), (w * 0.025, h * 0.25, d * 0.026))
            self.put(
                self.lamp(c.accent), (x, h * (1.25 + ratio), z), (w * 0.065, h * 0.01, d * 0.055)
            )

    def _shop(
        self, i: int, c: Course, s: int, x: float, h: float, z: float, w: float, d: float
    ) -> None:
        foot = min(h * 0.32, self.h * (0.092 + 0.019 * (i % 4)))
        panel = self.material(
            mix(c.base, c.accent, 0.08),
            metallic=0.22,
            roughness=0.4,
            surface={
                "kind": "grid",
                "color": self.palette(i % 3),
                "repeat": [8, 2],
                "density": 0.82,
                "fill": 0.74,
                "emission": self.level * 0.28,
            },
        )
        edge = self.lamp(self.palette(i))
        self.put(panel, (x, foot / 2, z), (0.16 * w, foot, d * 0.98))
        self.put(self.metal, (x, foot, z), (0.20 * w, foot * 0.09, d))
        self.put(edge, (x - 0.10 * s * w, foot, z), (0.015 * w, foot * 0.024, d))
        if self.signs < len(self.plan.lettering) and -z < self.w * 3.5:
            self._placard(x, foot, h, z, d, s)
        stride = self.rand.uniform(0.115, 0.256)
        for ratio in (stride * step for step in range(1, 5)):
            if ratio > 0.87:
                break
            self.put(
                self.metal, (x + s * w * 0.49, h * ratio, z), (1.024 * w, h * 0.006, d * 1.012)
            )
        for at in (-0.46, 0.46):
            self.put(self.metal, (x, h * 0.5, z + at * d), (0.021 * w, h, 0.048 * d))
            if i % 2:
                self.put(
                    edge,
                    (x - s * w * 0.011, h * 0.66, z + at * d),
                    (0.004 * w, h * 0.26, 0.014 * d),
                )
        # 人行尺度橱窗和不连续门廊。
        for v in (-0.36, -0.08, 0.18, 0.4):
            self.put(
                self.metal, (x - s * 0.09 * w, foot / 2, z + d * v), (0.034 * w, foot, 0.024 * d)
            )

    def _placard(self, x: float, foot: float, h: float, z: float, d: float, s: int) -> None:
        """按墙面至主体投影的可用宽度分配招牌。共用固定桁架，无可用位置就不放。"""
        if len(self.objects) + 4 > self.capacity or len(self.materials) >= self.material_cap:
            return
        text = self.plan.lettering[self.signs]
        vertical = not text.isascii() and len(text) <= 8
        # 选择画幅内沿墙可挂的位置，距离变化与主投影共用焦距。
        depth = max(-z - 0.31 * d, abs(x) * 40 / self.w * 1.04)
        if depth > -z + 0.39 * d:
            return
        px = self.pixel * depth / 20
        limit = self.lens.rect[2] - 600 if s > 0 else 600 - self.lens.rect[0]
        free = abs(x) - px * (max(80, limit) + 14)
        if free < px * 18:
            return
        aspect = max(1.68, len(text) * (0.97 if vertical else 0.53))
        length = min(h * 0.5, self.h * 0.46, px * self.rand.uniform(131, 215))
        w = min(
            length / aspect if vertical else length, free * 0.88, px * (62 if vertical else 152)
        )
        height = w * aspect if vertical else w / aspect
        if min(w, height) < px * 11:
            return
        y = min(h * 0.8, foot + height * 0.6 + h * self.rand.uniform(0.01, 0.16))
        y = min(h - 0.52 * height, y)
        wall = x - s * w * 0.58
        color = self.palette(self.signs)
        badge = self.material(
            mix("#08091A", color, 0.079),
            emission=0.08,
            surface={
                "kind": "label",
                "color": color,
                "text": text,
                "emission": min(8.0, self.level * 0.88),
            },
        )
        self.signs += 1
        thickness = max(0.022, min(0.19, w * 0.096))
        self.put(badge, (wall, y, -depth), (w, height, thickness))
        self.put(
            self.metal,
            (wall, y, -depth - thickness * 0.75),
            (w * 1.05, height * 1.025, thickness * 0.61),
        )
        for shift in (-0.32, 0.32):
            self.put(
                self.metal,
                (x - s * 0.21 * w, y + shift * height, -depth - thickness * 0.7),
                (0.57 * w, thickness * 0.55, thickness * 0.64),
            )
        if len(self.lights) < 8 and self.level:
            self.lights.append(
                {
                    "position": [wall, y, -depth + thickness],
                    "color": color,
                    "radius": max(0.4, height, w) * 1.14,
                    "intensity": min(16.0, self.level * 1.16),
                }
            )

    def _house(self, c: Course, s: int, x: float, h: float, z: float, w: float, d: float) -> None:
        wall = self.material(
            mix(c.base, c.accent, 0.08),
            roughness=0.83,
            surface={
                "kind": "grid",
                "color": c.accent,
                "emission": self.level * 0.55,
                "repeat": [4, 2],
                "density": 0.75,
                "fill": 0.52,
            },
        )
        tile = self.material(
            mix(c.base, "#0c1421", 0.58),
            roughness=0.64,
            surface={"kind": "stripes", "color": c.base, "repeat": [18, 12], "fill": 0.23},
        )
        self.put(wall, (x, h / 2, z), (w, h, d))
        for t in (-1, 1):
            if len(self.objects) >= self.capacity:
                break
            self.put(tile, (x + t * w * 0.26, h + w * 0.115, z), (w * 0.65, w * 0.045, d * 1.12))
            self.objects[-1]["rotation"][2] = -t * 24
            self.put(self.metal, (x, h * 0.5, z + t * d * 0.47), (w * 1.03, h, d * 0.038))
        for y in (0.04, 0.5, 0.96):
            self.put(tile, (x, h * y, z), (w * 1.06, h * 0.052, d * 1.04))
        self.put(self.metal, (x, h + w * 0.25, z), (0.064 * w, 0.06 * w, d * 1.19))

    def _balcony(self, c: Course, s: int, x: float, h: float, z: float, w: float, d: float) -> None:
        lamp = self.lamp(c.accent)
        self.put(self.metal, (x, h * 0.56, z), (0.33 * w, 0.036 * h, d))
        for t in (-0.37, 0.37):
            self.put(
                self.metal, (x - s * 0.13 * w, h * 0.29, z + t * d), (w * 0.04, h * 0.58, d * 0.04)
            )
            self.put(
                lamp, (x - s * 0.135 * w, h * 0.44, z + t * d), (w * 0.076, h * 0.13, d * 0.075)
            )

    def _promenade(self, c: Course, s: int, a: float, b: float) -> None:
        surface = self.material(
            c.base,
            roughness=0.68,
            surface={
                "kind": "grain",
                "color": mix(c.base, c.accent, 0.14),
                "repeat": [68, 24],
                "seed": self.plan.seed,
            },
        )
        x = s * c.gap * self.w
        w = max(0.035 * self.w, abs(x) * 0.34)
        h = c.height * self.h
        length = max(0.2, b - a)
        self.put(surface, (x, h * 0.5, -(a + b) / 2), (w, h, length))
        edge = x - s * w / 2
        height = max(0.08, self.h * 0.031)
        for factor in (0.0, 0.4, 1.0):
            self.put(
                self.metal if factor else self.lamp(c.accent),
                (edge, h + height * factor, -(a + b) / 2),
                (height * 0.065, height * 0.052, length),
            )
        count = min(19, max(6, c.count * 2))
        for i in range(count + 1):
            # 步道向远方延伸，远端栏杆简化，保留近景防撞墩、低位标灯及其光域。
            t = i / count
            z = -a - length * t * (0.2 + 0.8 * t)
            self.put(
                self.metal,
                (edge, h + height / 2, z),
                (height * 0.067, height, height * 0.067),
            )
            if (
                not s
                or self.lens.ground != "water"
                or i % 2
                or len(self.objects) + 3 > self.capacity
            ):
                continue
            tone = self.palette(i // 2 + (s > 0))
            arm = height * 0.53
            self.put(
                self.metal, (edge - s * arm * 0.5, h * 0.49, z), (arm, h * 0.98, height * 0.37)
            )
            self.put(
                self.metal, (edge - s * arm, h * 0.5, z), (height * 0.32, h * 1.32, height * 0.34)
            )
            self.put(
                self.lamp(tone),
                (edge - s * arm, h * 1.16, z),
                (height * 0.17, height * 0.14, height * 0.17),
            )
            if (
                self.level
                and len(self.lights) < 4
                and 0.92 * abs(edge) * 40 / self.w < -z < 2.4 * self.w
            ):
                self.lights.append(
                    {
                        "position": [edge - s * (arm + height * 0.12), h * 1.16, z],
                        "color": tone,
                        "radius": max(height * 5.2, abs(edge) * 0.83),
                        "intensity": min(13, self.level * 2.14),
                    }
                )

    def _arc(self, c: Course, distance: float) -> None:
        """石拱步桥的坡面沿抛物线切线拼接，桥拱下留出航道。"""
        stone = self.material(c.base, roughness=0.82)
        span = min(self.w * 1.15, distance * self.w / 20)
        rise = min(self.h * c.height, span * 0.23)
        for i in range(-8, 9):
            if len(self.objects) + 3 > self.capacity:
                break
            t = i / 8.5
            self.put(
                stone,
                (t * span / 2, rise * (1 - t * t), -distance),
                (span / 15, rise * 0.21, span * 0.09),
            )
            self.objects[-1]["rotation"][2] = degrees(atan2(-4 * t * rise, span))
            self.put(
                stone,
                (t * span / 2, rise * (1.16 - t * t), -distance + span * 0.042),
                (span * 0.011, rise * 0.32, span * 0.009),
            )
            self.put(
                self.lamp(c.accent),
                (t * span / 2, rise * (1.33 - t * t), -distance + span * 0.042),
                (span * 0.02, rise * 0.05, span * 0.013),
            )
