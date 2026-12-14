"""跨版本复核。宿主只传入自己持有的归档和字节，不接收模型指定的路径或胜者。"""

from dataclasses import dataclass

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.art_studio import _verdict
from toolkits.studio_chat.craft_verification import conclude, validate_audit
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.interaction import check_interaction
from toolkits.studio_chat.media import image_view
from toolkits.studio_chat.workspace import encode, sha


@dataclass(frozen=True)
class Revision:
    """以同一组题意、原参考图、模型和交付摘要绑定可比较的只读快照。"""

    job: str
    project: str
    html: str
    evidence: str
    pictures: tuple[bytes, bytes]
    audited: bool
    passed: bool
    defects: int
    missing: int
    recognized: float
    visibility: float
    distance: float | None


def _input(task: CreativeSession) -> str:
    return sha(
        encode(
            {
                "brief": task.brief,
                "referenceSHA256": task.original_reference_sha,
                "model": "deepseek-flash",
            }
        )
    )


def open_revision(
    task: CreativeSession,
    job: Record,
    project: Record,
    delivery: Record,
    views: tuple[bytes, ...],
    html: bytes,
) -> Revision:
    """复核同题输入、三机位顺序、交付索引和审图结论，拒绝错绑帧及过期回执。"""
    if sha(encode(job)) != _input(task):
        raise ValueError("题意、参考原件或模型不同")
    checked = check_interaction(html)
    if not checked["passed"] or not checked["hasRoam"] or checked != delivery["interaction"]:
        raise ValueError("交互交付摘要不符")
    names = checked["viewNames"]
    if (
        not isinstance(names, list)
        or len(views) != 3
        or len(set(names)) != 3
        or [sha(f) for f in views] != checked["viewSha256"]
    ):
        raise ValueError("机位顺序或实拍内容不符")
    digests = dict(zip(names, map(sha, views), strict=True))
    spec = sha(encode(project["spec"]))
    audit = project["audit"]
    quality = delivery["quality"]
    if (
        spec != delivery["project"]
        or spec != quality["scene"]
        or digests != delivery["views"]
        or digests != quality["frames"]
    ):
        raise ValueError("工程或审图证据过期")
    opinion = quality["model"]
    groups = audit["groups"]
    if opinion is not None:
        validate_audit(opinion, groups)
    measures = quality["measurements"]
    if len(measures) != 3 or not all(0 <= row["score"] <= 1 for row in measures):
        raise ValueError("三机位投影证据不完整")
    result = conclude(audit, measures, opinion)
    for k, v in result.items():
        if sorted(v) != sorted(quality[k]) if isinstance(v, list) else v != quality[k]:
            raise ValueError("复审结论与几何或实拍证据矛盾")
    # 两稿常会重新命名、拆并几何件。只比本稿关键组的识别率和投影，绝不跨稿按序号配对。
    seen = 0
    invisible = 0
    for key, ids in groups.items():
        projected = [i for i, row in enumerate(measures) if set(ids).intersection(row["visible"])]
        invisible += int(not projected)
        if opinion and set(projected).intersection(opinion["visible"][key]):
            seen += 1
    ref = reference_distance(task.reference, views[0])["total"] if task.reference else None
    return Revision(
        _input(task),
        spec,
        sha(html),
        sha(encode({"audit": audit, "delivery": delivery})),
        (image_view(views[0], max_side=768), image_view(views[1], max_side=768)),
        bool(opinion and groups),
        result["passed"],
        len(result["blockers"]),
        invisible,
        seen / max(len(groups), 1),
        sum(row["score"] for row in measures) / 3,
        ref,
    )


def _pair(
    task: CreativeSession,
    old: Revision,
    new: Revision,
    reverse: bool,
) -> tuple[str, tuple[tuple[str, bytes], ...]]:
    if old.job != new.job or new.job != _input(task):
        raise ValueError("禁止跨任务比较")
    first = (sha(new.pictures[0]), new.html) < (sha(old.pictures[0]), old.html)
    a, b = (new, old) if first != reverse else (old, new)
    return ("A" if a is new else "B"), (
        ("A主视角", a.pictures[0]),
        ("A辅助视角", a.pictures[1]),
        ("B主视角", b.pictures[0]),
        ("B辅助视角", b.pictures[1]),
    )


_PROMPT = """仅对照题意和实际可见造型进行独立美术验收，若有参考请以参考为准。忽略交互控件。核对关键轮廓、真实可见的零件数量、连接关系、遮挡和环境光。不要假设画面出现了文字中提到但图上看不清的零件。A与B是两个独立版本，各有两个机位。判断整体更好的版本，指出两版各自的具体好坏，choice必须A或B。返回 {choice,reason:具体视觉证据,passed:当获选版本总体达到成品标准且没有严重缺陷才为true,remaining:获选版本不足的字符串数组}。"""


def _checks(old: Revision, new: Revision) -> list[str]:
    notes = []
    if not new.audited:
        notes.append("候选缺少有效逐件复审")
    if old.passed and not new.passed:
        notes.append("失去历史交付通过状态")
    if new.defects > old.defects or new.missing > old.missing:
        notes.append("阻塞项或不可见关键组增加")
    if new.recognized < old.recognized or new.visibility < old.visibility:
        notes.append("关键组实拍识别率或三机位平均可见度下降")
    if old.distance is not None and (new.distance is None or new.distance > old.distance):
        notes.append("参考画面距离增大")
    if old.pictures == new.pictures:
        notes.append("无可辨别的新实拍")
    return notes


def protect_version(task: CreativeSession, old: Revision, new: Revision) -> Record:
    """在宿主授权的独立复评额度内交换顺序。只推荐保留哪套完整交付，不改历史、发布或审批。"""
    task.require_output()
    notes = _checks(old, new)
    ballots: list[Record] = []
    for reverse in (False, True):
        current, images = _pair(task, old, new, reverse)
        available = task.budget - task.calls - int(not reverse)
        if available < 1:
            notes.append("缺少两次独立复评的预算")
            break
        stage = "acceptance-reverse" if reverse else "acceptance"
        try:
            vote = task.ask(
                stage,
                _PROMPT,
                {},
                _verdict,
                images,
                attempts=min(2, available),
            )
        except InvalidCandidate:
            notes.append("独立评审未返回有效结论")
            break
        ballots.append(
            {
                "paired": True,
                "current": current,
                "vote": vote,
                "stage": stage,
                "inputs": {k: sha(v) for k, v in images},
            }
        )
    wins = sum(b["vote"]["choice"] == b["current"] for b in ballots)
    if wins != 2:
        notes.append("两次交换顺序未一致选择新稿")
    if old.passed and any(not b["vote"]["passed"] or b["vote"]["remaining"] for b in ballots):
        notes.append("已通过的历史稿不可由未获成品认可的新稿替换")
    chosen = old if notes else new
    decision: Record = {
        "selected": "baseline" if notes else "candidate",
        "wins": wins,
        "reasons": notes,
        "votes": ballots,
        "job": new.job,
        "project": chosen.project,
        "html": chosen.html,
        "baselineEvidence": old.evidence,
        "candidateEvidence": new.evidence,
        "artApproved": False,
        "published": False,
        "metrics": [
            {
                "blockers": v.defects,
                "invisible": v.missing,
                "recognized": v.recognized,
                "visibility": v.visibility,
                "distance": v.distance,
                "passed": v.passed,
            }
            for v in (old, new)
        ],
    }
    task.save("protection", decision)
    return decision
