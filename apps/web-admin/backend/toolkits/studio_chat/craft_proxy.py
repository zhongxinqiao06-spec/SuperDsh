"""结构预建模。仅比较同一设计下的骨架候选，不替代真实三角面和多机位复核。"""

from itertools import combinations, pairwise
from math import acos, degrees, isfinite

import numpy as np

from toolkits.studio_chat.craft_proxy_depth import Body, Vector, body, visibility
from toolkits.studio_chat.craft_rig_geometry import separation
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _allowed(plan: Record, targets: Structure) -> set[frozenset[str]]:
    # 允许装配接点占用局部空间。若声明中间构件，只豁免经它直接接触的两对。
    pairs: set[frozenset[str]] = set()
    for m in plan["members"]:
        if m.get("parent") and m.get("joint") in {"touch", "inside", "insert"}:
            pairs.add(frozenset((m["id"], m["parent"])))
    for j in plan.get("joints", []):
        path = [j["child"], j["parent"]]
        if j.get("via"):
            path.insert(1, j["via"])
        pairs.update(frozenset(pair) for pair in pairwise(path))
    for support in targets.supports:
        pairs.update(frozenset((support.load, b)) for b in support.bases)
    for branch in targets.branches:
        pairs.update(frozenset((branch.root, b)) for b in branch.arms)
    for c in plan.get("chains", []):
        pairs.update(frozenset(pair) for pair in pairwise(c["parts"]))
    return pairs


def _capsule(b: Body) -> tuple[Vector, float]:
    # 取中央连续站带，按最窄处缩径，轴线再向内缩去两端的球头。
    # 只有实心内核发生显著交叠时报警，薄尖端、斜切和近贴由正式网格判断。
    stations = b.profile[:, 0]
    edges = (stations[:-1] + stations[1:]) / 2
    lo = int(np.searchsorted(edges, 0.15))
    hi = int(np.searchsorted(edges, 0.85, side="right"))
    radius = min(0.75 * b.width * float(b.profile[lo : hi + 1, 1].min()), 0.25 * b.length)
    shift = b.axis * (0.15 * b.length + radius)
    return np.stack((b.start + shift, b.end - shift)), radius


def _inspect_chain(
    c: Record, bodies: dict[str, Body], errors: dict[str, tuple[float, str]]
) -> Record:
    names = c["parts"]
    if not all(k in bodies for k in names):
        raise ValueError("关节链缺少可测量的实体")
    path = [bodies[k] for k in names]
    length = sum(b.length for b in path)
    reach = float(np.linalg.norm(path[-1].end - path[0].start))
    angles = []
    for i, (a, b) in enumerate(pairwise(path)):
        gap = float(np.linalg.norm(a.end - b.start)) / min(a.length, b.length)
        angle = degrees(acos(min(1.0, max(-1.0, float(a.axis @ b.axis)))))
        angles.append(round(angle, 4))
        token = names[i] + "→" + names[i + 1]
        if gap > 0.005:
            errors["gap." + token] = (gap, f"{token} 的接点相差短节的 {gap:.1%}，需共用世界锚点")
        # 尖角同时要求相邻段向外伸展的净跨度很低，避免把等长的常规屈曲或多段弧线当作折返。
        near_reach = float(np.linalg.norm(a.length * a.axis + b.length * b.axis)) / (
            a.length + b.length
        )
        if angle >= 150 and near_reach < 0.4:
            # 明示且实算相符的折角由设计者决定，是否碰撞仍需检查。
            specified = c.get("angles")
            if not specified or abs(specified[i] - angle) > 1e-6:
                errors["fold." + token] = (
                    1 - near_reach,
                    f"{token} 折返 {angle:.1f}°，两节净跨度仅占累计长度的 {near_reach:.1%}，请复核端点与弯曲方向",
                )
    return dict(
        parts=list(names), length=length, reach=reach, reachRatio=reach / length, angles=angles
    )


def _supports(
    targets: Structure,
    bodies: dict[str, Body],
    solid: set[str],
    faults: dict[str, tuple[float, str]],
) -> None:
    # 只检查明确声明的下托。将支撑轴线裁剪到受载件 XZ 的最大投影范围（膨胀横截面后）。
    # 若裁剪后整个支撑连最低边都在受载件中心之上，端头很可能装反。倾覆与净空由正式网格判。
    for s in targets.supports:
        if s.load not in solid:
            continue
        obj = bodies[s.load]
        for key in s.bases:
            if key not in solid:
                continue
            base = bodies[key]
            pad = np.linalg.norm(base.sides * base.radii[:, None], axis=0)
            margin = pad + np.linalg.norm(obj.sides * obj.radii[:, None], axis=0)
            low, high = 0.0, base.length
            for axis in (0, 2):
                x, y = sorted((obj.start[axis], obj.end[axis]))
                left = x - margin[axis] - base.start[axis]
                right = y + margin[axis] - base.start[axis]
                if abs(base.axis[axis]) < 1e-10:
                    if not left <= 0 <= right:
                        low = high + 1
                        break
                else:
                    a, b = sorted((left / base.axis[axis], right / base.axis[axis]))
                    low, high = max(low, a), min(high, b)
            if low > high:
                continue
            bottom = base.start[1] + min(base.axis[1] * low, base.axis[1] * high) - pad[1]
            above = float((bottom - (obj.start[1] + obj.end[1]) / 2) / obj.length)
            if above > 0.05:
                faults["support." + key + "." + s.load] = (
                    above,
                    f"{key} 在 {s.load} 投影范围内仅接近其上半部，需从下方承托",
                )


def probe_proxy(plan: Record, targets: Structure, parts: Record) -> Record:
    """在 X 右、Y 上、Z 朝前的世界系测量骨架。只处理单实例核心，空腔和嵌套关系留给专用求解。"""
    members = {m["id"]: m for m in plan["members"]}
    if any(f.id not in members for f in targets.forms):
        raise ValueError("核心目标缺少对应装配成员")
    needed = {f.id: f for f in targets.forms if (members[f.id].get("count") or 1) == 1}
    if not needed or not needed.keys() <= parts.keys():
        raise ValueError(f"缺少可测单件骨架 {sorted(needed.keys() - parts.keys())}")
    bodies = {key: body(needed[key], parts[key]) for key in sorted(needed)}
    solid = {
        k
        for k, f in needed.items()
        if f.cavity == "none"
        and members[k].get("profile") not in {"sheet", "ring", "basin", "vessel"}
        and members[k].get("joint") != "inside"
    }
    seen, sizes, blockers = visibility(bodies, solid)
    faults: dict[str, tuple[float, str]] = {}
    _supports(targets, bodies, solid, faults)
    chains = [_inspect_chain(c, bodies, faults) for c in plan.get("chains", [])]
    pairs = _allowed(plan, targets)
    capsules = {k: _capsule(bodies[k]) for k in sorted(solid)}
    collisions = []
    for a, b in combinations(capsules, 2):
        if frozenset((a, b)) in pairs:
            continue
        pa, ra = capsules[a]
        pb, rb = capsules[b]
        if ra + rb <= 1e-12 or np.any(
            (pa.min(axis=0) > pb.max(axis=0) + ra + rb)
            | (pb.min(axis=0) > pa.max(axis=0) + ra + rb)
        ):
            continue
        distance, _ = separation(pa, pb)
        depth = 1 - distance / (ra + rb)
        if depth > 0.2:
            collisions.append(dict(parts=[a, b], penetration=depth))
            faults["collision." + a + "." + b] = (
                depth,
                f"{a} 与 {b} 的非邻接内核穿插 {depth:.1%}，需错开位置",
            )
    quality = []
    visible: Record = {}
    for key, rates in seen.items():
        if members[key].get("joint") in ("inside", "insert") or needed[key].cavity != "none":
            continue
        reliable = [r for r in rates if r is not None]
        if len(reliable) < 2:
            continue
        best = max(reliable)
        visible[key] = best
        quality.append(0.6 * best + 0.4 * sum(reliable) / len(reliable))
        if best < 0.08 and (members[key].get("show") or any(key in c["parts"] for c in chains)):
            other = sorted({k for k in blockers[key] if k})
            faults["occluded." + key] = (
                1 - best,
                f"{key} 在可测机位最佳可见率仅 {best:.1%}，主要遮挡件 {other}",
            )
    # 无证据不能充当满分。比较须同时核对逐项指标，不能仅按总分排序。
    raw = (sum(quality) / len(quality) if quality else 0.0) * 100
    return dict(
        parts=list(bodies),
        issues=[msg for _, msg in faults.values()],
        faults={k: v[0] for k, v in faults.items()},
        score=round(raw / (1 + sum(v[0] for v in faults.values())), 5),
        chains=chains,
        collisions=collisions,
        visibility=seen,
        best=visible,
        projectedPixels=sizes,
        blockers=blockers,
    )


def prefer_proxy(before: Record, after: Record) -> bool:
    """同身份重建只在无新增问题、旧阻塞不加重、没有牺牲原可辨件且有可测改善时采纳。"""
    if not before.get("parts") or before["parts"] != after.get("parts"):
        return False
    if not all(isfinite(r["score"]) and 0 <= r["score"] <= 100 for r in (before, after)):
        return False
    old, new = before["faults"], after["faults"]
    if any(k not in old or v > old[k] + 1e-6 for k, v in new.items()):
        return False
    if any(after["best"].get(k, -1) < v - 0.15 for k, v in before["best"].items()):
        return False
    # 一旦原有可测件在重建后缩成无法判断的像素，禁止靠丢样消除遮挡。
    if any(
        v > 0.5 and (after["visibility"][k][0] or 0) < 0.15
        for k, rates in before["visibility"].items()
        if (v := rates[0]) is not None and k in before["best"]
    ):
        return False
    return len(new) < len(old) or after["score"] > before["score"] + 0.25
