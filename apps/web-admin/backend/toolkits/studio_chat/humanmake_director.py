"""人物专用的自主设计、动作证据、三视图和复核。环境生成与其余物体保持通用协议。"""

from typing import Literal, Self

import numpy as np
from pydantic import Field, model_validator

from toolkits.studio_chat.art_framing import frame_subject
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_subject import ApprovedSubject, SubjectRejected
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.humanmake import _data, camera, studio
from toolkits.studio_chat.humanmake_design import DESIGN_RULES, HumanDesign
from toolkits.studio_chat.humanmake_lace import lace_targets
from toolkits.studio_chat.humanmake_lift import check_lift, probe_lift
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.workspace import encode, sha

type _Hand = Literal["hand.L", "hand.R"]
type _Goal = Literal["foot.L", "foot.R", "knee.L", "knee.R", "shoulder.L", "shoulder.R"]


class _Intent(Contract):
    """独立于候选提取不可丢失的动作，人物左右以本人为准。"""

    raised: int = Field(ge=0, le=2)
    raisedHands: list[_Hand] = Field(default_factory=list, max_length=2, exclude_if=lambda v: not v)
    contacts: dict[_Hand, _Goal]
    stride: bool
    bend: bool
    slightBend: bool = Field(default=False, exclude_if=lambda v: not v)
    laces: bool = False

    @model_validator(mode="after")
    def check_targets(self) -> Self:
        # 旧提案只记录数量。没有明示方向时不能擅自指定左手或右手。
        if self.raisedHands and (
            len(self.raisedHands) != self.raised or len(set(self.raisedHands)) != self.raised
        ):
            raise ValueError("raisedHands 需按本人左右明确列出 raised 只手，不能重复")
        if self.slightBend and not self.bend:
            raise ValueError("略微俯身时 bend 和 slightBend 均应为 true")
        if self.laces and (
            not self.contacts or any(not f.startswith("foot.") for f in self.contacts.values())
        ):
            raise ValueError("抓鞋带须指定相应手与脚的 contacts")
        return self


class _Review(Contract):
    """复核人需核对手脚、衣着和动作，不能把未实现的接触直接签为通过。"""

    passed: bool
    issues: list[str] = Field(max_length=8)

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.passed == bool(self.issues):
            raise ValueError("pass 与问题清单冲突")
        return self


_INTENT = """只从原题独立提取成年人动作目标。返回 {raised:题意明确抬到肩上方的手的数量0~2,raisedHands:按本人左右列出的过肩手数组,contacts:{},stride:是否明确迈步或双脚前后分开,bend:是否明确俯身,slightBend:是否仅轻微俯身（此时bend也为true）,laces:是否正在捏持或系紧鞋带，普通触足为false}。
必须填写 raisedHands。本人右手过肩用 ["hand.R"]，左手过肩用 ["hand.L"]，两手过肩两项都填。未指明哪边或没有过肩要求时用 []。平举、侧展本身不要求过肩。只有明确接触才填 contacts，键是 hand.L 或 hand.R，值为 foot.L/foot.R（鞋面）、knee.L/knee.R、shoulder.L/shoulder.R。按人物本人左右。若要求两手操作同一处，两个键指向同一目标，未规定哪边时自行选择符合姿势的一侧。省略不支持的外部物体，不虚构接触。"""
_REVIEW = """独立审查检查台机位、原机位渲染和骨架实测。有抓握时加侧视和局部细节，contact 是指腹到实体绳面的实测。核对拉紧动作、下肢支撑和手指穿插。以人物本人的左右为准，正视和背视在画面中互为镜像，已给出的骨架方向与高度是实测事实。迈步允许一脚离地。contacts为空表示无指定手部接触，不应要求接触。只按原题的必要条件验收。缺陷须有具体可见证据，不能以未要求的微调或重复确认代替缺陷。只输出 {passed:布尔,issues:[简要问题]}。核对原题中的动作和方位、手脚位置、着装、外轮廓连贯性及明显穿插。风格为简化雕塑。尚未布景，不要求背景或原题没要求的装饰。要求接触时仅靠近不算接触。存在明显错误时拒绝并给出可执行的姿态调整。通过时 issues 必须为空。"""


def _preview(
    task: CreativeSession, index: int, scene: Record, data: Record
) -> tuple[tuple[str, bytes], ...]:
    images = []
    # 检查台只用于复核鞋底接地和投影，不能占用交付场景中的环境或人物实例。
    stage = "inspection_floor"
    views = ["front", "threeQuarter", "back"]
    if data.get("grips"):
        views.extend(["side", "grip"])
    for i, view in enumerate(views):
        if view == "grip":
            # 只变相机，不移动手和脚。由手指与踝的位置求出局部取景。
            points = np.array(
                [
                    data["joints"][k]
                    for h, item in data["grips"].items()
                    for k in ("grip." + h[-1], item["foot"])
                ]
            )
            local = [points.min(axis=0) - 1.1, points.max(axis=0) + 1.1]
            shot = camera(np.asarray(local).tolist(), "front", 360, 480)
        else:
            shot = camera(data["bounds"], view, 360, 480)
        spec = {
            **scene,
            "width": 360,
            "height": 480,
            "samples": 4,
            "camera": shot,
            "materials": [
                *scene["materials"],
                dict(id=stage, color=scene["background"], roughness=1),
            ],
            "meshes": [*scene["meshes"], dict(id=stage, type="box")],
            "objects": [
                *scene["objects"],
                dict(
                    id=stage,
                    mesh=stage,
                    material=stage,
                    position=[0, -0.052, 0],
                    scale=[28, 0.1, 28],
                ),
            ],
        }
        png = render_scene(spec)
        task.journal(f"subject-{index}-view-{i}.png", png)
        images.append((view, png))
    return tuple(images)


def _compose(lens: Lens, scene: Record, design: HumanDesign) -> tuple[Record, Record]:
    """将整个人物作为同一主体进入通用环境。不把分块索引当独立的解剖关节。"""
    parts = [dict(p, position=[0, 0, -20]) for p in scene["objects"]]
    angle = {"front": 0, "threeQuarter": -25, "side": -90, "back": 180}[design.view]
    for part in parts:
        part["rotation"] = [0, angle, 0]
    spec = frame_subject(
        {
            **lens.world(),
            "materials": scene["materials"],
            "meshes": scene["meshes"],
            "objects": parts,
        },
        lens.subject(),
    )
    members = []
    for mesh, obj in zip(spec["meshes"], parts, strict=True):
        region = obj["material"].removeprefix("hm_")
        core = region in ("skin", "coat", "pants", "boots", "hair")
        members.append(
            dict(
                id=obj["id"],
                joint="free",
                tier="core" if core else "detail",
                shape="着装人物的连续体表分区 " + region,
                show=core,
                faces=len(mesh["faces"]),
            )
        )
    return spec, dict(
        proportions=lens.silhouette,
        members=members,
        chains=[],
        joints=[],
        humanmake=design.model_dump(),
    )


def _adjust(raw: Record, intent: _Intent) -> tuple[HumanDesign, Record]:
    design = HumanDesign.model_validate(raw)
    if design.grips and not intent.laces:
        raise ValueError("独立意图未要求抓鞋带，请勿增加抓点")
    if not intent.contacts:
        return design, {}
    from toolkits.studio_chat.humanmake_reach import solve_contacts

    contacts = {str(k): str(v) for k, v in intent.contacts.items()}
    if intent.laces:
        design = HumanDesign.model_validate({**raw, "grips": contacts})
    pose, log = solve_contacts(
        _data(), design.pose, contacts, grips=lace_targets(design.grip_map())
    )
    design.pose = pose
    return design, log


def _motion_facts(intent: _Intent, proof: Record) -> Record:
    """只向复审提交原题相关的有向量测，消除画面左右与人物本人左右的混淆。"""
    facts: Record = {"鞋底离地厘米，零为接地": proof["soleGapCm"]}
    if intent.bend:
        facts["躯干相对竖直向前倾角，度"] = proof["bendDeg"]
    if intent.raised:
        facts["人物手腕相对同侧肩，有符号厘米，正值高于肩"] = {
            "本人右手（正视画面左）": proof["wristRise"]["R"],
            "本人左手（正视画面右）": proof["wristRise"]["L"],
        }
    if intent.stride:
        facts["踝前后差厘米（本人左减右，正值左在前）"] = proof["strideCm"]
        facts["手前后差厘米（本人左减右，正值左在前）"] = proof["armSwingCm"]
        facts["头朝向相对正前方，度"] = proof["headYawDeg"]
    if intent.laces:
        facts["鞋带接触实测，管面到拇指和食指距离上界厘米"] = proof["grips"]
        facts["支撑实测"] = proof["support"]
    elif intent.contacts:
        facts["掌指关节到指定锚点的距离上界厘米，不能证明手指接触"] = proof["掌心至目标上界厘米"]
    return facts


def _stride_candidate(design: HumanDesign, proof: Record) -> tuple[HumanDesign, Record, Record]:
    """保留双腿、注视方向与手的身份，只交换自然摆臂的运动相位。实际前后差必须变为异号。"""
    attempt = design.model_copy(deep=True)
    left, right = attempt.pose.left, attempt.pose.right
    left.forward, right.forward = right.forward, left.forward
    left.elbow, right.elbow = right.elbow, left.elbow
    left.swivel, right.swivel = right.swivel, left.swivel
    scene, measured = studio(attempt, 480, 640)
    if measured["strideCm"] * measured["armSwingCm"] >= 0 or abs(measured["armSwingCm"]) < 5:
        raise ValueError(
            f"自然迈步时同侧手脚一起前伸。左减右，踝前后差{proof['strideCm']}厘米，手前后差{proof['armSwingCm']}厘米。请重新设计相反方向。"
        )
    measured["armAdjustment"] = dict(beforeCm=proof["armSwingCm"], afterCm=measured["armSwingCm"])
    return attempt, scene, measured


def build_human(task: CreativeSession, lens: Lens, rounds: int) -> ApprovedSubject:
    """复用调用上限，失败证据只影响下一次设计，拒绝或超限均不返回可用于布景的主体。"""
    attempts: list[Record] = []

    def stop(reason: str) -> SubjectRejected:
        receipt: Record = dict(
            status="subject_rejected",
            passed=False,
            builder="humanmake",
            calls=task.calls,
            attempts=attempts,
            reason=reason,
            artApproved=False,
            published=False,
            environmentStarted=False,
        )
        task.save("subject-decision", receipt)
        return SubjectRejected(receipt)

    if task.budget - task.calls < 3:
        raise stop("缺少人物意图、设计与独立复审预算")

    def check_intent(r: Record) -> None:
        _Intent.model_validate(r)

    def check_review(r: Record) -> None:
        _Review.model_validate(r)

    try:
        intent = _Intent.model_validate(
            task.ask(
                "human-intent",
                _INTENT,
                {},
                check_intent,
                attempts=min(2, task.budget - task.calls - 2),
            )
        )
    except InvalidCandidate as exc:
        raise stop("无法确定人物动作要求") from exc
    context: Record = {"主体": lens.silhouette}
    if intent.contacts or intent.raised or intent.stride or intent.bend:
        context["必须实现的接触和方向"] = intent.model_dump()
    if intent.slightBend:
        context["轻微俯身"] = (
            "pose.bend 取 5 至不足 25 度。goal 选择其他主要动作或 free，bend 专指明显前倾。"
        )
    if intent.raisedHands:
        context["过肩约束"] = (
            "hand.R 对应 pose.right，hand.L 对应 pose.left。指定侧腕部须高于本侧肩，不可用另一只手替代。前倾会降低前伸的手腕，注意屈肘朝向和面部遮挡。"
        )
    seen: set[str] = set()
    selected: list[tuple[HumanDesign, Record, Record]] = []
    for i in range(1, rounds + 2):
        room = task.budget - task.calls
        if room < 2:
            raise stop("剩余预算不足以同时承担人物设计和复审")
        selected.clear()

        def check(raw: Record) -> None:
            design, log = _adjust(raw, intent)
            if intent.slightBend and not 5 <= design.pose.bend < 25:
                raise ValueError(
                    "原题只要求轻微俯身，pose.bend 取 5 至不足 25 度，goal 请勿选 bend"
                )
            if intent.bend and not intent.slightBend and design.pose.bend < 25:
                raise ValueError("原题要求俯身，需调整躯干而非仅低头")
            # 在接触求解之后、蒙皮之前排除举错手的姿态。未指定侧别时只检查数量。
            required = [hand[-1] for hand in intent.raisedHands]
            if intent.raised:
                probe_lift(_data(), design, intent.raised, required, set(intent.contacts))
            scene, proof = studio(design, 480, 640)
            check_lift(proof["wristRise"], intent.raised, required)
            if intent.stride and proof["ankleStride"] < 10:
                raise ValueError("目标需要前后迈步，脚踝前后间距不足")
            if intent.stride and not (intent.raised or intent.contacts) and design.goal == "stride":
                delta = proof["armSwingCm"]
                if abs(delta) > 5 and delta * proof["strideCm"] > 0:
                    design, scene, proof = _stride_candidate(design, proof)
            proof["reach"] = log
            if sha(encode(scene)) in seen:
                raise ValueError("姿态和渲染与已拒稿相同，须重新设计")
            selected.append((design, scene, proof))

        try:
            raw = task.ask(
                f"human-design-{i}", DESIGN_RULES, context, check, attempts=min(3, room - 1)
            )
        except InvalidCandidate as exc:
            context["上轮问题"] = str(exc)[:360]
            attempts.append(dict(index=i, passed=False, issues=[context["上轮问题"]]))
            continue
        design, scene, proof = selected[-1]
        task.save(
            f"subject-{i}-human",
            dict(
                input=raw,
                solved=design.model_dump(),
                intent=intent.model_dump(),
                measurements=proof,
            ),
        )
        seen.add(sha(encode(scene)))
        images = _preview(task, i, scene, proof)
        spec, diagram = _compose(lens, scene, design)
        framed = render_scene(spec)
        task.journal(f"subject-{i}-framed.png", framed)
        facts = {
            k: v
            for k, v in proof.items()
            if k in ("wristRise", "strideCm", "armSwingCm", "headYawDeg", "faces", "soleGapCm")
        }
        if intent.bend:
            facts["bendDeg"] = design.pose.bend
        gaps = proof["reach"].get("afterCm", {})
        if intent.laces:
            facts.update(grips=proof["grips"], support=proof["reach"]["support"])
        # 宽度缩放可能改变实际间距，以最大轴比例给出保守上界。
        facts["掌心至目标上界厘米"] = {
            k: round(v * design.stature / 166.6 * max(1.0, design.build), 2)
            for k, v in gaps.items()
            if k not in design.grips
        }
        review: Record = dict(intent=intent.model_dump(), measured=_motion_facts(intent, facts))
        if proof.get("armAdjustment"):
            review["摆臂相位已调整，须重新按原题检查手脚方向"] = proof["armAdjustment"]
        passed = False
        if intent.laces and (
            not proof["reach"]["adopted"] or not all(g["contact"] for g in proof["grips"].values())
        ):
            issues = ["未形成稳定支撑与双指实体接触，请调整腿部屈曲、身体重心和前臂朝向。"]
        elif any(g > 10 for g in facts["掌心至目标上界厘米"].values()):
            issues = ["手掌离目标仍过远，调整屈髋、膝部或手臂使其能够接触"]
        else:
            try:
                vote = _Review.model_validate(
                    task.ask(
                        f"human-review-{i}",
                        _REVIEW,
                        review,
                        check_review,
                        (*images, ("原场景机位", framed)),
                        attempts=min(2, task.budget - task.calls),
                    )
                )
                passed, issues = vote.passed, vote.issues
            except InvalidCandidate:
                issues = ["独立复核结果无效"]
        result: Record = dict(
            index=i,
            passed=passed,
            issues=issues,
            measurements=facts,
            pictures=[sha(p) for _, p in images],
            framed=sha(framed),
            scene=sha(encode(spec)),
        )
        task.save(f"subject-{i}-verdict", result)
        attempts.append(result)
        if not passed:
            context.update(上轮设计=design.model_dump(), 须解决=issues, 动作实测=review)
            continue
        approved = ApprovedSubject(
            spec,
            diagram,
            dict(
                status="subject_accepted",
                passed=True,
                builder="humanmake",
                selected=i,
                attempts=attempts,
                scene=result["scene"],
                design=sha(encode(diagram)),
                calls=task.calls,
                artApproved=False,
                published=False,
            ),
        )
        approved.verify()
        task.save(f"subject-{i}-scene", spec)
        task.save(f"subject-{i}-design", diagram)
        task.save("subject-decision", approved.decision)
        return approved
    raise stop("人物动作或三视图仍不符合原题")
