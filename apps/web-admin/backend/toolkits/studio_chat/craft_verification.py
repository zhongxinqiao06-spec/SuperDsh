"""在交付帧上逐件核验。偏好票、结构证据和最终美术结论分别保存。"""

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_readability import probe
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.media import image_view
from toolkits.studio_chat.workspace import encode, sha


class FrameAudit(Contract):
    """每一项必须能指回实拍机位。声明看不清时允许空列表。"""

    visible: dict[str, list[int]]
    observations: list[str] = Field(min_length=1, max_length=8)
    defects: list[str] = Field(max_length=12)
    passed: bool


def validate_audit(value: Record, groups: dict[str, list[str]]) -> None:
    """不接受跳项、冒名、重复机位或带阻塞缺陷的通过票。"""
    note = FrameAudit.model_validate(value)
    if set(note.visible) != set(groups):
        raise ValueError("需逐项核对展示清单中的全部设计 ID")
    for views in note.visible.values():
        if not set(views) <= {0, 1, 2} or len(views) != len(set(views)):
            raise ValueError("实拍机位编号只能为 0、1、2，不得重复")
    if any(not v.strip() or len(v) > 240 for v in note.observations + note.defects):
        raise ValueError("需给出能定位的简明证据")
    if note.passed and note.defects:
        raise ValueError("存在阻塞缺陷时不能判为通过")


def conclude(scope: Record, views: list[Record], opinion: Record | None) -> Record:
    """图中可辨和几何可见必须在同一个机位成立。不可核验与已证实缺陷分列。"""
    groups = scope["groups"]
    blocked = list(scope["blockers"])
    pending = list(scope["concerns"])
    if not groups:
        pending.append("无可独立复核的关键设计件")
    if opinion is None:
        pending.append("没有有效的交付帧美术复审")
    else:
        blocked.extend(opinion["defects"])
        if not opinion["passed"] and not opinion["defects"]:
            pending.append("交付帧未获模型通过")
    for key, ids in sorted(groups.items()):
        if not ids:
            pending.append(f"{key} 无独立实例，无法确认")
            continue
        visible = [set(row["visible"]) & set(ids) for row in views]
        missing = set(ids).difference(*visible)
        if missing:
            blocked.append(f"{key} 有 {len(missing)} 个实例在三机位均未达到可辨投影阈值")
        if opinion is not None:
            seen = opinion["visible"][key]
            if not seen:
                pending.append(f"{key} 在实拍中未获辨认")
            elif any(not visible[i] for i in seen):
                pending.append(f"{key} 的实拍判断与该机位投影冲突")
    return {
        "passed": not (blocked or pending),
        "model": opinion,
        "blockers": blocked,
        "unverified": pending,
    }


_PROMPT = """
独立检查这三张交付实拍。输入的设计清单只描述意图，不能据此声称某件可见。不参考之前的评审。
逐一寻找轮廓、数量、连接、内外位置的可见证据，注意断缝、穿帮、简化错形和环境光影。看不清的零件写空数组。
只输出 {visible:{每个设计ID:[能认出的机位编号0到2]},observations:[1至8条简短证据含机位和位置],
defects:[阻碍交付的具体缺陷，最多12条],passed:布尔值}。有阻塞缺陷、关键设计缺失或参考差距明显时不得通过。
"""


def verify_delivery(
    task: CreativeSession,
    project: Record,
    cameras: list[tuple[str, Record]],
    pictures: list[tuple[str, bytes]],
) -> Record:
    """仅响应格式不合法时允许补交一次，有效否决不得重投。"""
    scope = project["audit"]
    spec = project["spec"]
    groups = scope["groups"]
    ids = set(scope["ids"])
    if len(pictures) != 3 or [n for n, _ in cameras] != [n for n, _ in pictures]:
        raise ValueError("定稿复核需要相同顺序的三个机位")
    views = [probe({**spec, "camera": cam}, ids, groups) for _, cam in cameras]
    opinion = None
    if task.calls < task.budget:
        try:
            opinion = task.ask(
                "delivery-audit",
                _PROMPT,
                {"设计清单": scope["features"]},
                lambda value: validate_audit(value, groups),
                tuple(
                    (f"机位{i}", image_view(image, max_side=768))
                    for i, (_, image) in enumerate(pictures)
                ),
                attempts=min(2, task.budget - task.calls),
            )
        except InvalidCandidate:
            # 原始错误回执由会话保留。传输错误不可当作模型意见处理。
            opinion = None
    outcome = {
        **conclude(scope, views, opinion),
        "scene": sha(encode(spec)),
        "frames": {name: sha(img) for name, img in pictures},
        "measurements": views,
        "criteria": {"minTransmission": 0.1, "minEffectivePixels": 3, "resolution": [288, 168]},
    }
    task.save("quality", outcome)
    return outcome
