"""按 Flash 指定的手部目标在语义角度空间内进行有界阻尼最小二乘，保持骨长和角色不变。"""

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_pose import Pose, pose_body, pose_frames, pose_probe
from toolkits.studio_chat.humanmake_support import support

type _Array = NDArray[np.float64]


def _parameters(pose: Pose, contacts: dict[str, str], hands: set[str]) -> tuple[list[str], _Array]:
    # 每项依次为字段、允许偏离原稿的度数及软偏好尺度。联动双腿时同时约束鞋底落差。
    limits = [("bend", 50, 25), ("lean", 25, 15), ("turn", 55, 30)]
    lower = any(k.startswith(("foot.", "knee.")) for k in contacts.values())
    for suffix, name in (("L", "left."), ("R", "right.")):
        if "hand." + suffix in contacts:
            limits.extend(
                [
                    (name + "forward", 110, 55),
                    (name + "raiseSide", 100, 45),
                    (name + "swivel", 120, 65),
                    (name + "elbow", 130, 65),
                    (name + "wrist", 45, 25),
                ]
            )
        if "hand." + suffix in hands:
            limits.append((name + "palm", 125, 65))
        if lower:
            limits.extend(
                [
                    (name + "hip", 110 if hands else 70, 32),
                    (name + "spread", 24, 12),
                    (name + "knee", 95, 42),
                    (name + "ankle", 55, 28),
                ]
            )
    rows = []
    for key, change, scale in limits:
        parts = key.split(".")
        value = (
            getattr(pose, parts[0])
            if len(parts) == 1
            else getattr(getattr(pose, parts[0]), parts[1])
        )
        kind = type(pose) if len(parts) == 1 else type(pose.left)
        bound = kind.model_fields[parts[-1]].metadata
        low = next(m.ge for m in bound if hasattr(m, "ge"))
        high = next(m.le for m in bound if hasattr(m, "le"))
        rows.append([value, max(low, value - change), min(high, value + change), scale])
    return [row[0] for row in limits], np.asarray(rows, float).T


def _candidate(pose: Pose, keys: list[str], values: _Array) -> Pose:
    data = pose.model_dump()
    for key, value in zip(keys, values, strict=True):
        if "." in key:
            side, prop = key.split(".")
            data[side][prop] = float(value)
        else:
            data[key] = float(value)
    return Pose.model_validate(data)


def _landmarks(
    rig: Record, pose: Pose, grips: dict[str, list[float]], contacts: dict[str, str]
) -> tuple[dict[str, _Array], Record]:
    """按蒙皮求出指腹最近对，将夹持中心反算到腕骨坐标；IK 内层仅做刚体变换。"""
    _, joints = pose_body(np.asarray(rig["vertices"], float), rig, pose)
    frames = pose_frames(rig, pose)
    local, log = {}, {}
    for source, point in grips.items():
        suffix = source[-2:]
        wrist = frames["wrist" + suffix]
        f = frames[contacts[source]]
        target = f[:3, :3] @ point + f[:3, 3]
        center, thumb, index = [
            np.asarray(joints[k + suffix]) for k in ("grip", "thumbTip", "indexTip")
        ]
        local[source] = wrist[:3, :3].T @ (center - wrist[:3, 3])
        log[source] = dict(
            target=target.tolist(),
            point=center.tolist(),
            thumb=thumb.tolist(),
            index=index.tolist(),
            gapCm=float(np.linalg.norm(thumb - index)) * 10,
            errorCm=float(np.linalg.norm(center - target)) * 10,
        )
    return local, log


def _balanced(stance: Record) -> bool:
    """初次求解和已验收参数重放须经过相同的支撑限制。"""
    return bool(
        stance["supportOverflowCm"] <= 2
        and stance["soleGapCm"] <= 2
        and stance["supportTiltDeg"] <= 12
        and stance["torsoThighMarginCm"] >= -2.5
        and min(stance["ankleSeparationCm"], stance["kneeSeparationCm"]) >= 10
        and stance["armShinMarginCm"] >= -2.5
    )


def solve_contacts(
    rig: Record,
    pose: Pose,
    contacts: dict[str, str],
    *,
    grips: dict[str, list[float]] | None = None,
) -> tuple[Pose, Record]:
    """手掌到指定鞋面、膝或肩部的近似逆解。只接受实测改善且不损伤双脚相对落地的方案。"""
    allowed = {k + "." + s for k in ("foot", "knee", "shoulder") for s in ("L", "R")}
    if (
        not isinstance(contacts, dict)
        or contacts.keys() - {"hand.L", "hand.R"}
        or any(not isinstance(k, str) or k not in allowed for k in contacts.values())
    ):
        raise ValueError("仅可指定左右手到左右鞋面、膝、肩的接触目标")
    contacts = dict(sorted(contacts.items()))
    if grips is None:
        grips = {}
    if (
        not isinstance(grips, dict)
        or grips.keys() - contacts.keys()
        or any(
            not contacts[k].startswith("foot.")
            or not isinstance(point, list)
            or len(point) != 3
            or any(type(v) not in (int, float) or not -100 <= v <= 100 for v in point)
            for k, point in grips.items()
        )
    ):
        raise ValueError("夹持目标必须绑定已指定的足部，采用有限的三维静止坐标")
    if not contacts:
        return pose, dict(beforeCm={}, afterCm={}, adopted=False, iterations=0)
    work = pose.model_copy(deep=True)
    local: dict[str, _Array] = {}
    initial: Record = {}
    if grips:
        for source in grips:
            side = work.left if source.endswith("L") else work.right
            side.pinch = 1.0
        local, _ = _landmarks(rig, work, grips, contacts)
        _, initial = _landmarks(rig, pose, grips, contacts)
    keys, table = _parameters(work, contacts, set(grips))
    original, low, high, scales = table
    heads = {k: np.asarray(v, float) for k, v in zip(rig["names"], rig["bone_heads"], strict=True)}

    # 工具重绘已完成的静态抓握时，不能再次优化而改变已复核的姿势或绑定。
    if initial and set(initial) == set(contacts) and pose == work:
        distances = {k: g["errorCm"] for k, g in initial.items()}
        frames0 = pose_frames(rig, pose)
        stance0 = support(frames0, heads, [])
        if (
            max(distances.values()) < 3
            and _balanced(stance0)
            and all(frames0[k][1, 1] > 0 for k in set(contacts.values()))
        ):
            return pose, dict(
                beforeCm=distances,
                afterCm=distances,
                trialCm=distances,
                grips=initial,
                support=stance0,
                trialSupport=stance0,
                adopted=True,
                iterations=0,
                soleOrientationValid=True,
                soleGapBeforeCm=stance0["soleGapCm"],
                soleGapAfterCm=stance0["soleGapCm"],
                metric="fingertip-skin-cm",
                reason="原姿态已满足抓点与支撑复测，保持不变",
            )

    probe = pose_probe(rig)

    def sample(values: _Array) -> tuple[_Array, dict[str, float], float]:
        trial = _candidate(work, keys, values)
        frames = probe(trial)

        def at(name: str, offset: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> _Array:
            f = frames[name]
            return f[:3, :3] @ (heads[name] + offset) + f[:3, 3]

        gaps = {}
        residual: list[float] = []
        for source, goal in contacts.items():
            suffix = goal[-2:]
            hand = at("finger3-1" + source[-2:])
            if source in local:
                wrist = "wrist" + source[-2:]
                f, foot_frame = frames[wrist], frames[goal]
                hand = f[:3, :3] @ local[source] + f[:3, 3]
                target = foot_frame[:3, :3] @ grips[source] + foot_frame[:3, 3]
                # 腕骨应从目标上方接近，手背朝外。掌心法向由掌骨实时计算。
                sign = 1 if source.endswith("L") else -1
                a = at("finger2-1" + source[-2:]) - at(wrist)
                b = at("finger5-1" + source[-2:]) - at(wrist)
                normal = sign * np.cross(b, a)
                normal /= max(1e-8, float(np.linalg.norm(normal)))
                residual.extend(
                    [
                        0.32 * max(0.0, 0.44 - float(at(wrist)[1] - hand[1])),
                        0.31 * max(0.0, 0.60 + sign * float(normal[0])),
                        0.20 * max(0.0, float(normal[1])),
                    ]
                )
            elif goal.startswith("foot"):
                # 踝骨前方的鞋背。双掌同指一处时在鞋背左右略分离。
                x = (
                    (0.26 if source.endswith("L") else -0.26)
                    if list(contacts.values()).count(goal) > 1
                    else 0.0
                )
                target = at(goal, (x, 0.08, 0.95))
            elif goal.startswith("knee"):
                target = at("lowerleg01" + suffix, (0.0, 0.0, 0.42))
            else:
                target = at("upperarm01" + suffix, (0.0, 0.14, 0.33))
            diff = hand - target
            gaps[source] = float(np.linalg.norm(diff)) * 10.0
            residual.extend(diff)
        if local:
            metric = support(frames, heads, residual)
            residual.extend(0.09 * (values - original) / scales)
            return np.asarray(residual, float), gaps, metric["soleGapCm"] / 10
        feet = []
        for suffix in (".L", ".R"):
            foot = "foot" + suffix
            sole = [at(foot, (0.0, -0.72, z)) for z in (-0.28, 1.88)]
            feet.append(min(v[1] for v in sole))
            residual.append(2 * max(0.0, 0.15 - float(frames[foot][1, 1])))
        imbalance = float(abs(feet[0] - feet[1]))
        residual.append((feet[0] - feet[1]) * 0.95)
        residual.extend(0.15 * (values - original) / scales)
        return np.asarray(residual, float), gaps, imbalance

    x = original.copy()
    _, before, ground = sample(x)
    for source in local:
        before[source] = initial[source]["errorCm"]
    # 抓取对象相对躯干有大位移时，非目标腿首先投影至髋关节下方，
    # 消除伸展奇异点，让足底与支撑域共同决定最终跨距。
    if local:
        for suffix, prefix in (("L", "left."), ("R", "right.")):
            if "foot." + suffix not in contacts.values():
                i, j = keys.index(prefix + "hip"), keys.index(prefix + "knee")
                x[j] = max(x[j], (x[keys.index("left.knee")] + x[keys.index("right.knee")]) * 0.5)
                x[i] = max(x[i], 0.5 * x[j])
        x = np.clip(x, low, high)

    def iterate(x: _Array) -> tuple[_Array, float, int]:
        residual, distances, level = sample(x)
        cost = float(residual @ residual)
        lam = 0.002
        steps = 0
        # 参数列按当前有效区间取单侧偏导，避免在关节极限外采样。
        for _ in range(28 if local else 18):
            if not local and max(distances.values()) < 2 and level < 0.15:
                break
            steps += 1
            columns = []
            for i in range(len(x)):
                shift = 0.05 if x[i] + 0.05 <= high[i] else -0.05
                point = x.copy()
                point[i] += shift
                columns.append((sample(point)[0] - residual) / shift)
            jac = np.stack(columns, axis=1)
            accepted = False
            for _ in range(4):
                step = np.linalg.solve(jac.T @ jac + np.eye(len(x)) * lam, -jac.T @ residual)
                proposal = np.clip(x + np.clip(step, -20, 20), low, high)
                row, trial_distances, trial_level = sample(proposal)
                error = float(row @ row)
                if error + 1e-9 < cost:
                    x, residual, cost = proposal, row, error
                    distances, level = trial_distances, trial_level
                    lam = max(1e-6, lam * 0.45)
                    accepted = True
                    break
                lam *= 5
            if not accepted:
                break
        return x, cost, steps

    x, cost, steps = iterate(x)
    if local:
        # 单侧直膝、反向扭转可能形成远离目标的局部极小值。按臂长和双腿可达高度
        # 反推另一个屈膝初值；采用与首轮完全相同的约束及原稿偏好，保留代价较低者。
        _, distance, imbalance = sample(x)
        first = support(probe(_candidate(work, keys, x)), heads, [])
        if (
            max(distance.values()) > 0.8
            or imbalance > 0.15
            or first["supportOverflowCm"] > 1
            or first["supportTiltDeg"] > 8
            or min(first["armShinMarginCm"], first["torsoThighMarginCm"]) < -1.5
        ):
            seed = original.copy()

            def put(name: str, angle: float) -> None:
                idx = keys.index(name)
                seed[idx] = min(high[idx], max(low[idx], angle))

            put("bend", high[keys.index("bend")])
            reference = probe(_candidate(work, keys, seed))

            def pos(k: str) -> _Array:
                f = reference[k]
                return f[:3, :3] @ heads[k] + f[:3, 3]

            def length(a: str, b: str) -> float:
                return float(np.linalg.norm(heads[a] - heads[b]))

            target_x = float(np.mean([p[0] for p in grips.values()]))
            depth = length("spine05", "neck01")
            put("turn", float(np.degrees(np.arctan2(target_x, depth))))
            for suffix, prefix in ((".L", "left."), (".R", "right.")):
                arm, elbow, wrist, hand, hip, knee, foot = [
                    k + suffix
                    for k in (
                        "upperarm01",
                        "lowerarm01",
                        "wrist",
                        "finger3-1",
                        "upperleg01",
                        "lowerleg01",
                        "foot",
                    )
                ]
                reach = length(arm, elbow) + length(elbow, wrist) + length(wrist, hand)
                h = max(0.1, reach - float(pos(arm)[1] - pos(hip)[1]))
                z = max(0.0, depth * 0.5) if foot in contacts.values() else 0.0
                a, b = length(hip, knee), length(knee, foot)
                angle = float(
                    np.degrees(
                        np.arccos(np.clip((h * h + z * z - a * a - b * b) / (2 * a * b), -1, 1))
                    )
                )
                thigh = 0.5 * angle + float(np.degrees(np.arctan2(z, h)))
                put(prefix + "hip", thigh)
                put(prefix + "knee", angle)
                put(prefix + "ankle", angle - thigh)
                put(prefix + "spread", max(0.0, float(seed[keys.index(prefix + "spread")])))
            alt, error, n = iterate(seed)
            steps += n
            if error < cost:
                x = alt
    _, after, new_ground = sample(x)
    candidate = _candidate(work, keys, x)
    old_frames = pose_frames(rig, pose)
    new_frames = pose_frames(rig, candidate)
    upright = all(
        new_frames[k][1, 1] >= min(0.0, old_frames[k][1, 1]) - 1e-7 for k in ("foot.L", "foot.R")
    )
    log: Record = {}
    balanced = True
    if local:
        _, log = _landmarks(rig, candidate, grips, contacts)
        for source in local:
            after[source] = log[source]["errorCm"]
        stance = support(new_frames, heads, [])
        balanced = _balanced(stance)
    adopt = (
        upright
        and balanced
        and max(after.values()) < (3 if local else 10)
        and max(after.values()) < max(before.values())
        and all(v <= max(before[k], 2.0) for k, v in after.items())
        and new_ground <= max(0.5, ground + 0.1)
    )
    return (candidate if adopt else pose), dict(
        beforeCm=before,
        grips=log if adopt else initial,
        support=support(new_frames if adopt else old_frames, heads, []),
        trialSupport=support(new_frames, heads, []),
        afterCm=after if adopt else before,
        trialCm=after,
        iterations=steps,
        adopted=adopt,
        soleGapBeforeCm=ground * 10,
        soleGapAfterCm=(new_ground if adopt else ground) * 10,
        soleOrientationValid=bool(upright),
        metric="fingertip-skin-cm" if local else "bone-landmarks-cm",
        reason=(
            "已复测指腹最近对和支撑范围，待成品复核接触"
            if local
            else "关节锚点距离已改善，待实测表面接触"
        )
        if adopt
        else "未能同时改善末端距离、脚底方向与落地关系，保留原稿",
    )
