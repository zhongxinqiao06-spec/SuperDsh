"""有围护、侧窗、顶光和靠墙家具的封闭内景。所有构件随空间尺寸变化。"""

from toolkits.studio_chat.craft_architecture import mix
from toolkits.studio_chat.craft_habitat import SetBuilder


def interior(b: SetBuilder) -> None:
    """先保证主体和镜头均在围护范围内，再分配侧窗、展示和陈列空间。"""
    plan = b.plan
    gallery = plan.style == "gallery"
    workshop = plan.style == "workshop"
    w = max(0.57 * b.w, max(abs(b.low[0]), abs(b.high[0])) + 0.21 * b.w)
    h = max(b.h * 0.94, b.high[1] + 0.19 * b.h, b.lens.world()["camera"]["eye"][1] + 0.32 * b.h)
    back = min(-29, b.low[2] - b.h * 0.49)
    front = max(7, b.high[2] + 3)
    length = front - back
    size = b.h
    trim = 0.011 * size
    cold = mix(b.lens.horizon, b.lens.sun.color, 0.34)
    warm = mix(plan.palette[0], b.lens.sun.color, 0.47)
    source = plan.courses[0]
    wood = mix(b.lens.floorColor, source.base, 0.52)
    pale = mix(source.base, b.lens.horizon, 0.23 if gallery else 0.11)
    wall = b.material(pale, surface={"kind": "gradient", "color": mix(wood, "#07091B", 0.54)})
    timber = b.material(
        mix(wood, "#120F1A", 0.48),
        roughness=0.49,
        surface={
            "kind": "grain",
            "color": mix(wood, warm, 0.23),
            "repeat": [12, 74],
            "seed": plan.seed,
        },
    )
    rim = b.material(mix(wood, warm, 0.44), metallic=0.47, roughness=0.36)
    glass = b.material(
        cold,
        emission=1.4,
        gain=1.64,
        surface={"kind": "gradient", "color": mix(cold, source.accent, 0.45), "emission": 0.68},
    )
    glow = b.material(warm, emission=1.4 + min(1.6, plan.lampPower / 3), gain=1.58)
    b.box(wall, 0, h / 2, back, w * 2, h, trim)
    b.box(wall, 0, h / 2, front, w * 2, h, trim)
    b.box(wall, 0, h, back + length / 2, w * 2, trim, length)
    for side in [-1, 1]:
        b.box(wall, side * w, h / 2, back + length / 2, trim, h, length)
        b.box(timber, side * (w - trim), h * 0.097, back + length / 2, trim, h * 0.194, length)
        b.box(rim, side * (w - trim * 1.1), h * 0.194, back + length / 2, trim * 1.5, trim, length)
    for y in (0.025, 0.236, 0.877, 0.97):
        b.box(timber, 0, y * h, back + trim, 2 * w, trim * 1.33, trim)
        b.box(rim, 0, y * h, back + trim * 1.65, 2 * w, trim * 0.46, trim * 0.4)
    for k in range(-4, 5):
        b.box(timber, k * 0.239 * w, h * 0.55, back + trim, trim * 0.78, 0.62 * h, trim)
    # 主光同侧安排有深窗台、窗棂和顶楣的窗带。窗外亮面不要抢占主体投影。
    sun = 1 if b.lens.sun.direction[0] > 0 else -1
    for k in range(3):
        x = sun * 0.097 * w * (6 + k)
        start = back + trim * 1.9
        b.box(glass, x, 0.557 * h, start, 0.09 * w, 0.547 * h, trim)
        for shift in (-0.048, 0.048):
            b.box(timber, x + w * shift, h * 0.557, start + trim * 0.8, trim, 0.568 * h, trim)
        for y in (0.283, 0.455, 0.647, 0.83):
            b.box(timber, x, h * y, start + trim, 0.103 * w, trim * 0.66, trim)
    b.box(rim, sun * 0.68 * w, 0.275 * h, back + trim * 3, w * 0.34, trim, trim * 5)
    b.lights.append(
        {
            "position": [sun * 0.66 * w, h * 0.55, back + trim * 8],
            "color": cold,
            "radius": w,
            "intensity": 3.2,
        }
    )
    # 真实靠墙搁架，摆放的书脊、抽屉或展框只出现在各自的隔间中。
    muted = [b.material(mix(wood, color, 0.44)) for color in plan.palette]
    for col in range(3):
        x = -sun * w * (0.469 + col * 0.177)
        z = back + size * 0.052
        if gallery:
            b.box(timber, x, 0.54 * h, z, 0.15 * w, 0.26 * h, trim * 2)
            b.box(muted[col % len(muted)], x, 0.54 * h, z + trim, 0.132 * w, 0.24 * h, trim)
            b.box(rim, x, 0.387 * h, z, 0.068 * w, 0.017 * h, trim)
            continue
        for side in (-1, 1):
            b.box(timber, x + side * w * 0.084, 0.368 * h, z, trim, 0.736 * h, 0.103 * size)
        for row in range(5):
            y = (0.072 + 0.16 * row) * h
            b.box(timber, x, y, z, 0.178 * w, trim, 0.103 * size)
            if row == 4:
                continue
            n = b.rand.randint(2, 4) if workshop else b.rand.randint(4, 8)
            for j in range(n):
                if b.rand.random() > 0.62 + 0.37 * plan.density:
                    continue
                height = h * b.rand.uniform(0.069, 0.14)
                span = 0.147 * w / n
                dx = (j - (n - 1) / 2) * span
                b.box(
                    b.rand.choice(muted),
                    x + dx,
                    y + 0.5 * (trim + height),
                    z + trim,
                    span * 0.9,
                    height,
                    0.071 * size,
                )
                if j % 2 == 0:
                    b.box(
                        rim,
                        x + dx,
                        y + height * 0.73,
                        z + trim + 0.036 * size,
                        span * 0.76,
                        0.005 * h,
                        trim * 0.18,
                    )
    for k in range(5):
        z = back + length * (0.12 + 0.18 * k)
        b.box(timber, 0, h - trim, z, 2 * w, trim * 2, trim * 3)
        for side in (-1, 1):
            b.box(timber, side * (w - trim * 2), h / 2, z, trim * 2, h, trim * 3)
        if k < 2:
            b.box(glow, 0, h - trim * 2, z, w * 0.9, trim * 0.6, trim * 2.5)
    for side in (-1, 1):
        x = side * w * 0.686
        z = back + length * 0.17
        drop = max(trim * 2, h * 0.17)
        b.box(b.metal, x, h - drop * 0.5, z, trim * 0.28, drop, trim * 0.28)
        b.box(rim, x, h - drop, z, trim * 8, trim * 3, trim * 8)
        b.box(glow, x, h - drop - trim * 1.74, z, trim * 6, trim * 0.69, trim * 6)
        b.lights.append(
            {
                "position": [x, h - drop - trim * 3, z],
                "color": warm,
                "radius": size,
                "intensity": 1.75 + plan.lampPower * 0.4,
            }
        )
    # 顶面会遮断场景主光，使用在围护结构内的反射补光照亮主体前部。
    center = [0.5 * (a + c) for a, c in zip(b.low, b.high, strict=True)]
    center[0] += sun * 0.27 * w
    center[1] = min(center[1] + 0.25 * size, 0.89 * h)
    center[2] += 0.32 * size
    b.lights.append(
        {"position": center, "color": b.lens.sun.color, "radius": size * 1.13, "intensity": 1.86}
    )
    if b.lens.ground == "solid":
        _floor(b, w, back, front, wood, warm)


def _floor(b: SetBuilder, w: float, back: float, front: float, wood: str, warm: str) -> None:
    """房间内加入带自然木纹的通长板条，实体地板在标高零处与主体接触。"""
    n = min(41, b.capacity - len(b.objects), b.limit // 12)
    if n < 21 or b.material_cap - len(b.materials) < 4:
        return
    finishes = []
    for i in range(4):
        color = mix(b.lens.floorColor, wood, 0.13 + i * 0.09)
        finishes.append(
            b.material(
                color,
                roughness=0.45 + 0.04 * i,
                surface={
                    "kind": "grain",
                    "seed": (b.plan.seed + i) % 1000000,
                    "color": mix(color, warm, 0.09 + i * 0.035),
                    "repeat": [24, 11],
                },
            )
        )
    length = front - back
    span = 2 * w / n
    # 原底板微沉，拼缝显露底色且不会与新表面争夺深度。
    b.objects[0]["position"][1] -= 0.023
    for i in range(n):
        b.box(
            b.rand.choice(finishes),
            -w + (i + 0.5) * span,
            -0.014,
            back + length / 2,
            span * 0.982,
            0.028,
            length,
        )
