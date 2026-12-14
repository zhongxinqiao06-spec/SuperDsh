"""用与 HumanMake 成图相同的骨链验证举手方向，提供单关节的可复算修订建议。"""

from itertools import product

import numpy as np

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_design import HumanDesign
from toolkits.studio_chat.humanmake_pose import Pose, pose_probe

_FIELDS = {"L": "left", "R": "right"}


def check_lift(rise: dict[str, float], count: int, required: list[str]) -> None:
    """保留最少举手数。指定侧别时，另一只手即便抬得更高也不能代替它。"""
    if sum(rise[k] > 0 for k in _FIELDS) < count or any(rise[k] <= 0 for k in required):
        target = "、".join("pose." + _FIELDS[k] for k in required) or f"至少{count}只手"
        raise ValueError(
            f"未达到抬手意图，{target} 腕部相对本侧肩应大于零。本人左手{rise['L']}厘米，右手{rise['R']}厘米。"
        )


def probe_lift(
    rig: Record, design: HumanDesign, count: int, required: list[str], contacts: set[str]
) -> None:
    """在已解出的姿势上做前向运动学。失败时仅给 Flash 试算结果，不覆盖其姿势或接触。"""
    probe = pose_probe(rig)
    heads = dict(zip(rig["names"], rig["bone_heads"], strict=True))
    scale = design.stature / float(np.ptp(rig["vertices"][:, 1]))

    def measure(pose: Pose) -> dict[str, float]:
        frames = probe(pose)

        def height(name: str) -> float:
            frame = frames[name]
            return float(frame[1, :3] @ heads[name] + frame[1, 3])

        return {
            k: round((height("wrist." + k) - height("upperarm01." + k)) * scale, 2) for k in _FIELDS
        }

    rise = measure(design.pose)
    try:
        check_lift(rise, count, required)
    except ValueError as exc:
        if not required:
            raise
        feedback = str(exc)
    else:
        return

    # 从小到大试探单轴改动。保留模型选定的另一臂、肘角与躯干，不建议移动已接触的手。
    for k in required:
        if rise[k] > 0:
            continue
        if "hand." + k in contacts:
            feedback += f"请通过躯干与接触目标重新求解 hand.{k}。"
            continue
        name = _FIELDS[k]
        arm = getattr(design.pose, name)
        hint = ""
        axes = ("raiseSide", "forward", "swivel")
        for step, key, sign in product((15, 30, 45, 60, 90, 120, 150), axes, (1, -1)):
            angle = getattr(arm, key) + step * sign
            candidate = design.pose.model_dump()
            candidate[name][key] = angle
            try:
                trial = Pose.model_validate(candidate)
            except ValueError:
                continue
            predicted = measure(trial)[k]
            # 与恰好过肩的临界状态留出余量，真实验收仍以同侧腕高为准。
            if predicted > 3:
                hint = f"其余不变时，pose.{name}.{key}={angle:g} 可达 +{predicted} 厘米。"
                break
        feedback += hint or f"请联动调整 pose.{name} 的外展、前抬和屈肘方向。"
    raise ValueError(feedback)
