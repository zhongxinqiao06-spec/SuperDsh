"""插画人物与前景道具。关节链投影到绘本平面，服装、头发、五官及配饰是可修改部件。"""

from toolkits.office.story_drawing import Pen, mix


def actor(p: Pen, spec: dict) -> None:
    """用同一套比例骨架切换年龄、朝向和四种姿态。局部坐标原点在站立时的脚下。"""
    pose = spec["pose"]
    adult = spec["age"] == "adult"
    sitting = pose == "sit"
    walk = pose == "walk"
    reach = pose == "reach"
    cloth, scarf, hair = spec["coat"], spec["scarf"], spec["hair"]
    ink = "27334B"
    skin = spec["skin"]
    dark = mix(cloth, ink, 0.42)
    boot = "58383B"
    gold = mix(scarf, "FFEBAC", 0.32)
    hip = -98 if sitting else -175
    chest = hip - 167
    # 远腿先画，坐姿髋部与支撑面相切。靴子顺脚尖方向延长。
    for side in (-1, 1):
        x = side * 27
        knee = (98 + side * 14, hip + 13) if sitting else (x + (side * 34 if walk else 0), -95)
        foot = (knee[0] + 18 if sitting else x + side * (55 if walk else 8), -24)
        pants = mix(dark, ink, 0.28 if side == -1 else 0.12)
        p.limb(pants, (x, hip), knee, 21, 17)
        p.limb(pants, knee, foot, 17, 12)
        p.limb(boot, (foot[0] - 3, -58), foot, 16, 14)
        p.oval(boot, foot[0] + 9, -13, 25, 11)
        p.limb("9C684D", (foot[0] - 16, -55), (foot[0] + 11, -56), 3)
    # 外套与袖口
    p.path(
        dark,
        (-27, chest),
        (-57, chest + 59),
        (-125, hip + 10),
        (13, hip - 12),
        (55, hip + 14),
        (35, chest + 40),
    )
    p.path(
        cloth,
        (-33, chest),
        (24, chest + 4),
        (45, chest + 60),
        (39, hip - 79),
        (64, hip + 4),
        (3, hip - 10),
        (-14, hip + 2),
        (-89, hip - 4),
        (-46, hip - 81),
        smooth=True,
    )
    p.path(
        dark, (-28, chest + 9), (0, chest + 79), (16, hip - 18), (-18, hip - 78), (-48, chest + 34)
    )
    p.path(mix(cloth, "FFFFFF", 0.45), (11, chest + 13), (31, chest + 20), (17, chest + 62))
    p.path(boot, (-50, hip - 81), (40, hip - 84), (44, hip - 71), (-54, hip - 66))
    p.oval("F9C369", 18, hip - 78, 9, 8)
    for y in (chest + 48, chest + 66, hip - 48):
        p.oval("FFE6AE", 22, y, 4)
    elbow = (67, chest + 85)
    hand = (148, chest + 44) if reach else (99, hip - 15) if sitting else (54, hip - 33)
    if reach or sitting:
        p.limb(dark, (27, chest + 41), elbow, 20, 17)
        p.limb(cloth, elbow, hand, 18, 13)
        p.oval(skin, hand[0] + 12, hand[1] - 4, 16, 10, -24)
        p.oval(skin, hand[0] + 3, hand[1] - 10, 5, 9, -20)
    arm = (-56, chest + 84)
    wrist = (-99 if walk else -60, hip - 31)
    p.limb(dark, (-33, chest + 34), arm, 21, 17)
    p.limb(cloth, arm, wrist, 18, 14)
    p.oval(skin, wrist[0] - 3, wrist[1] + 14, 12, 16)
    p.oval(gold, wrist[0], wrist[1], 17, 6)
    # 飘带的根部跟随肩颈，风向与人物朝向相反
    neck = p.child(0, chest)
    neck.path(
        scarf,
        (-13, 4),
        (-100, -26),
        (-192, -14),
        (-265, -57),
        (-228, -23),
        (-277, -28),
        (-188, 13),
        (-93, 4),
        (-22, 29),
        smooth=True,
    )
    neck.path(gold, (-36, 6), (-123, -18), (-217, -19), (-171, -8), (-114, -11))
    neck.oval(mix(skin, "C77650", 0.2), 3, -11, 24, 31)
    head = neck.child(1, -88, 0.87 if adult else 1.09, group="人物 · 五官")
    head.oval(mix(hair, "5C3832", 0.29), -13, -15, 85, 83)
    head.path(
        skin,
        (-63, -35),
        (-58, 23),
        (-22, 62),
        (38, 66),
        (73, 37),
        (74, -8),
        (52, -52),
        (-14, -69),
        smooth=True,
    )
    head.oval(skin, 73, 14, 9, 8)
    head.oval(skin, -53, 17, 16, 18)
    head.oval("E99E7D", -55, 18, 8, 10)
    head.oval("FFAF8E", 19, 29, 15, 7)
    head.oval(ink, 34, 5, 5.3, 9)
    head.oval(ink, 65, 3, 3.7, 7.5)
    head.oval("FFFFFF", 35, 2, 1.8)
    head.limb("8C563D", (25, -13), (36, -16), 1.8)
    head.limb("B96750", (43, 40), (54, 37), 1.7)
    head.path(
        hair,
        (-67, 15),
        (-99, -20),
        (-81, -41),
        (-116, -49),
        (-79, -66),
        (-93, -95),
        (-65, -86),
        (-57, -124),
        (-15, -100),
        (15, -133),
        (29, -108),
        (74, -118),
        (61, -93),
        (106, -71),
        (78, -54),
        (92, -29),
        (56, -42),
        (40, -19),
        (11, -41),
        (-33, -2),
        (-35, -25),
        (-52, 8),
    )
    head.path(
        mix(hair, "FFFFFF", 0.46),
        (-91, -50),
        (-48, -73),
        (-57, -102),
        (-14, -86),
        (12, -110),
        (6, -82),
        (68, -94),
        (-5, -62),
        (-33, -37),
        (-24, -64),
    )
    head.oval(hair, -74, -8, 15, 28, -34)
    neck.path(
        scarf, (-48, -21), (-12, -9), (43, -9), (49, 13), (23, 26), (-23, 19), (-54, 7), smooth=True
    )
    neck.path(gold, (-51, -17), (-9, 0), (49, -7), (31, 9), (-18, 9), smooth=True)


def motif(p: Pen, kind: str) -> None:
    """同一套坐标约定下的独立视觉词汇，可与人物或纯风景组合。"""
    if kind == "flower":
        p.limb("458675", (0, -2), (-6, -118), 4)
        p.oval("69A986", -26, -52, 30, 10, 38)
        p.oval("99BA87", 16, -74, 26, 10, -38)
        for x, y, r, c in [
            (-22, -128, 22, "DD4F59"),
            (17, -133, 25, "F6896A"),
            (-4, -146, 24, "F8585C"),
            (0, -117, 29, "AC3646"),
            (-10, -123, 20, "FD635E"),
            (6, -136, 14, "FFAD7B"),
        ]:
            p.oval(c, x, y, r, r * 0.82)
    elif kind == "fox":
        red = "E76C39"
        p.path(
            red, (9, -28), (-94, -76), (-151, -65), (-165, -29), (-113, -41), (-30, -3), smooth=True
        )
        p.path("FFE6C9", (-165, -29), (-145, -67), (-106, -73), (-123, -60), (-111, -44))
        p.oval(red, 2, -58, 42, 60, -16)
        p.oval("FFF0D0", 20, -47, 19, 38, -15)
        p.oval(red, 11, -7, 34, 9)
        p.path(
            red,
            (-33, -112),
            (-48, -177),
            (-4, -142),
            (31, -183),
            (36, -131),
            (80, -106),
            (25, -84),
            (-9, -86),
        )
        p.path("FFF0D0", (-13, -112), (73, -107), (26, -84))
        p.oval("212433", 25, -124, 4, 6)
        p.oval("212433", 78, -106, 7, 6)
    elif kind == "book":
        for d in (-1, 1):
            p.path("F7CE85", (0, 0), (77 * d, -7), (69 * d, -85), (0, -67))
            p.path("FFF1C8", (0, -5), (71 * d, -13), (65 * d, -89), (0, -68))
    elif kind == "tree":
        p.limb("875747", (0, -3), (3, -182), 12, 7)
        for x, y, r in [(-36, -137, 48), (41, -161, 54), (3, -207, 59)]:
            p.oval("4A967E", x, y, r)
            p.oval("82B48C", x - 4, y - 19, r * 0.7, r * 0.6)
    elif kind == "house":
        p.path("F5C48A", (-73, 0), (-73, -116), (74, -116), (74, 0))
        p.path("BC5F54", (-95, -113), (0, -186), (95, -113))
        p.oval("603D47", 0, -34, 26, 32)
    elif kind == "moon":
        p.oval("FFE1A0", 0, -196, 77)
        for x, y, r in [(40, -202, 13), (-10, -160, 17), (-27, -228, 22)]:
            p.oval("F8CE86", x, y, r)
