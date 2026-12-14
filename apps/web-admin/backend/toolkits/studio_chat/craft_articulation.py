"""按冻结的有向轴和节长做正向运动学，逐段给出装配端点和可复算的关系。

参考 Orocos KDL chainfksolverpos_recursive.cpp 逐节累计末端位姿的做法。
本合同已经给定世界轴，直接累加世界位移，无需局部姿态矩阵或外部依赖。
"""

from math import atan2, degrees, isclose
from statistics import median
from typing import Annotated, Self

import numpy as np
from pydantic import Field, model_validator

from toolkits.studio_chat.craft_articulation_probe import chain_instances, contacts, endpoints
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import _Array

type _Part = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,35}$")]
type _Length = Annotated[float, Field(ge=0.01, le=10000)]
type _Angle = Annotated[float, Field(ge=0, le=180)]
type _Ratio = Annotated[float, Field(gt=0)]


class Articulation(Contract):
    """近端到远端的节段。角度为两前进方向的折角，比例为后一节长度除以前一节。"""

    parts: list[_Part] = Field(min_length=2, max_length=8)
    lengths: list[_Length] | None = Field(default=None, exclude_if=lambda v: v is None)
    angles: list[_Angle] | None = Field(default=None, exclude_if=lambda v: v is None)
    ratios: list[_Ratio] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check(self) -> Self:
        """每个节段恰有一个长度，每个连接点至多有一对角度和比值。"""
        n = len(self.parts)
        if len(set(self.parts)) != n:
            raise ValueError("链内不得重复使用同一节段")
        for name, values, count in (
            ("lengths", self.lengths, n),
            ("angles", self.angles, n - 1),
            ("ratios", self.ratios, n - 1),
        ):
            if values is not None and len(values) != count:
                raise ValueError(f"{name} 应有 {count} 项")
        return self


def validate_chains(plan: Record) -> None:
    """只接受真实的独立核心件与相邻硬连接。via 只产生经过中间件的两段关系。"""
    members = {m["id"]: m for m in plan["members"]}
    contacts = {
        frozenset((m["id"], m["parent"]))
        for m in plan["members"]
        if m.get("joint") == "touch" and m.get("parent")
    }
    for j in plan.get("joints", []):
        mid = j.get("via")
        contacts.add(frozenset((j["child"], mid or j["parent"])))
        if mid:
            contacts.add(frozenset((mid, j["parent"])))
    seen: set[tuple[str, ...]] = set()
    for raw in plan.get("chains", []):
        chain = Articulation.model_validate(raw)
        path = tuple(chain.parts)
        if path in seen or path[::-1] in seen:
            raise ValueError(f"重复的节段链 {path}")
        seen.add(path)
        for key in path:
            member = members.get(key)
            if (
                not member
                or member.get("tier") != "core"
                or (member.get("count") or 1) != 1
                or member.get("continuous")
                or member.get("profile") in {"ring", "vessel", "basin"}
            ):
                raise ValueError(f"{key} 必须是独立的单实例核心节段")
        for a, b in zip(path[:-1], path[1:], strict=True):
            if frozenset((a, b)) not in contacts:
                raise ValueError(f"{a} 与 {b} 缺少直接 touch 或单跳 joints 连接")
            for j in plan.get("joints", []):
                child, parent = j["child"], j.get("via") or j["parent"]
                if {a, b} == {child, parent} and j.get("end") in {"start", "end"}:
                    expected = "end" if child == a else "start"
                    if j["end"] != expected:
                        raise ValueError(f"{a}→{b} 的 {child} 应以 {expected} 连接")


def _angle(a: _Array, b: _Array) -> float:
    return degrees(atan2(float(np.linalg.norm(np.cross(a, b))), float(a @ b)))


def _summarize(parts: list[str], ends: _Array) -> Record:
    vectors = ends[:, 1] - ends[:, 0]
    lengths = np.linalg.norm(vectors, axis=1)
    if not np.isfinite(ends).all() or np.min(lengths) <= 1e-8:
        raise ValueError("节段首尾重合或端点退化")
    axes = vectors / lengths[:, None]
    return dict(
        parts=parts,
        endpoints=ends.tolist(),
        axes=axes.tolist(),
        lengths=lengths.tolist(),
        totalLength=float(lengths.sum()),
        reach=float(np.linalg.norm(ends[-1, 1] - ends[0, 0])),
        angles=[_angle(a, b) for a, b in zip(axes[:-1], axes[1:], strict=True)],
        ratios=(lengths[1:] / lengths[:-1]).tolist(),
    )


def chain_evidence(plan: Record, targets: Structure) -> Record:
    """网格前的关节设计证据。相对原点逐节前进，折叠后的直线跨度只记作 reach。"""
    result: Record = dict(chains=[], issues=[])
    if not plan.get("chains"):
        return result
    try:
        validate_chains(plan)
    except ValueError as exc:
        result["issues"].append(dict(code="chain_layout", id="chains", reason=str(exc)[:320]))
        return result
    forms = {form.id: form for form in targets.forms}
    assigned: dict[str, float] = {}
    for raw in plan["chains"]:
        chain = Articulation.model_validate(raw)
        points = [np.zeros(3)]
        for i, key in enumerate(chain.parts):
            form = forms.get(key)
            if not form or form.kind != "long" or form.cavity != "none":
                result["issues"].append(
                    dict(
                        code="chain_axis", id=key, reason=f"{key} 需要实心 long 及近端指向远端的轴"
                    )
                )
                continue
            axis = np.asarray(form.axis, float)
            axis /= np.linalg.norm(axis)
            size = np.asarray(form.size)
            active = np.abs(axis) > 1e-8
            # 两端在包络内只能推出 L·|axis_i| ≤ size_i。斜轴缺少节长时没有唯一解。
            upper = float(np.min(size[active] / np.abs(axis[active])))
            if chain.lengths is None and active.sum() > 1:
                result["issues"].append(
                    dict(
                        code="chain_length",
                        id=key,
                        reason=f"{key} 为斜轴，须给出 lengths，节长上界 {upper:.6g}",
                    )
                )
                continue
            length = chain.lengths[i] if chain.lengths is not None else upper
            if length > upper * (1 + 1e-8):
                result["issues"].append(
                    dict(
                        code="chain_extent",
                        id=key,
                        reason=f"{key} 节长 {length:g} 的轴向投影超出包络，沿该轴最多 {upper:.6g}",
                    )
                )
                continue
            if not isclose(assigned.setdefault(key, length), length, rel_tol=1e-8):
                result["issues"].append(
                    dict(
                        code="chain_length", id=key, reason=f"{key} 在不同链中声明了互相矛盾的轴长"
                    )
                )
                continue
            points.append(points[-1] + axis * length)
        if len(points) != len(chain.parts) + 1:
            continue
        row = _summarize(chain.parts, np.stack((points[:-1], points[1:]), axis=1))
        # 折叠后单个世界轴的跨度可以小于节长。保留必要条件的余量供独立复算，厚度仍须验网格。
        projected = np.abs(np.diff(np.asarray(points), axis=0))
        row["axisSpan"] = projected.tolist()
        row["slack"] = (np.array([forms[k].size for k in chain.parts]) - projected).tolist()
        for name, expected in (("angles", chain.angles), ("ratios", chain.ratios)):
            if expected is None:
                continue
            for j, (value, desired) in enumerate(zip(row[name], expected, strict=True)):
                if not isclose(value, desired, rel_tol=1e-8, abs_tol=1e-8):
                    a, b = chain.parts[j : j + 2]
                    result["issues"].append(
                        dict(
                            code=f"chain_{name}",
                            id=b,
                            reason=f"{a}→{b} 的 {name} 计算为 {value:.8g}，声明为 {desired:g}",
                        )
                    )
        result["chains"].append(row)
    return result


# 关节沿用原始实物接触的 0.5% 相对间距，另以两端各半个百分比的
# 定位误差推导方向界。长短节相接时以较短节为准，不能借远处的大件放宽。
_RELATIVE = 0.005
_DEGREES = degrees(atan2(2 * _RELATIVE, 1))


def _read(probe: Probe, ids: dict[str, str], ordered: set[str], design: Record) -> Record:
    parts = design["parts"]
    if set(parts) - ids.keys() or len({ids[k] for k in parts}) != len(parts):
        raise ValueError("有节段缺失、重复或未唯一绑定")
    names = [ids[k] for k in parts]
    points = np.stack(
        [
            endpoints(probe, ids[key], np.asarray(axis), ordered=key in ordered)
            for key, axis in zip(parts, design["axes"], strict=True)
        ]
    )
    row = _summarize(parts, points)
    row.update(instances=names, joints=contacts(probe, names, points), issues=[])
    for i, item in enumerate(row["joints"]):
        joint = f"{parts[i]}→{parts[i + 1]}"
        if item["relative"] > _RELATIVE:
            row["issues"].append(
                f"{joint} 未在端部相接，节心偏差 {item['offset']:.6g}、端区表面间隙 {item['gap']:.6g}"
            )
        angle, target = row["angles"][i], design["angles"][i]
        if abs(angle - target) > _DEGREES:
            row["issues"].append(f"{joint} 折角 {angle:.5g}°，应为 {target:.5g}°")
        ratio, target = row["ratios"][i], design["ratios"][i]
        if abs(ratio / target - 1) > _RELATIVE:
            row["issues"].append(f"{joint} 后节长/前节长为 {ratio:.6g}，应为 {target:.6g}")
    for key, actual, target in zip(parts, row["axes"], design["axes"], strict=True):
        deviation = _angle(np.asarray(actual), np.asarray(target))
        if deviation > _DEGREES:
            row["issues"].append(f"{key} 从近到远的有向轴偏转 {deviation:.5g}°")
    return row


def chain_report(spec: Record, plan: Record, targets: Structure) -> Record:
    """对实际网格逐节重建折线。所有链共用一次尺度校准，禁止按每段独立归一。"""
    return _report(spec, plan, chain_evidence(plan, targets))


def _report(spec: Record, plan: Record, design: Record) -> Record:
    result: Record = dict(chains=[], issues=[i["reason"] for i in design["issues"]])
    if result["issues"] or not design["chains"]:
        return result
    ids = chain_instances(spec, plan)
    ordered = {j["child"] for j in plan.get("joints", []) if j.get("end") in {"start", "end"}}
    probe = Probe(spec)
    expected: dict[str, float] = {}
    votes: dict[str, float] = {}
    for path in design["chains"]:
        try:
            row = _read(probe, ids, ordered, path)
        except (ValueError, np.linalg.LinAlgError) as exc:
            result["issues"].append(f"{'→'.join(path['parts'])} 无法量测 · {exc}")
            continue
        for key, length, goal in zip(row["parts"], row["lengths"], path["lengths"], strict=True):
            expected[key] = goal
            votes[key] = length / goal
        result["chains"].append(row)
    if votes:
        scale = median(votes.values())
        result["scale"] = scale
        for row in result["chains"]:
            for key, length in zip(row["parts"], row["lengths"], strict=True):
                goal = scale * expected[key]
                if abs(length / goal - 1) > _RELATIVE:
                    row["issues"].append(f"{key} 节长 {length:.6g}，统一尺度下应为 {goal:.6g}")
            row["targetLength"] = scale * sum(expected[k] for k in row["parts"])
            result["issues"].extend(row["issues"])
    return result


def fit_chains(
    task: CreativeSession,
    spec: Record,
    plan: Record,
    targets: Structure,
    *,
    book: Record | None = None,
) -> Record:
    """首端为固定锚点。原稿无需修正或存在身份、变换冲突时不进行装配。"""
    if not plan.get("chains") or any(spec.get(key) for key in ("motions", "seams", "forks")):
        return spec
    design = chain_evidence(plan, targets)
    if design["issues"]:
        return spec
    # 正常链只测一次局部端区；只有已解出非空变换的候选才支付全量复检的成本。
    prior = _report(spec, plan, design)
    if not prior["issues"]:
        return spec
    # 复测依赖核心检查器，检查器也会调用本模块的纯读接口，延迟导入求解阶段。
    from toolkits.studio_chat.craft_articulation_fit import assemble

    return assemble(task, spec, plan, targets, design["chains"], prior, book)
