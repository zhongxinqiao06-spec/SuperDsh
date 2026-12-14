"""固定取景、独立量测、双向判读。累计票数不会覆盖硬性空间错误。"""

from dataclasses import dataclass
from typing import Literal

import numpy as np

from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_evidence import compare_subject, measure_subject
from toolkits.studio_chat.world_observe import Intent, Plate
from toolkits.studio_chat.world_quality import Vote, regression


@dataclass(frozen=True)
class Exhibit:
    """同一次测量只匹配一份完整工程。"""

    scene: Stage
    plate: Plate
    digest: str
    evidence: Record
    seal: str


def _seal(scene: Stage, plate: Plate, evidence: Record) -> str:
    return sha(
        encode(
            [
                scene.ids,
                scene.shots.model_dump(),
                scene.evidence,
                evidence,
                sha(plate.front),
                sha(plate.board),
                [sha(x) for x in plate.views],
            ]
        )
    )


def examine(task: CreativeSession, scene: Stage, plate: Plate, name: str) -> Exhibit:
    """主体零件可见性属于工程证据，不能交由模型自报。"""
    digest = sha(encode(scene.spec))
    evidence = measure_subject(scene)
    task.save(name + "-evidence", {"spec": digest, **evidence})
    return Exhibit(scene, plate, digest, evidence, _seal(scene, plate, evidence))


def image_change(a: bytes, b: bytes) -> Record:
    """在同一实际机位量测色差和可见变化面积，不把纹理密度或变化量作为质量分数。"""

    def measure(png: bytes) -> np.ndarray:
        with decode_image(png) as image:
            return np.asarray(image, dtype=np.int16)[:, :, :3]

    x, y = measure(a), measure(b)
    if x.shape != y.shape:
        raise ValueError("两版实拍尺寸不同")
    diff = np.abs(x - y)
    return {
        "平均通道绝对差": round(float(diff.mean()), 3),
        "任一通道变化超过8的画幅比例": round(float((diff.max(axis=2) > 8).mean()), 5),
    }


_PROMPT = """
两幅证据板均为左上主视、右上同帧真实局部、下方三机位。作为独立审片人，按题意与参考判别。两次实测摄像机与时间完全相同。先看图，再对照对应版本的投影、遮挡、分离和位置。亮度变化、三角面增加、件数变化、轮廓交并比本身都不代表更好。可分离的内壳可能是设计需要；独占像素少可能意味着关键分支没有真实可见轮廓。核对主体朝向、连续性、重要分支及题意材质。给出能从这些证据支持的理由；禁止用未变化的背景或虚构的角度做证据。无显著差别选tie。只给单个JSON {"choice":"A或B或tie","reason":"结合具体画面与实测的判断"}。
"""


def _verify_vote(raw: Record) -> None:
    Vote.model_validate(raw)


def _actor_resources(scene: Stage) -> Record:
    """锁定实际使用的资源，即使内层零件不贡献轮廓也不能被布景修改。"""
    actor = set(scene.ids)
    objects = [o for o in scene.spec["objects"] if o["id"] in actor]
    resources: Record = {
        "objects": objects,
        "hologram": (scene.spec.get("effects") or {}).get("hologram"),
    }
    for field, key in (("materials", "material"), ("meshes", "mesh")):
        linked = {o[key] for o in objects}
        resources[field] = {r["id"]: r for r in scene.spec[field] if r["id"] in linked}
    return resources


def judge(
    task: CreativeSession,
    baseline: Exhibit,
    trial: Exhibit,
    intent: Intent,
    *,
    name: str,
    scope: Literal["actor", "set"],
    reserve: int = 0,
) -> tuple[Exhibit, Record]:
    """同图换序且证据一起换序，不能把前一轮判断或版本身份泄漏给下一位评审。"""
    a, b = baseline, trial
    if any(
        x.digest != sha(encode(x.scene.spec)) or x.seal != _seal(x.scene, x.plate, x.evidence)
        for x in (a, b)
    ):
        raise ValueError("批次实拍已失效")
    delta = compare_subject(a.evidence, b.evidence)
    change = image_change(a.plate.front, b.plate.front)
    outcome: Record = {
        "baseline": a.digest,
        "trial": b.digest,
        "adopted": False,
        "change": change,
        "geometry": delta,
        "votes": [],
    }

    def finish(reason: str, accepted: bool = False) -> tuple[Exhibit, Record]:
        outcome.update(reason=reason, adopted=accepted)
        task.save(name + "-decision", outcome)
        return (b if accepted else a), outcome

    if (
        delta["violations"]
        or not delta["sameCameras"]
        or regression(a.scene, b.scene)
        or a.evidence.get("time") != b.evidence.get("time")
    ):
        return finish("时间、空间或身份检查失败")
    if scope == "set" and (
        a.scene.ids != b.scene.ids
        or _actor_resources(a.scene) != _actor_resources(b.scene)
        or a.scene.spec.get("motions") != b.scene.spec.get("motions")
        or any(v["iou"] is None or v["iou"] < 0.999 for v in delta["views"])
    ):
        return finish("环境细化改变了主体几何或动作")
    if a.digest == b.digest or a.plate.board == b.plate.board:
        return finish("实拍无变化")
    if task.calls + 2 + reserve > task.budget:
        return finish("双向判读预算不足")
    area = (
        "只比较运动主体。背景、光源、布局均未调整，禁止按布景投票。"
        if scope == "actor"
        else "只比较环境层次、材质尺度、重复、构件和光影。主演网格与动作不变，不能以主体造型变化为依据。"
    )
    support = 0
    opposition = 0
    for i in range(3):
        if i == 2 and (support != 1 or opposition or task.calls + 1 + reserve > task.budget):
            break
        # 第三票仅处理一胜一平。明确反对直接回退，不能通过重问覆盖反对票。
        flip = i == 1 or (i == 2 and a.digest < b.digest)
        left, right = (b, a) if flip else (a, b)
        diff = compare_subject(left.evidence, right.evidence)
        context: Record = {
            "评审范围": area,
            "核验项目": intent.criteria
            if scope == "actor"
            else ["布景和材料与题意一致", "无新增抢眼伪影和遮挡", "多角度均成立"],
            "A实测": left.evidence["summary"],
            "B实测": right.evidence["summary"],
            "从A到B": diff["summary"],
            "主画面差异": change,
        }
        images: tuple[tuple[str, bytes], ...] = (("A", left.plate.board), ("B", right.plate.board))
        if i == 2:
            context["复核方法"] = "以大幅主视确认第一眼的识别性和主题完成度，结合实测比例检查。"
            images += (("A主视", left.plate.front), ("B主视", right.plate.front))
        try:
            vote = task.ask(name + f"-vote-{i}", _PROMPT, context, _verify_vote, images, attempts=1)
        except InvalidCandidate:
            return finish("未取得有效判读")
        selected = Vote.model_validate(vote).choice
        supports = selected == ("A" if flip else "B")
        support += int(supports)
        opposition += int(not supports and selected != "tie")
        outcome["votes"].append({**vote, "order": [left.digest, right.digest]})
    if support >= 2 and not opposition:
        return finish("两次独立判读支持且无反对", True)
    return finish("有反对意见或支持不足，保留已有版本")
