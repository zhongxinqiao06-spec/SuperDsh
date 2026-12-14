"""将独立预审的有向区间应用到最终实例。按冻结身份量测，不能靠重排构件或全局缩放过关。"""

from math import exp, isfinite, log

import numpy as np

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_expectations import Dimension
from toolkits.studio_chat.craft_ratio_solver import _nearest
from toolkits.studio_chat.craft_requirements import _length
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha

# 解析设计值仍按原 1e-8 比较。真实网格的边界容差另计，最大仅放行万分之一相对误差。
_MAX_ROUNDING = 1e-4


def _rows(book: Record, forms: list[Record]) -> dict[str, list[Record]]:
    groups: dict[str, list[Record]] = {}
    for row in forms:
        groups.setdefault(row["id"], []).append(row)
    result: dict[str, list[Record]] = {}
    for key, refs in book["bindings"].items():
        if (
            refs
            and len(set(refs)) == len(refs)
            and all(len(groups.get(k, [])) == book["counts"].get(k) for k in refs)
        ):
            result[key] = [row for k in refs for row in groups[k]]
    return result


def _limits(rel: Record, groups: dict[str, list[Record]]) -> tuple[float, float]:
    # 同角色只比同件，跨角色由极值对覆盖所有组合，避免二次展开。
    left, right = rel["left"], rel["right"]

    def read(key: str, dim: Dimension) -> list[float]:
        if dim == "length":
            return [groups[key][0]["totalLength"]]
        return [_length(row["size"], dim) for row in groups[key]]

    a = read(left, rel["dim"])
    b = read(right, rel["ref"])
    if any(not isfinite(x) or x <= 0 for x in (*a, *b)):
        raise ValueError("尺寸退化")
    if left == right:
        ratios = [x / y for x, y in zip(a, b, strict=True)]
        return min(ratios), max(ratios)
    return min(a) / max(b), max(a) / min(b)


def verify_measures(book: Record, forms: list[Record], chains: Record | None = None) -> Record:
    """逐条复算已审比例。缺件或身份歧义时拒绝给出伪数值。"""
    groups = _rows(book, forms)
    ids = [row["instance"] for row in forms]
    if len(set(ids)) != len(ids):
        groups = {}
    # 只用网格复测的轴长。按冻结的设计身份逐项对齐，不能把投影长度或设计长度回填。
    for role, parts in book.get("chains", {}).items():
        rows = [c for c in (chains or {}).get("chains", []) if c["parts"] == parts]
        if role not in groups or len(rows) != 1 or [r["id"] for r in groups[role]] != parts:
            groups.pop(role, None)
        else:
            groups[role] = [{"totalLength": rows[0]["totalLength"]}]
    checks = []
    issues = []
    for rel in book["ratios"]:
        lo, hi = rel["low"], rel["high"]
        name = f"{rel['left']}.{rel['dim']} ÷ {rel['right']}.{rel['ref']}"
        item: Record = {"rule": name, "low": lo, "high": hi, "state": "unverified"}
        checks.append(item)
        try:
            a, b = _limits(rel, groups)
        except (KeyError, ValueError):
            issues.append(f"{name} 缺少唯一可量测的展开身份或有效尺寸")
            continue
        # 记录原始越界量，离散化边界值不能冒充精确相等。
        deviation = max(0.0, (lo - a) / lo, (b - hi) / hi)
        state = (
            "outside"
            if deviation > _MAX_ROUNDING
            else "boundary"
            if deviation > 1e-8
            else "satisfied"
        )
        item.update(minimum=a, maximum=b, state=state, relativeError=deviation)
        if state == "outside":
            issues.append(f"{name} 实测 {a:.6g}~{b:.6g}，独立预审区间 [{lo:g},{hi:g}]")
    return {"checks": checks, "issues": issues, "maxRelativeRounding": _MAX_ROUNDING}


def verify_rest_shape(source: Record, final: Record) -> Record:
    """按冻结的实例逐面验证静止网格，允许整体等比缩放和平移，布景、光照和材质变化不影响结果。"""
    initial, old = prepare_rest(source)
    scene, new = prepare_rest(final)
    indices = {o.id: i for i, o in enumerate(scene.objects)}
    before = []
    after = []
    for i, obj in enumerate(initial.objects):
        if obj.id not in indices:
            raise ValueError(f"布景后主体实例丢失 {obj.id}")
        j = indices[obj.id]
        start, end = np.searchsorted(old.owner, [i, i + 1])
        left = old.triangles[start:end]
        start, end = np.searchsorted(new.owner, [j, j + 1])
        right = new.triangles[start:end]
        if left.shape != right.shape or not len(left):
            raise ValueError(f"布景后主体面数变化 {obj.id}")
        before.append(left)
        after.append(right)
    a = np.concatenate(before).reshape(-1, 3).astype(float)
    b = np.concatenate(after).reshape(-1, 3).astype(float)
    extent = float(np.ptp(a, axis=0).max())
    destination = float(np.ptp(b, axis=0).max())
    if min(extent, destination) <= 0:
        raise ValueError("布景后主体网格退化")
    scale = destination / extent
    error = float(np.max(abs((a - a.mean(axis=0)) * scale - (b - b.mean(axis=0))))) / destination
    if not isfinite(error) or error > 1e-5:
        raise ValueError(f"布景后静止造型或接合发生变化，相对误差 {error:.6g}")
    return {
        "instances": len(before),
        "scale": scale,
        "relativeError": error,
        "scene": sha(encode(final)),
    }


def _adjust(book: Record, forms: list[Record], spec: Record, plan: Record) -> Record:
    # 变量取各实际实例的世界轴对数缩放。活动边界用差分约束投影，
    # 一次联合所有角色，固定轴用同一个零变量，避免逐件裁剪破坏前一条规则。
    scene, geo = prepare_rest(spec)
    objects = {o.id: (i, o) for i, o in enumerate(scene.objects)}
    locked = {m["id"] for m in plan["members"] if m.get("endFit") or m.get("joint") == "insert"}
    locked.update(j["parent"] for j in plan.get("joints", []) if j["child"] in locked)
    groups = _rows(book, forms)
    edges: dict[tuple[int, int], float] = {}
    axes: dict[str, dict[str, int]] = {}
    weights = [0.0]

    def limit(i: int, j: int, value: float) -> None:
        if i == j:
            if value < -1e-8:
                raise ValueError("冻结轴无法满足该约束")
            return
        edges[i, j] = min(edges.get((i, j), value), value)

    for row in forms:
        instance = row["instance"]
        _, obj = objects[instance]
        size = row["size"]
        if min(size) <= 0:
            raise ValueError("退化的三边不可校正")
        indices = [0, 0, 0]
        # 无法保证局部坐标与世界轴一致时锁定整件。阵列原型不可逐实例强行改形。
        if row["id"] not in locked and book["counts"][row["id"]] == 1 and not any(obj.rotation):
            tied: dict[float, int] = {}
            for i, t in enumerate(row["target"]):
                if t not in tied:
                    tied[t] = len(weights)
                    weights.append(1.0 / row["target"].count(t))
                    limit(tied[t], 0, log(1.2))
                    limit(0, tied[t], log(1.2))
                indices[i] = tied[t]
        order = sorted(range(3), key=size.__getitem__)
        for i, j in zip(order[:-1], order[1:], strict=True):
            limit(indices[i], indices[j], log(size[j] / size[i]))
        axes[instance] = {
            **dict(zip("xyz", indices, strict=True)),
            "min": indices[order[0]],
            "max": indices[order[-1]],
        }
    for r in book["ratios"]:
        for a in groups[r["left"]]:
            for b in groups[r["right"]]:
                if r["left"] == r["right"] and a is not b:
                    continue
                q = _length(a["size"], r["dim"]) / _length(b["size"], r["ref"])
                i, j = axes[a["instance"]][r["dim"]], axes[b["instance"]][r["ref"]]
                limit(i, j, log(r["high"] / q))
                limit(j, i, log(q / r["low"]))
    if not edges:
        return spec
    point = _nearest([0.0] * len(weights), weights, edges)
    pieces = []
    for item in spec["objects"]:
        key = item["id"]
        if key in axes:
            gain = np.array([exp(point[axes[key][a]]) for a in "xyz"])
            if np.max(abs(gain - 1)) > 1e-9:
                idx, part = objects[key]
                v = geo.triangles[geo.owner == idx].reshape(-1, 3).astype(float)
                center = (v.max(0) + v.min(0)) / 2
                item = {
                    **item,
                    "position": (center + (np.asarray(part.position) - center) * gain).tolist(),
                    "scale": (np.asarray(part.scale) * gain).tolist(),
                }
        pieces.append(item)
    return {**spec, "objects": pieces}


def fit_measures(
    task: CreativeSession, spec: Record, plan: Record, targets: Structure, book: Record
) -> Record:
    """只修可独立缩放的实测尺寸。候选须经网格复算和已通过项保护，失败不修改原稿。"""
    if (
        not book["ratios"]
        or plan.get("chains")
        or any(b.fused for b in targets.branches)
        or any(m.get("continuous") for m in plan["members"])
        or any(spec.get(k) for k in ("arrays", "motions", "seams", "forks"))
        or any(f.cavity != "none" for f in targets.forms)
    ):
        return spec
    try:
        # 常见的合格件只扫描一次静止网格包络，避免提前重复切片、接合和支承复核。
        if plan.get("identity"):
            scene, geo = prepare_rest(spec)
            aliases = {name: m["id"] for m in plan["identity"] for name in m["instances"]}
            bounds = []
            for i, obj in enumerate(scene.objects):
                if obj.id not in aliases or aliases[obj.id] not in book["counts"]:
                    continue
                start, end = np.searchsorted(geo.owner, [i, i + 1])
                if start < end:
                    box = np.ptp(geo.triangles[start:end].reshape(-1, 3).astype(float), axis=0)
                    bounds.append(dict(id=aliases[obj.id], instance=obj.id, size=box.tolist()))
            if not verify_measures(book, bounds)["issues"]:
                return spec
        prior = measure_core(spec, plan, targets)
        before = verify_measures(book, prior["forms"])
        if not before["issues"] or any(i["state"] == "unverified" for i in before["checks"]):
            return spec
        trial = _adjust(book, prior["forms"], spec, plan)
        current = measure_core(trial, plan, targets)
        after = verify_measures(book, current["forms"])
        ok = not after["issues"] and set(current["issues"]) <= set(prior["issues"])
        task.save(
            "measure-fit",
            dict(
                before=before,
                after=after,
                adopted=ok,
                source=sha(encode(spec)),
                candidate=sha(encode(trial)),
            ),
        )
        return trial if ok else spec
    except ValueError as exc:
        task.save("measure-fit", dict(adopted=False, reason=str(exc)[:220]))
        return spec
