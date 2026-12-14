"""自然环境建模。环绕地形、植被和岸边细部用真实的世界坐标生成，可从背面漫游。"""

from math import cos, sin, tau
from random import Random

from toolkits.studio_chat.craft_architecture import mix
from toolkits.studio_chat.craft_habitat import SetBuilder
from toolkits.studio_chat.craft_terrain import _Shape
from toolkits.studio_chat.creative_session import Record


def _ridges(b: SetBuilder) -> None:
    """用连续高度场代替离散峰顶拉伸。远近层使用不同山口方向和采样步长。"""
    rng, plan = b.rand, b.plan
    land = (
        sorted((c for c in plan.courses if c.kind == "ridge"), key=lambda c: -c.far) or plan.courses
    )
    relief = {
        "marsh": 0.064,
        "forest": 0.143,
        "alpine": 0.197,
        "open": 0.075,
        "desert": 0.129,
        "meadow": 0.112,
    }.get(plan.setting, 0.118)
    center = -20
    gap = max(15, center - b.low[2], b.high[2] - center, max(abs(b.low[0]), b.high[0]) * 0.82)
    for i in range(3):
        p = land[i % len(land)]
        radius = (gap + b.h * (4.85 - i * 1.78)) * (0.92 + 0.17 * min(1, p.far / 8))
        h = (
            relief
            * b.h
            * (20 + radius)
            / 20
            * (1 - i * 0.211)
            * (0.73 + 0.26 * min(1.58, p.height))
        )
        line = _Shape()
        ridge = mix(p.base, b.lens.horizon, 0.59 - i * 0.214)
        accent = mix(p.accent, b.lens.sun.color, 0.22)
        tone = b.material(
            mix(ridge, accent, 0.52 if plan.setting == "alpine" else 0.23),
            surface={"kind": "gradient", "color": ridge, "emission": 0.11},
            emission=0.16,
            roughness=0.98,
        )
        columns = round(119 + plan.density * 34)
        rows = max(4, min(12, b.limit // max(1, 2 * columns * (5 - i))))
        phase = rng.uniform(0, tau)
        secondary = rng.uniform(0, tau)
        frequency = 4 + min(9, p.count)
        # 对整个极坐标场取样，边缘和采样密集区共用高度函数，避免尖刺和纵向褶皱。
        for j in range(columns):
            for k in range(rows + 1):
                t = k / rows
                u = tau * ((j + 0.38 * (k % 2)) / columns - 0.5)
                a = u - 0.52 * sin(u)
                wave = a + 0.06 * sin(3 * a + 3 * t + phase) + 0.032 * cos(6 * a - 6 * t)
                radius_k = radius * (0.56 + 0.79 * t + 0.053 * sin(4 * a + secondary))
                # 山脊曲线在最高点前后连续变缓，背面随漫游视角逐渐显露。
                broad = (
                    0.89 + 0.21 * sin(4 * wave + phase) + 0.18 * cos(frequency * wave + secondary)
                )
                detail = p.irregularity * (
                    0.115 * cos(17 * wave - 2 * t) + 0.055 * sin(29 * wave + phase)
                )
                slope = sin(t * tau * 0.5) ** 1.8
                y = h * (broad + detail) * slope - 0.09
                line.point(radius_k * sin(a), y, center - radius_k * cos(a))
        for j in range(columns):
            for k in range(rows):
                a1 = (rows + 1) * j + k
                a2 = (rows + 1) * ((j + 1) % columns) + k
                if k % 2 == 0:
                    line.faces.extend([[a1, a2, a1 + 1], [a1 + 1, a2, a2 + 1]])
                else:
                    line.faces.extend([[a1, a2, a2 + 1], [a1, a2 + 1, a1 + 1]])
        b.place(tone, line.mesh(f"ridge{i}"))


def _fronds(rng: Random, slot: int, tall: bool) -> Record:
    """叶片多段弯曲，上窄下宽；穗状冠部用独立截面封顶。"""
    mesh = _Shape()
    for blade in range(14 if tall else 9):
        angle = blade * 2.4 + rng.uniform(-0.4, 0.4)
        h = rng.uniform(0.42, 1.02)
        r = rng.uniform(0.013, 0.21 if tall else 0.51)
        lean = rng.uniform(0.08, 0.87)
        width = rng.uniform(0.009, 0.025) if tall else rng.uniform(0.023, 0.06)
        heads = tall and blade % 5 == 0
        if heads:
            lean *= 0.34
            width = 0.009
        u = cos(angle)
        v = sin(angle)
        start = len(mesh.vertices)
        for j in range(4):
            t = j / 3
            x = (r + lean * t * t * 0.44) * u + 0.085 * t * t
            z = (r + lean * t * t * 0.44) * v
            y = (t - 0.04) * h
            spread = width * (1 - 0.86 * t * t)
            mesh.point(x - v * spread, y, z + u * spread)
            mesh.point(x + v * spread, y, z - u * spread)
            if j:
                a = start + (j - 1) * 2
                mesh.faces.extend([[a, a + 1, a + 2], [a + 1, a + 3, a + 2]])
        if heads:
            base = mesh.point(x, y - 0.015, z)
            top = mesh.point(x + 0.037, y + 0.172, z)
            ring = [
                mesh.point(
                    x + 0.015 + 0.022 * cos(i * tau / 5), y + 0.085, z + 0.022 * sin(i * tau / 5)
                )
                for i in range(5)
            ]
            for k, pt in enumerate(ring):
                mesh.faces.extend([[base, ring[k - 1], pt], [top, pt, ring[k - 1]]])
    return mesh.mesh(f"fronds{slot}")


def _spruce(rng: Random, slot: int) -> Record:
    """绕干生长的枝叶簇，每层按不同方位分叉。"""
    mesh = _Shape()
    drift = rng.uniform(-0.07, 0.07)
    crown = mesh.point(drift, 0.89, 0)
    roots = [
        mesh.point(0.019 * cos(i * tau / 6), -0.015, 0.019 * sin(i * tau / 6)) for i in range(6)
    ]
    for k, pt in enumerate(roots):
        mesh.faces.append([crown, roots[k - 1], pt])
    width = rng.uniform(0.119, 0.22)
    levels = 9
    for layer in range(levels):
        y = 0.13 + 0.84 * layer / levels
        reach = width * (1 - layer / levels) ** 0.74
        center = mesh.point(drift * y, y + 0.026, 0)
        peak = mesh.point(drift * y, min(1, y + 0.195), 0)
        fans = []
        for j in range(14):
            angle = layer * 2.37 + j * tau / 14
            tip = reach * (0.46 if j % 2 else rng.uniform(0.82, 1.2))
            fans.append(
                mesh.point(
                    drift * y + tip * cos(angle),
                    y + (0.045 if j % 2 else rng.uniform(-0.059, 0.019)),
                    tip * sin(angle),
                )
            )
        for k, pt in enumerate(fans):
            mesh.faces.extend([[peak, pt, fans[k - 1]], [center, fans[k - 1], pt]])
    return mesh.mesh(f"spruce{slot}")


def _stone(rng: Random, slot: int) -> Record:
    """不同风化率产生倾斜上层和不规则岩肩，避免从远近机位只看到重复尖锥。"""
    mesh = _Shape()
    ring = []
    for j in range(9):
        angle = tau * j / 9
        r = rng.uniform(0.68, 1.22)
        ring.append(
            mesh.point(cos(angle) * r, 0.053 + rng.uniform(-0.11, 0.07), sin(angle) * r * 0.79)
        )
    bottom = mesh.point(0, -0.26, 0)
    h = rng.uniform(0.32, 0.63)
    top = mesh.point(0.13, h, 0.12)
    slope = rng.uniform(-0.16, 0.16)
    shift = rng.uniform(-0.23, 0.23)
    cap = []
    for pt in ring:
        x, _, z = mesh.vertices[pt]
        t = rng.uniform(0.37, 0.83)
        cap.append(
            mesh.point(shift + t * x, h * (0.67 + slope * x + rng.uniform(-0.11, 0.14)), t * z)
        )
    for k, pt in enumerate(ring):
        mesh.faces.extend(
            [
                [top, cap[k], cap[k - 1]],
                [cap[k], pt, ring[k - 1]],
                [cap[k], ring[k - 1], cap[k - 1]],
                [bottom, ring[k - 1], pt],
            ]
        )
    return mesh.mesh(f"stone{slot}")


def _scatter(b: SetBuilder) -> None:
    rng = b.rand
    plan = b.plan
    marsh = plan.setting == "marsh"
    trees = plan.setting == "forest"
    density = plan.density
    course = next((c for c in plan.courses if c.kind == "grove"), plan.courses[0])
    green = plan.greenery or course.base
    amber = mix(b.lens.sun.color, course.accent, 0.35)
    leaf = [
        b.material(
            mix(green, amber, i * 0.106),
            roughness=0.83,
            surface={"kind": "gradient", "color": mix(green, "#0D1423", 0.56)},
        )
        for i in range(4)
    ]
    stone = [
        b.material(mix(b.lens.floorColor, course.base, 0.15 + 0.23 * i), roughness=0.95)
        for i in range(3)
    ]
    variants = [_stone(rng, i) for i in range(3)]
    for _ in range(round(18 + 24 * density)):
        depth = rng.uniform(0.63, 2.45)
        size = b.h * rng.uniform(0.011, 0.066)
        if plan.setting in {"coast", "desert", "alpine"}:
            size *= 2
        spread = 0.23 + 0.32 * rng.random() if depth < 1.42 else rng.uniform(0.08, 0.59)
        x = rng.choice((-1, 1)) * b.w * depth * spread
        z = -20 * depth
        if b.low[2] - size < z < b.high[2] + size and b.low[0] - size < x < b.high[0] + size:
            continue
        b.place(rng.choice(stone), rng.choice(variants), x, 0, z, size, rng.uniform(-180, 180))
    if plan.setting in {"desert", "coast", "open"}:
        return
    # 远景针叶只在林地及旱地生长；密度以成片生长为单位，留出中央消失点。
    if not marsh and b.lens.ground == "solid":
        groves = [p for p in plan.courses if p.kind == "grove"]
        count = round(
            (17 + 40 * density)
            if trees
            else sum(c.count * (2 if c.side == "both" else 1) for c in groves) * (1 + density)
        )
        count = min(count, int(b.limit * (0.63 if trees else 0.3) / 258))
        pines = [_spruce(rng, i) for i in range(3)]
        for i in range(count):
            clump = groves[i % len(groves)] if groves else course
            depth = rng.uniform(max(1.19, min(2.1, clump.near)), max(1.5, min(3, clump.far)))
            span = b.h * min(1.05, max(0.14, clump.height)) * (1 if trees else 0.96)
            size = span * rng.uniform(0.63, 1.28)
            spread = 0.18 + 0.178 * (i % 4) / 3 + rng.uniform(-0.08, 0.096)
            if depth < 1.46:
                spread = max(spread, 0.328)
            side = {"left": -1, "right": 1}.get(clump.side, -1 if i % 2 else 1)
            x = side * b.w * depth * spread
            z = min(-20 * depth, b.low[2] - size * 0.24)
            b.place(rng.choice(leaf[:3]), rng.choice(pines), x, 0, z, size, rng.uniform(-180, 180))
    if plan.setting == "alpine":
        return
    blades = [_fronds(rng, i, marsh) for i in range(3)]
    count = round((70 + 136 * density) * (1 if marsh else 1.36))
    # 边缘近景、两侧散丛、远岸采用三种独立的深度分布，避开主体实际包围盒。
    for i in range(count):
        if i % 3 == 0:
            depth = rng.uniform(0.46, 0.94)
            lateral = rng.uniform(0.332, 0.54)
        elif i % 3 == 1:
            depth = rng.uniform(0.98, 1.5)
            lateral = rng.uniform(0.242, 0.52)
        else:
            depth = rng.uniform(1.56, 2.21)
            lateral = rng.uniform(0, 0.531)
        x = (-1 if i % 2 else 1) * depth * lateral * b.w
        z = -20 * depth
        height = b.h * rng.uniform(0.093, 0.356) if marsh else b.h * rng.uniform(0.022, 0.097)
        if (
            b.low[2] - height * 0.55 < z < b.high[2] + height * 0.55
            and b.low[0] - height * 0.48 < x < b.high[0] + height * 0.48
        ):
            continue
        b.place(rng.choice(leaf), rng.choice(blades), x, 0, z, height, rng.uniform(-180, 180))


def _shelf(b: SetBuilder, slot: int, flat: bool) -> Record:
    """多层礁岩剖面。承载主体时保留完整平顶，其他离岸礁体保留侵蚀缝和孤峰。"""
    mesh = _Shape()
    rng = b.rand
    n = 32 if flat else 19
    phase = rng.uniform(0, tau)
    for i in range(n):
        a = tau * i / n
        cut = 0.097 * sin(5 * a + phase) + 0.05 * sin(11 * a) + rng.uniform(-0.052, 0.052)
        height = 1 if flat else 0.68 + 0.2 * sin(a + phase) + rng.uniform(-0.16, 0.16)
        for k, (r, y) in enumerate(
            ((1.28, -0.32), (1.17, 0.13), (1, 0.76), (0.936, 0.93), (0.79, 1))
        ):
            distance = r + cut + rng.uniform(-0.037, 0.037)
            if flat and k == 4:
                distance = 0.835 + 0.25 * cut
            level = y * height if k == 4 else y * height + rng.uniform(-0.047, 0.047)
            mesh.point(cos(a) * distance, level, sin(a) * distance)
    top = mesh.point(0, 1 if flat else 0.73, 0)
    foot = mesh.point(0, -0.36, 0)
    for i in range(n):
        start = i * 5
        end = (i + 1) % n * 5
        for k in range(4):
            a0 = start + k
            a1 = end + k
            mesh.faces.extend([[a0, a0 + 1, a1], [a1, a0 + 1, a1 + 1]])
        mesh.faces.extend([[start + 4, top, end + 4], [start, end, foot]])
    return mesh.mesh(f"reef{slot}")


def _coast(b: SetBuilder) -> None:
    """陆上视点的海面低于台基。水上视点保持原水位。两种情况都留出可见的海平线。"""
    rng = b.rand
    reefs = (
        sorted((p for p in b.plan.courses if p.kind == "ridge"), key=lambda p: p.far)
        or b.plan.courses
    )
    sea_lens = b.lens
    solid = sea_lens.ground == "solid"
    depth = b.h * (0.085 + 0.085 * reefs[0].irregularity) if solid else 0.0
    if solid:
        # 镜头的 solid 描述主体支撑面，不能据此把整个海域铺成一块平板。
        b.sea = {
            "level": -depth,
            "color": mix(sea_lens.floorColor, mix(sea_lens.sky, "#032539", 0.65), 0.62),
            "wave": sea_lens.wave or (0.41 + 0.51 * reefs[0].irregularity),
            "reflectivity": sea_lens.reflection or 0.78,
        }
    cover = b.plan.greenery or reefs[0].accent
    materials = [
        b.material(
            mix(layer.base, cover, 0.19),
            roughness=0.91,
            surface={"kind": "gradient", "color": mix(layer.base, "#06182A", 0.64)},
        )
        for layer in reefs
    ]

    def place(
        m: str, shape: Record, x: float, z: float, w: float, h: float, d: float, rotation: float = 0
    ) -> None:
        count = len(b.objects)
        b.place(m, shape, x, -depth, z, angle=rotation)
        if len(b.objects) > count:
            b.objects[-1]["position"] = [x, -depth, z]
            b.objects[-1]["scale"] = [w, h, d]

    if solid:
        if b.limit < 320 or b.slots < 2:
            raise ValueError("没有足够空间生成主体下方的海岸台基")
        # 包围盒对角线与顶面最小半径限定支撑面，确保所有底脚都接触同一高度。
        x, z = ((b.low[i] + b.high[i]) / 2 for i in (0, 2))
        w, d = (max(b.h * 0.106, 0.93 * (b.high[i] - b.low[i])) for i in (0, 2))
        place(materials[0], _shelf(b, 0, True), x, z, w, depth, d)
    shapes = [_shelf(b, i + 1, False) for i in range(4)]
    for i, course in enumerate(reefs):
        # 绕开正前方的海上远景，不延用内陆山谷的围合剖面。
        signs = {"left": [-1], "right": [1]}.get(course.side, [-1, 1])
        for sign in signs:
            count = min(course.count, 9)
            for j in range(count):
                t = (j + rng.random()) / count
                far = min(8, max(1.8, course.far))
                near = min(far, max(1.45, course.near))
                f = near + (far - near) * t
                x = (
                    sign
                    * b.w
                    * f
                    * (rng.uniform(0.31, 0.535) if i < 2 else rng.uniform(0.18, 0.49))
                )
                z = -20 * f
                h = b.h * min(0.58, course.height) * rng.uniform(0.36, 1.21)
                w = b.w * f * rng.uniform(0.052, 0.128)
                place(
                    materials[i],
                    rng.choice(shapes),
                    x,
                    z,
                    w,
                    h,
                    rng.uniform(0.38, 0.86) * w,
                    rng.uniform(-38, 38),
                )
    for _ in range(round(9 + 26 * b.plan.density)):
        f = rng.uniform(0.63, 2.25)
        x = rng.choice((-1, 1)) * b.w * f * rng.uniform(0.18, 0.56)
        z = -20 * f
        size = b.h * rng.uniform(0.016, 0.087)
        if b.low[2] - size < z < b.high[2] + size and b.low[0] - size < x < b.high[0] + size:
            continue
        place(
            rng.choice(materials),
            rng.choice(shapes),
            x,
            z,
            size,
            0.53 * size,
            size * 0.77,
            rng.uniform(-180, 180),
        )


def landscape(b: SetBuilder) -> None:
    """按空间类型配置远景和近物。场地空旷时仅保留浅层起伏与地表细节。"""
    if b.plan.setting == "coast":
        _coast(b)
        return
    _ridges(b)
    _scatter(b)
