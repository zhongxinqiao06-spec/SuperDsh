"""原生可编辑图文页。人物姿态、场景、道具及阅读方向由方案指定，形状与文字分层。"""

import random
from typing import cast

from pptx.dml.color import RGBColor
from pptx.slide import Slide

from app.infrastructure.errors import DomainError
from toolkits.office.contracts import color, record, sequence
from toolkits.office.presentation_drawing import Region, textbox
from toolkits.office.story_actor import actor, motif
from toolkits.office.story_drawing import Pen, mix

# 天幕、远景、地面、暖高光。所有颜色在同一页内派生，便于用少量决策统一一组幻灯片。
THEMES = {
    "space": ("111B37", "264565", "39657A", "FFD897"),
    "dusk": ("332748", "9F5969", "774A66", "FFC585"),
    "garden": ("102E37", "286066", "3B8870", "FED689"),
    "desert": ("442B42", "BC715E", "DF9957", "FFE1A5"),
    "coast": ("102F4B", "27608A", "39A3A4", "FFDF9C"),
    "city": ("202A42", "395877", "577A94", "FFCB8D"),
    "mountain": ("192640", "426184", "679FA3", "FFE4A8"),
    "paper": ("F7F0DB", "C5CEBD", "8DB19B", "B54C39"),
}


def _choice(value: object, choices: set[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise DomainError(422, "插画的场景、道具、朝向或人物姿态不受支持，请按技能说明修改")
    return value


def _tint(value: object, default: str) -> str:
    return color(value.removeprefix("#") if isinstance(value, str) else value, default)


def art_plan(value: object) -> dict:
    """只接收有限参数，禁止外部路径、脚本和嵌入对象。"""
    spec = record(value, "插画", {"setting", "side", "actor", "motif"})
    result: dict = {
        "setting": _choice(spec.get("setting", "paper"), set(THEMES)),
        "side": _choice(spec.get("side", "right"), {"left", "right"}),
        "motif": _choice(
            spec.get("motif", "none"), {"flower", "tree", "fox", "house", "book", "moon", "none"}
        ),
    }
    if spec.get("actor") is not None:
        person = record(
            spec["actor"], "人物", {"age", "coat", "scarf", "hair", "pose", "face", "skin"}
        )
        result["actor"] = {
            "age": _choice(person.get("age", "adult"), {"child", "adult"}),
            "face": _choice(person.get("face", "right"), {"left", "right"}),
            "pose": _choice(person.get("pose", "stand"), {"stand", "walk", "reach", "sit"}),
            "coat": _tint(person.get("coat"), "387788"),
            "scarf": _tint(person.get("scarf"), "E18940"),
            "hair": _tint(person.get("hair"), "633F32"),
            "skin": _tint(person.get("skin"), "FFDBB4"),
        }
    return result


def landscape(p: Pen, spec: dict, index: int) -> None:
    """局部画幅约 720×730。相同页码及方案重绘结果稳定。"""
    setting = spec["setting"]
    bg, far, ground, light = THEMES[setting]
    rng = random.Random(220 + index)
    p.oval(mix(bg, far, 0.47), 0, -309, 327, 327)
    p.oval(mix(bg, far, 0.74), 0, -305, 299, 299)
    p.oval(far, 0, -305, 268, 268)
    if setting not in {"space", "paper"}:
        p.oval(light, 174, -430, 61)
    for i in range(44):
        x, y = rng.uniform(-324, 326), rng.uniform(-639, -138)
        if i % 6 == 0:
            p.star(x, y, rng.uniform(6, 12), light)
        else:
            p.oval(mix(light, bg, rng.random() * 0.47), x, y, rng.uniform(1, 3.5))
    if setting == "space":
        planet = p.child(215, -489, group="行星")
        planet.oval(light, 0, 0, 45)
        planet.oval(mix(light, ground, 0.35), -8, 7, 34)
        planet.oval("FFDB95", 0, 0, 87, 7, -21)
        for x, y in [(-246, -407), (254, -334), (-197, -523)]:
            p.limb(mix(light, far, 0.28), (x, y), (x + 60, y - 42), 2, 0.6)
            p.star(x, y, 7, light)
    elif setting == "city":
        for i in range(12):
            x = i * 46 - 275
            y = -rng.randint(186, 325)
            p.path(ground, (x, -80), (x, y), (x + 44, y), (x + 44, -80))
            for h in range(3):
                p.oval(light, x + 14, y + 16 + h * 24, 3, 5)
    else:
        for i in range(2):
            xs = list(range(-294, 302, 84))
            points = [(x, -rng.uniform(115, 275) + i * 48) for x in xs]
            p.path(
                mix(ground, bg, 0.28 * i),
                *points,
                (254, -52),
                (-219, -56),
                smooth=setting != "mountain",
            )
    p.oval(mix(ground, bg, 0.52), 0, -6, 346, 91)
    p.oval(ground, 0, -23, 344, 69)
    p.oval(mix(ground, light, 0.27), 0, -39, 308, 45)
    p.oval(mix(ground, light, 0.48), 0, -56, 254, 23)
    for _ in range(23):
        x = rng.uniform(-290, 288)
        p.oval(
            mix(ground, light, rng.uniform(0.1, 0.47)),
            x,
            rng.uniform(-14, 9),
            rng.uniform(2, 10),
            2,
        )
    facing = 1 if spec.get("actor", {}).get("face", "right") == "right" else -1
    # 每个主体可作为整体移动，也可进入群组单独编辑五官、衣物和配色。
    shapes = p.slide.shapes
    shapes.add_group_shape(list(shapes)).name = "场景"
    if person := spec.get("actor"):
        base = len(shapes)
        dx = -57 * facing if spec["motif"] != "none" else 0
        p.oval(mix(bg, ground, 0.53), dx, -62, 138, 13)
        if person["pose"] == "sit":
            seat = p.child(dx, -60, 0.98, facing, "坐台")
            seat.path(
                mix(ground, bg, 0.24),
                (-109, 0),
                (-88, -63),
                (-72, -84),
                (50, -82),
                (77, -5),
                (34, 5),
            )
            seat.oval(mix(ground, light, 0.35), -13, -78, 80, 11)
        actor(p.child(dx, -60, 0.98, facing, "人物 · 服装"), person)
        shapes.add_group_shape(list(shapes)[base:]).name = "人物"
    if spec["motif"] != "none":
        base = len(shapes)
        x = 176 * facing if spec.get("actor") else 0
        p.oval(mix(bg, ground, 0.65), x, -51, 77, 8)
        motif(p.child(x, -51, 1 if spec.get("actor") else 1.9, -facing, "配景"), spec["motif"])
        shapes.add_group_shape(list(shapes)[base:]).name = "配景"


def render_story(
    slide: Slide, definition: dict, theme: dict, index: int, count: int, subject: str
) -> None:
    """左文右图或左图右文。标题、正文和页码使用可独立检索的文本框。"""
    spec = cast(dict, definition["art"])
    bg, _, _, light = THEMES[spec["setting"]]
    white = "FDF4DF" if spec["setting"] != "paper" else "203645"
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor.from_string(bg)
    slide.shapes.turbo_add_enabled = True
    p = Pen(slide)
    right = spec["side"] == "right"
    cx = 1160 if right else 432
    x = 104 if right else 848
    landscape(p.child(cx, 751), spec, index)
    label = str(definition["id"])

    def text(
        lines: list[str], y: int, h: int, size: int, tint: str, name: str, strong: bool = False
    ) -> None:
        textbox(
            slide,
            lines,
            Region(x / 120, y / 120, 5.46, h / 120),
            theme,
            size,
            strong,
            foreground=tint,
            name=label + "_" + name,
        )

    p.star(x + 16, 147, 19, light)
    p.limb(light, (x + 60, 147), (x + 144, 147), 1)
    if subject and len(subject) <= 20:
        textbox(
            slide,
            [subject],
            Region((x + 170) / 120, 123 / 120, 4.04, 0.46),
            theme,
            14,
            True,
            foreground=light,
            name=label + "_subject",
        )
    title = str(definition["title"])

    # 控制短句的孤字换行，长句由区域约束继续缩排。
    def fit(lines: list[str], maximum: int, minimum: int) -> int:
        widest = max(sum(1 if ord(char) > 255 else 0.56 for char in line) for line in lines)
        return max(minimum, min(maximum, int(376 / max(1, widest))))

    text([title], 210, 190, fit([title], 45, 29), white, "title", True)
    lines = [str(t) for t in sequence(definition["body"], "正文", 3, 1)]
    text(lines, 428, 263, fit(lines, 21, 17), mix(white, bg, 0.12), "body")
    text([f"{index:02d}   /   {count:02d}"], 764, 52, 14, light, "page", True)
    for i in range(count):
        p.oval(
            light if i == index - 1 else mix(light, bg, 0.73),
            x + 160 + 19 * i,
            784,
            5 if i == index - 1 else 3,
        )
    slide.shapes.turbo_add_enabled = False
