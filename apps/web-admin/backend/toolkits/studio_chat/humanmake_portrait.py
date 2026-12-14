"""骨架局部空间内沿头皮生长的发束，眼睑、眉弓、口唇绑定同一头骨。"""

import numpy as np

from toolkits.studio_chat.humanmake_face import features
from toolkits.studio_chat.humanmake_garment import Points

type Surfaces = dict[str, list[Points]]


def _bands(points: Points) -> Points:
    a, c = points[:-1], points[1:]
    b, d = np.roll(a, -1, axis=1), np.roll(c, -1, axis=1)
    return np.stack([a, c, b, b, c, d], axis=2).reshape(-1, 3, 3)


def _line(u: Points, style: str) -> Points:
    # 基形标志点依次为前额、额角、鬓角、耳轮上缘、耳后和后颈。长发盖耳垂下。
    a = np.arccos(np.cos(u))
    length = (
        [1.18, 1.13, 1.24, 1.43, 1.80, 1.55, 1.55, 1.78, 2.07, 2.23, 2.26]
        if style != "bob"
        else [1.14, 1.13, 1.18, 1.33, 2.12, 2.24, 2.24, 2.28, 2.30, 2.32, 2.33]
    )
    return np.interp(a, [0, 0.41, 0.68, 0.88, 1.12, 1.36, 1.68, 1.93, 2.14, 2.75, np.pi], length)


def _scalp(u: Points, a: Points, style: str, lift: Points | float = 0.0) -> Points:
    # 整颗头只有一个发旋点。所有扰动在顶点归零，避免各方位角在天顶开裂。
    r = np.sin(a)
    curtain = np.clip((a - 1.54) * 1.26, 0, 1.3) if style == "bob" else 0.0
    wave = np.sin(9 * u - 3 * a) * 0.015 * r
    x = (0.844 + lift + wave + 0.21 * curtain) * r * np.sin(u)
    y = 7.52 + (1.104 + lift + wave) * np.cos(a) - 0.72 * curtain
    z = 0.53 + (1.07 + lift + wave + 0.18 * curtain) * r * np.cos(u)
    if style == "swept":
        x -= 0.067 * np.cos(a) ** 2
        y += 0.13 * np.maximum(np.cos(u), 0) * r * np.maximum(np.cos(a), 0)
    return np.stack((x, y, z), axis=-1)


def _cap(style: str) -> Points:
    u = np.linspace(-np.pi, np.pi, 32, endpoint=False)
    # 主体环等纬度，以免长刘海和耳根交界处抽出细长三角。发缘内翻至皮肤内。
    stop = _line(u, style) + 0.028 * np.cos(12.0 * u) - 0.025
    lat = np.linspace(0.0, 1.0, 10)[:, None]
    a = lat * (1.4 + (stop - 1.4) * lat**1.45)
    rings = _scalp(u, a, style)
    edge = (rings[-1:] - [0, 0, 0.53]) * [0.71, 1.0, 0.71] + [0, 0.152, 0.53]
    shell = _bands(np.vstack((rings, edge)))
    return np.concatenate((shell[1:64:2], shell[64:]))


def _locks(style: str, fine: bool) -> Points:
    # 同一族流线有宽窄两层。横向隆起形成分丝脊，收拢到发梢，发根埋入主层。
    count, steps, across = (27, 7, 3) if fine else (28, 8, 4)
    i = np.arange(count)[:, None, None]
    u = (i + 0.12 * np.sin(i * 11) + (0.48 if fine else 0.12)) * (2 * np.pi / count) - np.pi
    t = np.linspace(0, 1, steps)[None, :, None]
    w = np.linspace(-1, 1, across)[None, None, :]
    front = np.clip((np.cos(u) - 0.27) * 1.55, 0, 1)
    wave = np.sin(i * 4.56 + 0.34)
    if style == "swept":
        twist = -0.56 - front * 0.81
    elif style == "bob":
        twist = -0.78 * np.tanh(5 * u) * front + 0.11 * wave
    else:
        twist = -0.28 - 0.12 * front + 0.23 * wave
    curl = (0.13 * wave - (0.23 if style == "swept" else 0.0) * front) * np.sin(np.pi * t)
    spread = (0.066 if fine else 0.19) * (1 - 0.95 * t**4)
    theta = u + twist * (1 - t) ** 0.86 + curl + spread * w
    start = (0.37 if fine else 0.012) + 0.13 * (1 + wave)
    fall = (0.095 + 0.087 * front + (0.026 if fine else 0.0)) * (0.82 + 0.52 * wave)
    if style == "bob":
        fall += 0.067 * front * np.minimum(abs(u) * 2.0, 1.0) ** 2
    a = start * (1 - t) + t * (_line(u, style) + fall)
    ridge = (0.079 if fine else 0.103) * (0.92 + 0.14 * wave) * (1 - w * w)
    lift = -0.018 + ridge * (0.66 + 0.39 * np.sin(t * np.pi)) - 0.081 * t**11 - 0.068 * (1 - t) ** 8
    pts = _scalp(theta, a, style, lift)
    a0, b, c, d = pts[:, :-1, :-1], pts[:, :-1, 1:], pts[:, 1:, :-1], pts[:, 1:, 1:]
    return np.stack((a0, c, b, b, c, d), axis=-2).reshape(-1, 3, 3)


def portrait(style: str, head: Points) -> Surfaces:
    """各发型共享同一个头皮包络和五官锚点，转头后整体随头骨刚性变换。"""
    groups = features()
    groups["hair"].extend([_cap(style), _locks(style, False)])
    groups["locks"] = [_locks(style, True)]
    return {
        k: [p @ head[:3, :3].T + head[:3, 3] for p in values]
        for k, values in groups.items()
        if values
    }
