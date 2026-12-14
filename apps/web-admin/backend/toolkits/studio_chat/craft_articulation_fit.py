"""根据已验算的节段设计制作局部装配候选，按原身份、接触、承重与角色区间共同复验。"""

from copy import deepcopy
from itertools import combinations
from statistics import median

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_joint_probe import Probe, joint_regressions
from toolkits.studio_chat.craft_measures import verify_measures
from toolkits.studio_chat.craft_multijoint import _semantic_veto
from toolkits.studio_chat.craft_spatial_solve import _bearings, _constraints
from toolkits.studio_chat.craft_spatial_solve_graph import _margin
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_contacts import _Array
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.scene_radial import _euler
from toolkits.studio_chat.workspace import encode, sha


def _transform(obj: Record, current: _Array, goal: _Array, axis: _Array, direction: _Array) -> None:
    """绕实测近端作最短旋转，保留绕轴扭转与横截面。只允许局部长轴方向上的伸缩。"""
    old_length = float(np.linalg.norm(current[1] - current[0]))
    ratio = float(np.linalg.norm(goal[1] - goal[0])) / old_length
    if (
        not 1 / 1.2 <= ratio <= 1.2
        or np.max(np.linalg.norm(goal - current, axis=1)) > 0.35 * old_length
    ):
        raise ValueError(f"{obj['id']} 的端点位移或节长变化过大，请按给定端点重建")
    old = _rotation(obj.get("rotation", [0, 0, 0])).astype(float)
    # Rodrigues 的向量形式，端点位移上限已排除对向奇点。
    x, y, z = np.cross(axis, direction)
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    turn = np.eye(3) + skew + skew @ skew / (1 + float(axis @ direction))
    local = old.T @ (current[0] - obj["position"])
    if abs(ratio - 1) > 1e-6:
        projections = abs(old.T @ axis)
        j = int(np.argmax(projections))
        if projections[j] < 1 - 1e-6:
            raise ValueError(f"{obj['id']} 的长轴不与本地缩放轴重合")
        scale = list(obj.get("scale", [1, 1, 1]))
        scale[j] *= ratio
        local[j] *= ratio
        obj["scale"] = scale
    if np.linalg.norm(skew) > 1e-6:
        obj["rotation"] = _euler(turn @ old)
    obj["position"] = (goal[0] - turn @ old @ local).tolist()


def _place(
    spec: Record, design: list[Record], measured: list[Record], fixed: set[str]
) -> tuple[Record, set[str]]:
    if len(design) != len(measured):
        raise ValueError("缺少完整的实测链")
    # 只使用固定首节定标。不允许用错误的末节拉动整条链或分别归一每一侧。
    units = [r["lengths"][0] / d["lengths"][0] for d, r in zip(design, measured, strict=True)]
    unit = median(units)
    if any(abs(x / unit - 1) > 0.005 for x in units):
        raise ValueError("多链的首节尺度冲突")
    candidate = deepcopy(spec)
    objects = {item["id"]: item for item in candidate["objects"]}
    changed: set[str] = set()
    protected = {key for row in measured if not row["issues"] for key in row["instances"]}
    for target, source in zip(design, measured, strict=True):
        if not source["issues"]:
            continue
        origin = np.asarray(source["endpoints"][0][0])
        for i, key in enumerate(source["instances"]):
            current = np.asarray(source["endpoints"][i])
            goal = origin + unit * np.asarray(target["endpoints"][i])
            if np.allclose(current, goal, atol=1e-6 * source["lengths"][i], rtol=0):
                continue
            if key in fixed or key in protected or key in changed or key not in objects:
                raise ValueError(f"{key} 已受其他装配约束保护")
            _transform(
                objects[key],
                current,
                goal,
                np.asarray(source["axes"][i]),
                np.asarray(target["axes"][i]),
            )
            changed.add(key)
    return candidate, changed


def _separated(
    spec: Record, candidate: Record, changed: set[str], requested: set[frozenset[str]]
) -> None:
    """排除与旁件或链内非邻接节段意外相交。仅验证静态装配，没有运动扫掠假设。"""
    old = Probe(spec)
    new = Probe(candidate)
    for a, b in combinations(sorted(new.items), 2):
        if not changed.intersection((a, b)) or frozenset((a, b)) in requested:
            continue
        left, right = new.shell(a), new.shell(b)
        if np.any(left.high < right.low) or np.any(right.high < left.low):
            continue
        v = new.vector(a, b, "body")
        d = float(np.linalg.norm(v))
        threshold = 1e-5 * min(left.size, right.size)
        if (
            d <= threshold
            or min(_margin(left, right, v / d), _margin(old.shell(a), old.shell(b), v / d))
            < threshold
        ):
            raise ValueError(f"{a} 与 {b} 缺少独立分离证据")


def _preserve(before: Record, after: Record, book: Record | None) -> None:
    if (
        after["articulation"]["issues"]
        or not set(after["issues"]) < set(before["issues"])
        or before["identity"] != after["identity"]
        or before["core"] != after["core"]
        or _semantic_veto(before["semantic"], after["semantic"])
        or _bearings(before) - _bearings(after)
        or before["joints"]["unverified"]
        or after["joints"]["unverified"]
        or joint_regressions(before["joints"], after["joints"])
    ):
        raise ValueError("候选未完整闭合或破坏了已有形态、接触、支撑证据")
    for prior_chain, current_chain in zip(
        before["articulation"]["chains"], after["articulation"]["chains"], strict=True
    ):
        anchor = prior_chain["endpoints"][0][0]
        actual = current_chain["endpoints"][0][0]
        if np.linalg.norm(np.subtract(anchor, actual)) > 1e-5 * prior_chain["lengths"][0]:
            raise ValueError("重编译后的首端锚点发生了漂移")
    if book and book.get("ratios"):
        prior, current = [
            verify_measures(book, report["forms"], report["articulation"])["checks"]
            for report in (before, after)
        ]
        for old, item in zip(prior, current, strict=True):
            if item["state"] in {"outside", "unverified"} and (
                old["state"] not in {"outside", "unverified"}
                or item.get("relativeError", float("inf")) > old.get("relativeError", float("inf"))
            ):
                raise ValueError(f"{item['rule']} 的原有区间约束退化")


def assemble(
    task: CreativeSession,
    spec: Record,
    plan: Record,
    targets: Structure,
    design: list[Record],
    prior: Record,
    book: Record | None,
) -> Record:
    """只有冻结设计、真实端点及已有约束全部通过才采纳，不向模型追加请求。"""
    selected = spec
    log: Record = dict(adopted=False)
    try:
        log["before"] = prior
        links, fixed, _ = _constraints(spec, plan, targets, frozenset())
        if not links:
            raise ValueError("没有可独立变换的已验证连接")
        candidate, changed = _place(spec, design, prior["chains"], fixed)
        if not changed:
            return spec
        log["changed"] = sorted(changed)
        _separated(spec, candidate, changed, {frozenset((a, b)) for a, b, _ in links})
        before = measure_core(spec, plan, targets)
        after = measure_core(candidate, plan, targets)
        log["after"] = after["articulation"]
        _preserve(before, after, book)
        log.update(adopted=True, trial=sha(encode(candidate)))
        selected = candidate
    except (ValueError, np.linalg.LinAlgError) as exc:
        log["reason"] = str(exc)[:230]
    task.save("articulation-original", spec)
    task.save("articulation-fit", {**log, "original": sha(encode(spec))})
    return selected
