"""制网前复核冻结的几何目标。只查明确的方向和比例冲突，不把世界包络当作局部尺寸。"""

from math import dist, hypot, radians, sin, sqrt

from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record

# 沿用成形验收允许的整体三边比例偏差、方向夹角与单截面宽度误差。
_RATIO = 1.5
_ANGLE = radians(30)
_SECTION = 0.23


def _envelope(form: FormTarget, profile: str | None) -> tuple[str, str] | None:
    size = form.size
    norm = hypot(*form.axis)
    axis = [abs(v) / norm for v in form.axis]
    large, middle, small = sorted(size, reverse=True)
    # 对任意两点，沿轴投影不超过三个世界尺寸的加权和。取某个坐标的两端极值点，
    # 另两个坐标最多抵消其余两项，得到轴向投影宽度的下界。斜放薄板可能下界为零。
    projections = [a * d for a, d in zip(axis, size, strict=True)]
    upper = sum(projections)
    lower = max(0.0, 2 * max(projections) - upper)
    label = "×".join(f"{x:g}" for x in size)
    if form.kind == "long":
        if upper * _RATIO < large:
            return "long_axis", (
                f"世界包络 {label}，沿给定长轴最多跨 {upper:.3g}，明显小于最大跨度 {large:g}。"
                "请对准实际延展方向或重算旋转后的世界三边。"
            )
        # 长度至少为最大世界跨度的直径，其单位方向的每一分量都不超过对应尺寸占比。
        # 用到该可行域的最短距离作保守判据，避免将斜杆强行对齐某一个坐标轴。
        limit = [min(a, d / large) for a, d in zip(axis, size, strict=True)]
        if dist(axis, limit) > 2 * sin(_ANGLE / 2):
            return "long_axis", (
                f"主轴向量按跨度 {large:g} 展开超出世界包络 {label}，允许倾角内仍无法容纳。"
                "请按首个原型的两端位移重算方向及三边。"
            )
    if form.kind == "normal":
        # 接近最短边的多个方向允许互换。斜面即使三边都很长，也不能据此判成厚块。
        short = sum(a * a for a, d in zip(axis, size, strict=True) if d <= small * _RATIO)
        if lower > small * _RATIO and short < 1 - sin(_ANGLE) ** 2:
            return "normal_axis", (
                f"世界包络 {label}，沿给定法向至少跨 {lower:.3g}，最短边仅 {small:g}。"
                "请用薄面法向或盘面轴，若该方向是伸展方向则核对 long。"
            )
    # 正交于主轴的三个候选方向，对其宽度使用同样的双边界。长宽相近的斜置杆、
    # 弯曲薄壳或带孔薄壁只有在可直接推断厚度时才比较。
    cross = []
    for i, j in ((0, 1), (0, 2), (1, 2)):
        length = hypot(axis[i], axis[j])
        if length > 1e-9:
            p, q = axis[i] * size[j], axis[j] * size[i]
            cross.append((abs(p - q) / length, (p + q) / length))
    if profile == "rod" and form.kind == "long":
        width = max(row[0] for row in cross)
        if upper < 1.25 * width:
            return "rod_short", (
                f"杆件轴向最多 {upper:.3g}，横向至少 {width:.3g}，不能体现细长比例。"
                "请核对单根原型的跨度、截面和轴向。"
            )
    if profile == "sheet" and form.kind == "normal" and form.cavity == "none":
        breadth = min(row[1] for row in cross)
        # 只有投影上下界足够接近才可用法向跨度估计薄厚。拱壳的包络还包括曲面起伏。
        if lower * _RATIO >= upper and lower > 0.8 * breadth:
            return "sheet_thick", (
                f"面片沿法向至少跨 {lower:.3g}，面内较窄方向最多 {breadth:.3g}。"
                "请核对单片厚度、法向与曲面起伏。"
            )
    if profile == "volume" and small < 0.01 * middle:
        return "flat_volume", (
            f"实体包络 {label} 的最短边不足中间边的 1%，近乎共面。请核对厚度单位或面片类型。"
        )
    if profile in ("ring", "basin"):
        # 圆形母线沿世界轴 i 投影的直径为 D·sqrt(1-aᵢ²)，轴向跨度为 L·|aᵢ|。
        # 两项各自不超过该边，整条边又不能比两项之和更大。只对圆环与旋转凹面成立。
        radial = [sqrt(max(0, 1 - a * a)) for a in axis]

        def bound(direction: list[float]) -> float:
            return min(d / a for d, a in zip(size, direction, strict=True) if a > 1e-8)

        diameter, span = bound(radial), bound(axis)
        for i, d in enumerate(size):
            cap = diameter * radial[i] + span * axis[i]
            if d > _RATIO * cap:
                return "round_span", (
                    f"按旋转轴和其余两边反推，圆形截面在 {'XYZ'[i]} 向最多跨 {cap:.3g}，"
                    f"设计却为 {d:g}。请用圆形原型旋转后的包络，勿填整组跨度。"
                )
    return None


def _opening(form: FormTarget, profile: str | None) -> tuple[str, str] | None:
    if profile == "ring" and form.cavity != "through":
        return "cavity", "圆环要求轴向贯通，请将 cavity 设为 through 并保留内壁。"
    if profile == "basin" and form.cavity != "bowl":
        return "cavity", "单侧敞口凹面须保留底面，请用 bowl 并让正轴指向开口。"
    if profile == "basin":
        # 只对从中心到边缘单调展开的旋转凹面成立。普通盲腔可以收口，不能套用此限制。
        high = 0.0
        for u, width in form.sections:
            if high - width > 2 * _SECTION:
                return "bowl_order", (
                    f"凹面应朝正轴展宽，先前截宽达 {high:.0%}，到 {u:.0%} 处却收至 {width:.0%}。"
                    "请核对开口朝向和负端到正端的截面顺序。"
                )
            high = max(high, width)
    if profile == "ring":
        # 圆截面环的主半径须大于管半径；全厚度内外径至少是最大外径的一半。
        # 普通通孔和锥形套筒没有这项限制。
        u, width = min(form.sections, key=lambda item: item[1])
        if width + _SECTION < 0.5:
            return "ring_section", (
                f"圆环在轴向 {u:.0%} 处外径仅为最大外径的 {width:.0%}。"
                "请填写该处外部总宽，不要把孔径、管粗当作截面宽度。"
            )
    return None


def form_issues(plan: Record, targets: Structure) -> list[Record]:
    """返回单件几何矛盾列表。身份完整性与关系由 Structure.bind 检查，此处不修改任何目标。"""
    profiles = {
        m["id"]: m.get("profile")
        for m in plan.get("members", []) or []
        if isinstance(m, dict) and isinstance(m.get("id"), str)
    }
    result = []
    for form in targets.forms:
        profile = profiles.get(form.id)
        for check in (_envelope, _opening):
            if issue := check(form, profile):
                code, reason = issue
                result.append({"code": code, "id": form.id, "reason": reason})
    return result
