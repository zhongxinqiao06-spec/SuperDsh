"""制网前的正交包络定位。仅求解中心与长度，不将外接盒的接触当作真实曲面验收。"""

from collections import deque
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_expectations import RoleId
from toolkits.studio_chat.creative_session import Record

type _Coord = Annotated[float, Field(ge=-10000, le=10000)]
type _Length = Annotated[float, Field(ge=0.01, le=5000)]
type _Vector = Annotated[list[_Coord], Field(min_length=3, max_length=3, fail_fast=True)]
type _Size = Annotated[list[_Length], Field(min_length=3, max_length=3, fail_fast=True)]
type _Table = dict[str, list[float]]
_EPS = 1e-8


class _Link(Contract):
    child: RoleId
    parent: RoleId
    side: Literal["x+", "x-", "y+", "y-", "z+", "z-"]
    offset: _Vector = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    gap: float = Field(default=0.0, ge=0.0, le=10000.0)
    inset: float = Field(default=0.0, ge=0.0, le=2500.0)

    @property
    def axis(self) -> int:
        return "xyz".index(self.side[0])

    @property
    def sign(self) -> int:
        return 1 if self.side[1] == "+" else -1


class _Assembly(Contract):
    sizes: dict[RoleId, _Size]
    fixed: dict[RoleId, _Vector]
    links: list[_Link]

    def displacement(self, edge: _Link, index: int, *, to_face: bool = False) -> list[float]:
        """返回父中心到子中心的位移。求可变长度时暂只量到子件端面。"""
        a, b = self.sizes[edge.parent], self.sizes[edge.child]
        if edge.inset and (
            to_face or edge.gap or edge.inset >= min(a[edge.axis], b[edge.axis]) / 2
        ):
            raise ValueError(f"约束 {index} 嵌入须位于两件的半长以内，不可叠加跨度或间隙")
        delta = [edge.offset[i] * a[i] / 2 for i in range(3)]
        if edge.offset[edge.axis]:
            raise ValueError(f"约束 {index} 仅允许切向偏移，法向间距请用 gap")
        for i in range(3):
            if i == edge.axis:
                delta[i] = edge.sign * (
                    a[i] / 2 + edge.gap - edge.inset + (0 if to_face else b[i] / 2)
                )
            elif abs(delta[i]) + _EPS >= (a[i] + b[i]) / 2:
                raise ValueError(
                    f"约束 {index} {edge.parent}→{edge.child} 沿{'xyz'[i]}切向无面积重叠"
                )
        return delta


def _load(sizes: _Table, fixed: _Table, links: list[Record]) -> _Assembly:
    if not isinstance(sizes, dict) or not 1 <= len(sizes) <= 26:
        raise ValueError("装配包络须有 1 到 26 件")
    if not isinstance(fixed, dict) or len(fixed) > 26:
        raise ValueError("固定中心不得超过 26 个")
    if not isinstance(links, list) or len(links) > 64:
        raise ValueError("面约束不得超过 64 条")
    try:
        data = _Assembly.model_validate(dict(sizes=sizes, fixed=fixed, links=links))
    except ValidationError as error:
        first = error.errors(include_input=False, include_url=False)[0]
        raise ValueError(f"装配参数 {first['loc']} 不合法，{first['msg']}") from None
    if data.fixed.keys() - data.sizes.keys():
        raise ValueError("固定中心引用了没有尺寸的零件")
    for i, edge in enumerate(data.links):
        if (
            edge.child == edge.parent
            or edge.parent not in data.sizes
            or edge.child not in data.sizes
        ):
            raise ValueError(f"约束 {i} 自连接或引用了没有尺寸的零件")
    return data


def _check_center(key: str, center: list[float]) -> list[float]:
    if max(map(abs, center)) > 10000:
        raise ValueError(f"{key} 中心坐标超限")
    return center


def _check_delta(label: str, residual: list[float]) -> None:
    if max(map(abs, residual)) > _EPS:
        values = ", ".join(f"{x:.8g}" for x in residual)
        raise ValueError(f"{label} 锚点冲突，XYZ 残差 [{values}]")


def solve_anchors(sizes: _Table, fixed: _Table, links: list[Record]) -> _Table:
    """按世界 XYZ 全尺寸和固定中心求每个实体的中心。正交包络必须至少有一个固定点。

    side 是父件的外向面。offset 的切向分量按父件半边长计，法向须为零。
    gap 是非负绝对面间距。每个连通分量须有锚点，矛盾的双端或闭环一律报错。
    """
    data = _load(sizes, fixed, links)
    graph: dict[str, list[tuple[str, list[float], int]]] = {key: [] for key in data.sizes}
    for i, edge in enumerate(data.links):
        delta = data.displacement(edge, i)
        graph[edge.parent].append((edge.child, delta, i))
        graph[edge.child].append((edge.parent, [-v for v in delta], i))
    # 每条边给定完整相对位移。多源传播一次即得解，其他路径只做残差校验，无迭代制网。
    centers = data.fixed.copy()
    queue = deque(centers)
    processed = [False] * len(data.links)
    while queue:
        key = queue.popleft()
        for other, step, index in graph[key]:
            if processed[index]:
                continue
            processed[index] = True
            expected = [centers[key][j] + step[j] for j in range(3)]
            if other in centers:
                _check_delta(
                    f"约束 {index} {key}→{other}",
                    [expected[j] - centers[other][j] for j in range(3)],
                )
            else:
                centers[other] = _check_center(other, expected)
                queue.append(other)
    if floating := data.sizes.keys() - centers.keys():
        raise ValueError("浮动组件缺少固定中心 " + "、".join(sorted(floating)))
    return {key: centers[key] for key in data.sizes}


def solve_span(
    sizes: _Table, fixed: _Table, start: Record, end: Record
) -> tuple[list[float], list[float]]:
    """在两个已固定、同轴相向的父件面之间求单根直件的中心与全尺寸。

    两条约束指向同一个 child。只替换其轴向长度，保留两侧间隙与截面尺寸。
    不改变输入，不能靠倾斜、穿透或移动锚点吸收矛盾。
    """
    data = _load(sizes, fixed, [start, end])
    a, b = data.links
    if a.child != b.child or a.parent == b.parent or {a.parent, b.parent} - data.fixed.keys():
        raise ValueError("跨度约束需要同一子件和两个不同的固定父件")
    axis = a.axis
    if axis != b.axis or a.sign == b.sign:
        raise ValueError("跨度两端的父件面须同轴相向")
    points = []
    for i, edge in enumerate(data.links):
        step = data.displacement(edge, i, to_face=True)
        points.append([data.fixed[edge.parent][j] + step[j] for j in range(3)])
    near, far = points
    _check_delta(f"{a.child} 两端切向", [0.0 if j == axis else far[j] - near[j] for j in range(3)])
    size = data.sizes[a.child].copy()
    span = a.sign * (far[axis] - near[axis])
    if not 0.01 - _EPS <= span <= 5000 + _EPS:
        raise ValueError(f"{a.child} 可用跨度 {span:.8g} 不在尺寸范围内，请检查朝向与间隙")
    # 远离原点的坐标相减会丢失末位精度，边界内的浮点误差不能产生非法尺寸。
    size[axis] = min(5000.0, max(0.01, span))
    center = [(near[j] + far[j]) / 2 for j in range(3)]
    if a.child in data.fixed:
        _check_delta(a.child, [center[j] - data.fixed[a.child][j] for j in range(3)])
    return _check_center(a.child, center), size
