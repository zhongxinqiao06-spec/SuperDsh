"""固定尺寸和姿态，在相对位移图上联合消减真实三角面的有符号间隙。

算法参考 Open3D GlobalOptimization.cpp 的成对雅可比块（MIT）与
SciPy optimize/_lsq/trf.py 的实际下降量检查（BSD-3-Clause）。
这里仅用 NumPy 独立实现平移子问题，不引入点云匹配或软删除硬约束。
"""

from dataclasses import dataclass, replace
from itertools import combinations

import numpy as np

from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _Array, _closest, _Shell

type Link = tuple[str, str, str]
type Moves = dict[str, _Array]
type Normals = dict[tuple[str, str], _Array]
_ZERO = np.zeros(3)
_EPS = 1e-5


def _shift(shell: _Shell, delta: _Array) -> _Shell:
    # 平移不改变三角形的空间排序，保留原分块，避免每步重编译与重排。
    return replace(
        shell,
        low=shell.low + delta,
        high=shell.high + delta,
        group_low=shell.group_low + delta,
        group_high=shell.group_high + delta,
        faces=shell.faces + delta,
    )


def _margin(a: _Shell, b: _Shell, n: _Array) -> float:
    return float(np.min(b.faces @ n) - np.max(a.faces @ n))


@dataclass(frozen=True)
class _Constraint:
    link: Link
    scale: float
    normal: _Array
    gap: float

    def trial(self, probe: Probe, delta: _Array) -> "_Constraint":
        a, b, end = self.link
        # 接触后无符号距离会降为零，即使两件已经穿透。用上一步的支撑平面
        # 保留负残差，防止求解器靠穿模“闭合”。弧面滑动时需重新取最近点。
        plane = _margin(probe.shell(a), probe.shell(b), self.normal) - float(delta @ self.normal)
        if plane < -_EPS * self.scale:
            return replace(self, gap=plane)
        shell = _shift(probe.shell(a, end), delta)
        v = _closest(shell, probe.shell(b), 4096)
        gap = float(np.linalg.norm(v))
        if gap <= _EPS * self.scale:
            return replace(self, gap=gap)
        return replace(self, normal=v / gap, gap=gap)


def _groups(nodes: set[str], pairs: list[tuple[str, str]]) -> dict[str, str]:
    """取图连通分量，已有贴合的一组零件全程保持内部相对位姿。"""
    group = {name: name for name in nodes}
    for a, b in pairs:
        low, high = sorted((group[a], group[b]))
        if low != high:
            for key in group:
                if group[key] == high:
                    group[key] = low
    return group


def _step(edges: list[_Constraint], slots: dict[str, int], count: int) -> _Array:
    # 每个接点只约束一维法向间隙。两端雅可比互为相反数，锁定组不设未知数。
    # 直接做最小范数解，不构造病态的正规方程，不强求闭环中的行线性无关。
    jacobian = np.zeros((len(edges), count, 3))
    rhs = np.empty(len(edges))
    for i, edge in enumerate(edges):
        a, b, _ = edge.link
        if a in slots:
            jacobian[i, slots[a]] += edge.normal / edge.scale
        if b in slots:
            jacobian[i, slots[b]] -= edge.normal / edge.scale
        rhs[i] = edge.gap / edge.scale
    x, _, _, _ = np.linalg.lstsq(jacobian.reshape(len(edges), -1), rhs, rcond=1e-6)
    return x.reshape(-1, 3)


def _solve(
    probe: Probe, edges: list[_Constraint], blocks: dict[str, str], frozen: set[str], log: Record
) -> tuple[Moves, Normals]:
    for edge in edges:
        a, b, _ = edge.link
        if blocks[a] == blocks[b]:
            raise ValueError("已有贴合约束锁住了待修复的接点")
        if blocks[a] in frozen and blocks[b] in frozen:
            raise ValueError("待闭合接点两端均锁定")
        margin = _margin(probe.shell(a), probe.shell(b), edge.normal)
        if margin < edge.gap - _EPS * edge.scale:
            raise ValueError("端点方向没有整体分离证据，不能穿过本体追逐接点")
    variables = sorted(set(blocks.values()) - frozen)
    slots = {k: variables.index(v) for k, v in blocks.items() if v not in frozen}
    moves: Moves = {}
    residual = max(abs(e.gap) / e.scale for e in edges)
    log["residuals"] = [residual]
    for _ in range(6):
        step = _step(edges, slots, len(variables))
        if not np.isfinite(step).all():
            raise ValueError("位移解非有限数")
        for alpha in (1.0, 0.5, 0.25):
            trial = {k: moves.get(k, _ZERO) + alpha * step[v] for k, v in slots.items()}
            if any(np.linalg.norm(v) > 0.2 * probe.shell(k).size for k, v in trial.items()):
                continue
            updated = [
                e.trial(probe, trial.get(e.link[0], _ZERO) - trial.get(e.link[1], _ZERO))
                for e in edges
            ]
            current = max(abs(e.gap) / e.scale for e in updated)
            if current < residual * (1 - 1e-5):
                residual = current
                log["residuals"].append(residual)
                edges, moves = updated, trial
                break
        else:
            break
        if residual <= _EPS:
            # 曲面滑移后最近对可能换面。保留末次线性化的法向供重编译时独立验算。
            normals: Normals = {}
            for edge in edges:
                a, b, _ = edge.link
                normals[a, b] = edge.normal
                normals[b, a] = -edge.normal
            return moves, normals
    raise ValueError("局部平移不能同时闭合所有接点，保留设计交回重建")


def solve_graph(
    probe: Probe,
    links: list[Link],
    locked: set[str],
    roots: set[str],
    log: Record,
) -> tuple[Moves, Normals]:
    """缩并已满足接点，分量内保留至少一个设计锚点，再联合求解其余平移。"""
    edges = []
    glued = []
    nodes = {key for a, b, _ in links for key in (a, b)}
    for link in links:
        a, b, end = link
        scale = max(1e-7, min(probe.shell(a).size, probe.shell(b).size))
        v = probe.vector(a, b, end)
        gap = float(np.linalg.norm(v))
        if gap <= 0.005 * scale:
            glued.append((a, b))
        else:
            edges.append(_Constraint(link, scale, v / gap, gap))
    if not edges:
        return {}, {}
    log["open"] = [dict(link=e.link, relative=e.gap / e.scale) for e in edges]
    blocks = _groups(nodes, glued)
    components = _groups(nodes, [(a, b) for a, b, _ in links])
    pins = nodes.intersection(locked)
    for component in sorted(set(components.values())):
        keys = {k for k in nodes if components[k] == component}
        if not pins.intersection(keys):
            pins.add(min(keys, key=lambda k: (k not in roots, -probe.shell(k).size, k)))
    frozen = {blocks[k] for k in pins}
    log["fixed"] = sorted(k for k in nodes if blocks[k] in frozen)
    moves: Moves = {}
    normals: Normals = {}
    log["groups"] = []
    # 无解的分量不拖累独立子装配。合并后的整体还必须共同通过路径和结构复验。
    for component in sorted({components[e.link[0]] for e in edges}):
        subset = {k: blocks[k] for k in sorted(nodes) if components[k] == component}
        batch = [e for e in edges if e.link[0] in subset]
        row: Record = dict(instances=list(subset))
        log["groups"].append(row)
        try:
            shifts, witnesses = _solve(probe, batch, subset, frozen, row)
        except ValueError as exc:
            row["reason"] = str(exc)
            continue
        moves.update(shifts)
        normals.update(witnesses)
    if not moves:
        raise ValueError(log["groups"][0]["reason"])
    return moves, normals


def verify_motion(
    probe: Probe, trial: Probe, moves: Moves, normals: Normals, links: list[Link]
) -> list[Record]:
    """重编译后逐对验证。平移的两端有同一分离法向，整个线性路径才可接受。"""
    for a, b in combinations(sorted(probe.items), 2):
        if np.array_equal(moves.get(a, _ZERO), moves.get(b, _ZERO)):
            continue
        old_a, old_b = probe.shell(a), probe.shell(b)
        new_a, new_b = trial.shell(a), trial.shell(b)
        scale = min(old_a.size, old_b.size)
        if np.any(np.maximum(old_a.high, new_a.high) < np.minimum(old_b.low, new_b.low)) or np.any(
            np.maximum(old_b.high, new_b.high) < np.minimum(old_a.low, new_a.low)
        ):
            continue
        # 旁件必须严格分离，目标接点允许浮点重编译误差，但不得穿透。
        normal = normals.get((a, b))
        tolerance = -_EPS * scale
        if normal is None:
            v = probe.vector(a, b, "body")
            distance = float(np.linalg.norm(v))
            if distance <= _EPS * scale:
                raise ValueError(f"{a} 与 {b} 可能存在未声明的贴合")
            normal = v / distance
            tolerance = _EPS * scale
        if min(_margin(old_a, old_b, normal), _margin(new_a, new_b, normal)) < tolerance:
            raise ValueError(f"{a} 与 {b} 缺少全程分离证据")
    rows: list[Record] = []
    for a, b, end in links:
        if np.array_equal(moves.get(a, _ZERO), moves.get(b, _ZERO)):
            continue
        scale = min(trial.shell(a).size, trial.shell(b).size)
        gap = float(np.linalg.norm(trial.vector(a, b, end)))
        if gap > _EPS * scale or not np.isfinite(gap):
            raise ValueError(f"{a} 的 {end} 与 {b} 重编译后未闭合")
        rows.append(dict(link=(a, b, end), relative=gap / scale))
    return rows
