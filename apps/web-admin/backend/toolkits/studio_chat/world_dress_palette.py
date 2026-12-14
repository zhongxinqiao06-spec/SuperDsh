"""从装配组的物理比例生成材质。底色和窗格分开照明，重复实例共享尺度但图案不重复。"""

from math import sqrt
from random import Random
from typing import Literal

from pydantic import Field

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.world_plan import Color, Contract, Name


class DressRule(Contract):
    """模型只选择已有槽位、美术意图和少量外观参数。"""

    id: Name
    style: Literal["facade", "lattice", "trim", "foliage", "scatter"]
    density: float = Field(default=0.68, ge=0.15, le=1)
    color: Color | None = None
    emission: float | None = Field(default=None, ge=0, le=3)


def _mix(a: str, b: str, ratio: float) -> str:
    channels = zip(bytes.fromhex(a[1:]), bytes.fromhex(b[1:]), strict=True)
    return "#" + bytes(round(x + (y - x) * ratio) for x, y in channels).hex()


def surface(rule: DressRule, mat: Record, scale: list[float], seed: int) -> Record:
    """只变更已选主体面。发光立面改成间隔亮窗，避免大面积均匀自发光。"""
    result = dict(mat)
    base = mat["color"]
    old = mat.get("surface") or {}
    d = rule.density
    key = Random(f"{seed}/{rule.id}/{mat['id']}").randrange(1000000)
    amount = rule.emission
    if amount is None:
        amount = min(2.0, max(mat.get("emission", 0), old.get("emission", 0)))
    pattern = dict(seed=key, density=d, emission=amount)
    if rule.style == "facade":
        length, height = max(scale[0], scale[2]), scale[1]
        pitch = sqrt(length * height) / (6 + 14 * d)
        # 沿高层立面保持近似正方形节距，整层收口对齐腰线。
        columns = min(48, max(3, round(length / pitch)))
        rows = min(48, max(4, 2 * round(height / pitch / 2)))
        accent = rule.color or old.get("color") or _mix(base, "#ffffff", 0.57)
        if mat.get("emission"):
            result.update(color=_mix(base, "#000000", 0.72), emission=0)
        result.update(roughness=0.31, metallic=0.27)
        pattern.update(
            kind="grid", repeat=[columns, rows], fill=0.63, density=0.16 + 0.48 * d, color=accent
        )
    elif rule.style == "foliage":
        # 同一片叶面保留受光端和遮蔽底部的明度差，叶尖也能形成高光。
        result.update(color=rule.color or _mix(base, "#ffffff", 0.125), roughness=0.84)
        pattern.update(kind="gradient", color=_mix(base, "#000000", 0.48))
    else:
        if rule.style == "scatter" and old and old["kind"] not in {"grain", "grid", "dots"}:
            result["color"] = _mix(base, rule.color or "#ffffff", 0.23 * d)
            result["emission"] = amount
            return result
        tone = _mix(base, "#000000", 0.39)
        if rule.style == "scatter":
            tone = rule.color or tone
        else:
            # 格构与收口的强调色和发光量仅用于窄边实体，以免整面板都变成灯箱。
            pattern["emission"] = mat.get("emission", 0)
        n = round(5 + 10 * d)
        pattern.update(kind="grain", repeat=[n, n], color=tone, density=0.65 + 0.35 * d)
        if rule.style == "scatter" and old:
            pattern.update(old, seed=key, color=rule.color or old["color"], emission=amount)
    result["surface"] = pattern
    return result


def frame(rule: DressRule, mat: Record, name: str) -> Record:
    """收边材质单独控制发光范围，窗框始终是不透光构件。"""
    dark = rule.style == "facade"
    color = (
        _mix(mat["color"], "#000000", 0.43)
        if dark
        else (rule.color or _mix(mat["color"], "#ffffff", 0.35))
    )
    return dict(
        id=name,
        color=color,
        roughness=0.37,
        metallic=0.4,
        emission=0 if dark else rule.emission or 0,
    )
