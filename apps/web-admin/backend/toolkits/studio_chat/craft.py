"""独立创作工具的高质量执行路径。只消耗注入的模型回调，所有候选由同一个宿主保存。"""

from copy import deepcopy

from toolkits.studio_chat.art_framing import locked_parts
from toolkits.studio_chat.craft_atmosphere import match_depth
from toolkits.studio_chat.craft_axes import audit_axes
from toolkits.studio_chat.craft_balance import reconcile, review_surface
from toolkits.studio_chat.craft_blocking import exposure
from toolkits.studio_chat.craft_budget import inventory
from toolkits.studio_chat.craft_critic import revise_hero, save_version
from toolkits.studio_chat.craft_design import Lens, direct_world
from toolkits.studio_chat.craft_detail import retouch
from toolkits.studio_chat.craft_engineer import engineer
from toolkits.studio_chat.craft_exposure import grade
from toolkits.studio_chat.craft_finish import restore_finish
from toolkits.studio_chat.craft_identity import identity_report
from toolkits.studio_chat.craft_infill import infill
from toolkits.studio_chat.craft_lacing import lace
from toolkits.studio_chat.craft_layout import layout
from toolkits.studio_chat.craft_local import refine_parts
from toolkits.studio_chat.craft_measures import verify_rest_shape
from toolkits.studio_chat.craft_motion import choreograph
from toolkits.studio_chat.craft_multijoint import joint_report
from toolkits.studio_chat.craft_readability import focus_groups, reveal
from toolkits.studio_chat.craft_refine import polish
from toolkits.studio_chat.craft_reframe import reframe
from toolkits.studio_chat.craft_remodel import remodel
from toolkits.studio_chat.craft_resculpt import reconsider
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.craft_spatial import spatial_refine
from toolkits.studio_chat.craft_subject import build_subject
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import prepare_rest


def _refine(
    task: CreativeSession, lens: Lens, diagram: Record, original: Record, raw: Record
) -> Record:
    """多轮重做仍有问题时可调用原有局部精修。结果仍须重新实测和审图。"""
    main, form_vote, selected = revise_hero(task, lens, original, raw, diagram)
    main, local_vote = refine_parts(
        task,
        lens,
        selected,
        main,
        form_vote.get("remaining", []) + form_vote.get("blockers", []),
        diagram,
    )
    reviews = [form_vote, local_vote]
    main = reconsider(task, lens, main, reviews, diagram)
    main = engineer(task, lens, diagram, main, reviews)
    main = spatial_refine(task, diagram, main)
    main = audit_axes(task, diagram, main)
    main = retouch(task, lens, diagram, main, reviews)
    if lens.form == "assembly":
        main = lace(task, diagram, main)
    return remodel(task, lens, diagram, main, reviews)


def design_experience(task: CreativeSession, *, rounds: int = 1) -> Record:
    """先对主体实测与多视角复审。通过后才开始制作环境、动作及成片。"""
    task.require_output()
    if type(rounds) is not int or not 1 <= rounds <= 4:
        raise ValueError("主体重做次数须为 1 至 4")
    lens = direct_world(task)
    approved = build_subject(task, lens, rounds=rounds, refine=_refine)
    approved.verify()
    main, diagram = approved.spec, approved.plan
    original = deepcopy(main)
    reviews: list[Record] = [
        {
            "stage": "subject",
            "passed": True,
            "remaining": [],
            "changed": approved.decision["selected"] > 1,
            "scene": approved.decision["scene"],
        }
    ]
    identity = identity_report(diagram, main)
    task.save("identity-final", identity)
    semantic = semantic_report(diagram, main)
    task.save("semantic-final", semantic)
    extra = joint_report(diagram, main)
    task.save("joints-final", extra)
    task.save("design-final", diagram)
    task.save("faces-final", inventory(diagram, main))
    groups = focus_groups(diagram, identity)
    ids = {o.id for o in prepare_rest(main)[0].objects}
    save_version(task, "calibrated", main)
    if task.budget - task.calls < 7:
        task.save(
            "budget-stop",
            {"status": "subject_only", "environmentStarted": False, "calls": task.calls},
        )
        raise ValueError("主体已通过，剩余预算不足以继续制作")
    moving = choreograph(task, lens, main)
    task.save("moving", moving)
    plan = layout(task, lens)
    task.save("space", plan.model_dump())
    chosen, vote = polish(task, lens, moving, plan)
    spec = grade(task, chosen)
    spec, retake = reframe(task, spec, ids)
    reviews.extend([vote] + ([retake] if retake else []))
    spec = restore_finish(task, original, main, spec, reviews)
    spec = reconcile(task, spec, main, lens.rect)
    spec = match_depth(task, spec, main)
    spec = review_surface(task, spec, main, reviews[-1].get("surfaceProposal", []))
    spec = infill(task, spec, ids, reviews)
    spec = reveal(task, spec, ids, groups)
    approved.verify()
    task.save("subject-rest-final", verify_rest_shape(approved.spec, spec))
    task.save("occlusion-final", exposure(spec, ids))
    save_version(task, "master", spec)
    project = {
        "title": lens.title,
        "subject": approved.decision,
        "spec": spec,
        "locked": locked_parts(main),
        "history": reviews,
        "audit": {
            "groups": groups,
            "ids": sorted(ids),
            "features": {m["id"]: m["shape"] for m in diagram.get("members", []) if m["show"]},
            "blockers": semantic["blockers"],
            "concerns": semantic["concerns"]
            + [f"{i['id']} {i['end']} → {i['parent']} · {i['reason']}" for i in extra["issues"]],
        },
        "calls": task.calls,
    }
    task.save("chosen", project)
    return project
