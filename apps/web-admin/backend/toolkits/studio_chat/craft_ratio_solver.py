"""把已绑定的比例区间投影到原型尺寸。仅提交数值候选，独立审查仍须确认整个方案。"""

from collections.abc import Mapping
from math import exp, log

from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import commitments, plan_issues
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record

type _Edges = dict[tuple[int, int], float]
type _Axes = dict[str, dict[str, int]]
type _Bindings = Mapping[str, list[str]]
_MIN, _MAX = 0.01, 5000.0


def _paired(plan: Record, targets: Structure) -> dict[str, str]:
    """同一轴件两端的同型原件共用尺寸变量，避免单侧约束破坏已有对称性。"""
    ends: dict[str, dict[str, str]] = {}
    for edge in plan.get("joints", []):
        if not edge.get("via") and edge["end"] in {"start", "end"}:
            group = ends.setdefault(edge["child"], {})
            group[edge["end"]] = edge["parent"] if edge["end"] not in group else ""
    forms = {f.id: f.model_dump(exclude={"id"}) for f in targets.forms}
    pairs = {}
    for group in ends.values():
        a, b = group.get("start"), group.get("end")
        if a and b and a != b and a in forms and forms[a] == forms.get(b):
            pairs[a] = b
            pairs[b] = a
    return pairs


def _constraints(
    plan: Record, targets: Structure, needs: Expectations, bindings: _Bindings
) -> tuple[_Axes, list[float], list[float], _Edges]:
    # 对数域中 x_i - x_j <= b。第 0 项是固定的原点，它的逆权重为零。
    axes: _Axes = {}
    initial = [0.0]
    weights = [0.0]
    edges: _Edges = {}

    def limit(i: int, j: int, b: float) -> None:
        if i == j:
            if b < 0:
                raise ValueError("不能打破原型等长边或指定的最长、最短边")
            return
        edges[i, j] = min(b, edges.get((i, j), b))

    pairs = _paired(plan, targets)
    for form in targets.forms:
        previous = pairs.get(form.id)
        if previous and previous in axes:
            axes[form.id] = axes[previous]
            for index in set(axes[previous].values()):
                weights[index] /= 2
            continue
        dimensions: dict[str, int] = {}
        refs: dict[float, int] = {}
        for length in sorted(set(form.size)):
            idx = len(initial)
            refs[length] = idx
            initial.append(log(length))
            # 相同尺寸共用一个变量。权重按合并的原始轴数计，保持三边等权的最小改动目标。
            weights.append(1.0 / form.size.count(length))
            limit(idx, 0, log(_MAX))
            limit(0, idx, -log(_MIN))
            if len(refs) > 1:
                # 严格不等的旧轴至少保留一个数值可辨的间隔，不把薄厚方向反过来。
                limit(idx - 1, idx, -min(1e-9, initial[idx] - initial[idx - 1]))
        for name, size in zip("xyz", form.size, strict=True):
            dimensions[name] = refs[size]
        dimensions["min"] = refs[min(form.size)]
        dimensions["max"] = refs[max(form.size)]
        axes[form.id] = dimensions
    for rel in needs.ratios:
        lower, upper = log(rel.low), log(rel.high)
        for a in bindings[rel.left]:
            for b in bindings[rel.right]:
                if rel.left == rel.right and a != b:
                    continue
                i, j = axes[a][rel.dim], axes[b][rel.ref]
                limit(i, j, upper)
                limit(j, i, -lower)
    return axes, initial, weights, edges


def _nearest(initial: list[float], weights: list[float], edges: _Edges) -> list[float]:
    # 独立清单本身可能可行，但固定等边、轴序和绝对尺寸后形成负环。先排除无解图。
    potential = [0.0] * len(initial)
    for _ in range(len(initial)):
        changed = False
        for (i, j), b in edges.items():
            if potential[i] > potential[j] + b + 1e-13:
                potential[i] = potential[j] + b
                changed = True
        if not changed:
            break
    else:
        raise ValueError("现有轴序与比例约束不相容")
    # 带记忆的半空间投影（Dykstra）。每个约束只涉及两个标量，无需构建稠密矩阵。
    # 保留每条边的对偶校正，避免顺序裁剪把已满足的比例重新破坏。
    rows = [(i, j, b, 1 / (weights[i] + weights[j])) for (i, j), b in sorted(edges.items())]
    corrections = [0.0] * len(rows)
    point = initial.copy()
    # 极端长链或矛盾闭环宁可退回模型复核，也不采纳未收敛的最后一步。
    for _ in range(min(2048, 250000 // len(rows))):
        movement = 0.0
        for k, (i, j, b, scale) in enumerate(rows):
            delta = max(-corrections[k], (point[i] - point[j] - b) * scale)
            if not delta:
                continue
            corrections[k] += delta
            point[i] -= delta * weights[i]
            point[j] += delta * weights[j]
            movement = max(movement, abs(delta))
        if movement < 1e-14:
            return point
    raise ValueError("比例投影未收敛")


def _revise(
    targets: Structure, axes: _Axes, initial: list[float], point: list[float]
) -> list[Record]:
    changes = []
    for form in targets.forms:
        old = form.size
        new = []
        for name, length in zip("xyz", old, strict=True):
            idx = axes[form.id][name]
            new.append(
                length
                if abs(point[idx] - initial[idx]) < 1e-14
                else min(_MAX, max(_MIN, exp(point[idx])))
            )
        for i, j in ((0, 1), (0, 2), (1, 2)):
            if (old[i] < old[j]) != (new[i] < new[j]) or (old[i] == old[j]) != (new[i] == new[j]):
                raise ValueError("投影改变了原型的尺寸次序")
        if old != new:
            changes.append(dict(id=form.id, before=old.copy(), after=new.copy()))
            form.size = new
    return changes


def project_ratios(
    plan: Record, targets: Structure, needs: Expectations, bindings: _Bindings
) -> tuple[Structure, list[Record]]:
    """仅纯比例冲突可提议修改。尺寸以外的字段不变，每个展开身份、关系和形态均复验。

    返回候选和逐件尺寸差异。缺证、静态冲突、轴序不可保持、无解或超预算返回
    原对象与空列表，不改变原始合同，也不替代下一轮独立审核。
    """
    unchanged: tuple[Structure, list[Record]] = (targets, [])
    if (
        not isinstance(targets, Structure)
        or not isinstance(needs, Expectations)
        or not isinstance(bindings, Mapping)
    ):
        return unchanged
    try:
        shape = Structure.model_validate(targets.model_dump())
        original = validated_plan(plan)
        # 单轴缩放会改写骨长或插入姿态，不可将它当作独立比例自动投影。
        if (
            original.get("chains")
            or any(m.get("insertPose") for m in original["members"])
            or any(r.segments for r in needs.roles)
        ):
            return unchanged
        shape.bind(original)
        evidence = Expectations.model_validate(needs.model_dump())
        if len(bindings) > 26 or any(
            not isinstance(ids, list) or len(ids) > 26 for ids in bindings.values()
        ):
            return unchanged
        claims = commitments("", original)
        issues = requirement_issues(original, shape, evidence, bindings)
        if (
            not issues
            or any(row["code"] != "role_ratio" for row in issues)
            or plan_issues(original, shape, claims)
        ):
            return unchanged
        axes, initial, weights, edges = _constraints(original, shape, evidence, bindings)
        point = _nearest(initial, weights, edges)
        changes = _revise(shape, axes, initial, point)
        proposed = Structure.model_validate(shape.model_dump())
        if (
            not changes
            or plan_issues(original, proposed, claims)
            or requirement_issues(original, proposed, evidence, bindings)
        ):
            return unchanged
    except (TypeError, KeyError, ValueError, IndexError, OverflowError):
        return unchanged
    return proposed, changes
