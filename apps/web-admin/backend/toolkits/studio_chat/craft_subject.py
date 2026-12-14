"""限次的主体验收与自主重做。只有验收通过的同一份工程可以进入后续动作与布景。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from toolkits.studio_chat.craft_blocking import plant
from toolkits.studio_chat.craft_branch_surface import fuse_branches
from toolkits.studio_chat.craft_budget import refine_budget
from toolkits.studio_chat.craft_constraints import solve_structure
from toolkits.studio_chat.craft_containment import contain
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_expectations import infer_expectations
from toolkits.studio_chat.craft_exposure import match_light
from toolkits.studio_chat.craft_gate import inspect_subject
from toolkits.studio_chat.craft_identity import resolve_plan
from toolkits.studio_chat.craft_join import settle
from toolkits.studio_chat.craft_junction_fit import fit_junctions
from toolkits.studio_chat.craft_measures import fit_measures
from toolkits.studio_chat.craft_multijoint import solve_multi
from toolkits.studio_chat.craft_plan import blueprint
from toolkits.studio_chat.craft_preflight import preflight
from toolkits.studio_chat.craft_proportion_fit import fit_proportions
from toolkits.studio_chat.craft_register import refine_pose, register
from toolkits.studio_chat.craft_rig import RigState, build_rig
from toolkits.studio_chat.craft_rig_design import enabled as rig_enabled
from toolkits.studio_chat.craft_sculpt import sculpt
from toolkits.studio_chat.craft_seam_fusion import fuse_sections
from toolkits.studio_chat.craft_section_fit import fit_initial_sections, fit_sections
from toolkits.studio_chat.craft_semantics import refine_assembly
from toolkits.studio_chat.craft_shell_fit import fit_shells
from toolkits.studio_chat.craft_spatial_solve import fit_spatial
from toolkits.studio_chat.craft_targets import Structure, define_structure
from toolkits.studio_chat.creative_session import (
    CallLimit,
    CreativeSession,
    InvalidCandidate,
    Record,
)
from toolkits.studio_chat.scene_geometry import geometry_cache, prepare_rest
from toolkits.studio_chat.workspace import encode, sha


class SubjectRejected(ValueError):
    """受控停止。宿主可以展示独立拒绝回执，不能将它用作完成作品。"""

    def __init__(self, receipt: Record) -> None:
        super().__init__("主体未通过布景前验收，已停止后续制作")
        self.receipt = receipt


@dataclass(frozen=True)
class ApprovedSubject:
    """本次通过的主体及其装配身份，不携带其他候选的工程。"""

    spec: Record
    plan: Record
    decision: Record

    def verify(self) -> None:
        """用阶段收据绑定主体验收边界，禁止验收后换稿。"""
        if (
            not self.decision["passed"]
            or self.decision["scene"] != sha(encode(self.spec))
            or self.decision["design"] != sha(encode(self.plan))
        ):
            raise ValueError("主体或设计与验收记录不一致")


@contextmanager
def _attempt(task: CreativeSession, index: int) -> Iterator[None]:
    # 同一任务共用原有传输、总成本和超时。仅归档名称带轮次，失败时必须恢复原回调。
    journal = task.journal
    task.journal = lambda label, data: journal(f"subject-{index}-{label}", data)
    try:
        yield
    finally:
        task.journal = journal


def _prepare(
    task: CreativeSession, lens: Lens, plan: Record, main: Record
) -> tuple[Record, Record]:
    diagram = resolve_plan(task, plan, main)
    main = refine_budget(task, lens, diagram, main)
    main = register(task, main, lens.rect)
    main = settle(task, lens, diagram, main)
    main = match_light(task, main, lens.rect)
    main = contain(task, diagram, main, lens.rect)
    main = refine_assembly(task, lens, diagram, main)
    main = solve_structure(task, lens, diagram, main)
    main = solve_multi(task, lens, diagram, main)
    if lens.form == "organic":
        main = refine_pose(task, main, lens.rect, diagram)
    main = plant(task, lens, main)
    return main, diagram


def _geometry(spec: Record) -> str:
    # 只换底色、材质或机位不能触发重新投票。网格展开后比较，忽略模板改名。
    _, mesh = prepare_rest(spec)
    faces = mesh.triangles
    # 图元顺序和三角面顶点循环换位均不算重做。
    indices = np.lexsort(faces.transpose(2, 0, 1)[::-1], axis=-1)
    rows = np.take_along_axis(faces, indices[..., None], axis=1).reshape(-1, 9)
    return sha(rows[np.lexsort(rows.T[::-1])].tobytes())


type Refinement = Callable[[CreativeSession, Lens, Record, Record, Record], Record]


@geometry_cache()
def build_subject(
    task: CreativeSession, lens: Lens, *, rounds: int = 1, refine: Refinement | None = None
) -> ApprovedSubject:
    """先设计、制作和三视实审。rounds 是首稿之外允许的重做次数，共用会话预算。"""
    task.require_output()
    if type(rounds) is not int or not 1 <= rounds <= 4:
        raise ValueError("主体重做次数须为 1 至 4")
    if lens.builder == "humanmake":
        from toolkits.studio_chat.humanmake_director import build_human

        return build_human(task, lens, rounds)
    attempts: list[Record] = []
    target_hash = ""
    preflight_hash = ""

    def fail(reason: str) -> SubjectRejected:
        receipt: Record = {
            "status": "subject_rejected",
            "passed": False,
            "reason": reason,
            "calls": task.calls,
            "targets": target_hash,
            "preflight": preflight_hash,
            "attempts": attempts,
            "artApproved": False,
            "published": False,
            "environmentStarted": False,
        }
        task.save("subject-decision", receipt)
        return SubjectRejected(receipt)

    if task.budget - task.calls < 6:
        raise fail("没有足够预算来完成独立结构预检、造型和主体实审")
    # 单独从题意提取，未接触候选、分镜或上次意见。先确定物理角色的计数单位，再让设计者展开。
    try:
        independent = infer_expectations(task, attempts=min(3, task.budget - task.calls - 5))
    except InvalidCandidate as error:
        raise fail("未取得自洽的独立结构要求") from error
    brief = independent.model_dump(exclude_none=True)
    task.save("subject-roles", brief)
    plan = blueprint(task, lens, attempts=min(4, task.budget - task.calls - 4), brief=brief)
    if not plan or task.budget - task.calls < 4:
        raise fail("没有有效的装配清单或剩余预算不足")
    try:
        targets: Structure = define_structure(task, lens, plan, draft=True, brief=brief)
    except InvalidCandidate as error:
        raise fail("核心约束不完整，无法客观验收") from error
    checked = preflight(task, plan, targets, independent=independent)
    preflight_hash = sha(encode(checked.decision))
    if not checked.decision["passed"]:
        raise fail(checked.decision["reason"])
    contract = checked.contract()
    plan, targets = checked.plan, checked.targets
    task.save("core-targets", targets.model_dump())
    task.save("subject-contract", contract)
    target_hash = sha(encode(contract))
    book = checked.decision["measures"]
    task.save("subject-measures", book)
    rig = RigState() if rig_enabled(plan, targets) else None
    seen: set[str] = set()
    feedback: Record | None = None
    images: tuple[tuple[str, bytes], ...] = ()
    for index in range(1, rounds + 2):
        controls: list[Record] = []
        room = task.budget - task.calls
        if room < 2:
            raise fail("不足以再做一次造型与实审")
        with _attempt(task, index):
            result: Record
            approval: Record | None = None
            targets = checked.targets
            try:
                if rig is not None:
                    initial, raw, targets, approval = build_rig(
                        task, lens, plan, targets, book, independent, rig, feedback
                    )
                else:
                    initial, raw = sculpt(
                        task,
                        lens,
                        deepcopy(plan),
                        targets=targets,
                        feedback=feedback,
                        previous=images,
                        attempts=min(3, room - 1),
                    )
            except InvalidCandidate as error:
                result = {
                    "passed": False,
                    "issues": [str(error).split("上版内容")[0][:280]],
                    "model": None,
                }
                task.save("verdict", result)
            else:
                task.save("source", raw)
                core = {f.id for f in targets.forms}
                controls = [part for part in raw["pieces"] if part["id"] in core]
                # 可选精修仅在多次自主重新设计的最后一稿运行，所有修改后统一做最终审查。
                if (
                    rig is None
                    and index >= 3
                    and index == rounds + 1
                    and refine
                    and task.budget - task.calls >= 18
                ):
                    limit = task.budget
                    try:
                        task.budget = limit - 2
                        initial = refine(
                            task, lens, deepcopy(plan), deepcopy(initial), deepcopy(raw)
                        )
                    except (CallLimit, InvalidCandidate) as error:
                        task.save("refinement-stop", {"reason": str(error)[:270]})
                    finally:
                        task.budget = limit
                if rig is not None:
                    # 完整骨架已在同一坐标系装配，禁止普通单件中心修正拉开关节或拆散分叉。
                    diagram = resolve_plan(task, deepcopy(plan), initial)
                    spec = match_light(task, register(task, initial, lens.rect), lens.rect)
                else:
                    spec, diagram = _prepare(task, lens, deepcopy(plan), initial)
                    if index > 1:
                        spec = fit_proportions(task, lens.rect, spec, diagram, targets)
                        spec = fit_sections(task, spec, diagram, targets)
                    else:
                        spec = fit_initial_sections(task, spec, diagram, targets)
                    spec = fit_measures(task, spec, diagram, targets, book)
                    spec = fit_spatial(task, spec, diagram, targets)
                if rig is None and diagram.get("chains"):
                    from toolkits.studio_chat.craft_articulation import fit_chains

                    spec = fit_chains(task, spec, diagram, targets, book=book)
                if rig is None:
                    spec = fit_junctions(task, spec, diagram, targets)
                if any(f.cavity == "open" for f in targets.forms):
                    spec = fit_shells(task, spec, diagram, targets)
                spec = fuse_sections(task, spec, diagram, targets)
                branch_errors: list[str] = []
                if any(b.fused for b in targets.branches):
                    spec = fuse_branches(task, spec, diagram, targets, diagnostics=branch_errors)
                    if (
                        rig is not None
                        and lens.form == "organic"
                        and task.reference
                        and not branch_errors
                    ):
                        from toolkits.studio_chat.craft_fork_reference import fit_fork_reference

                        alternate, record = fit_fork_reference(
                            spec, task.reference, lens.rect, diagram, targets, book
                        )
                        task.save(
                            "surface-fit",
                            {
                                **record,
                                "source": sha(encode(spec)),
                                "candidate": sha(encode(alternate)),
                            },
                        )
                        spec = alternate
                task.save("scene", spec)
                task.save("design", diagram)
                fingerprint = _geometry(spec)
                if fingerprint in seen:
                    result = {
                        "scene": sha(encode(spec)),
                        "passed": False,
                        "issues": ["几何没有变化，请改变控制点或装配结构"],
                        "model": None,
                    }
                    task.save("verdict", result)
                else:
                    seen.add(fingerprint)
                    result, images = inspect_subject(
                        task, spec, diagram, targets, measures=book, branch_errors=branch_errors
                    )
                if result["passed"]:
                    if sha(encode(book)) != checked.decision["measureHash"]:
                        raise ValueError("独立比例依据在验收期间发生变化")
                    if target_hash != sha(encode(checked.contract())) or (
                        approval is not None
                        and (
                            not approval["passed"]
                            or approval["source"] != target_hash
                            or approval["structure"] != targets.model_dump()
                        )
                    ):
                        raise ValueError("结构目标在验收期间发生变化")
                    attempts.append({"index": index, **result})
                    approved = ApprovedSubject(
                        spec,
                        diagram,
                        {
                            "status": "subject_accepted",
                            "preflight": preflight_hash,
                            "measureHash": checked.decision["measureHash"],
                            "passed": True,
                            "targets": target_hash,
                            **(
                                {
                                    "rigApproval": sha(encode(approval)),
                                    "activeStructure": targets.model_dump(),
                                }
                                if approval is not None
                                else {}
                            ),
                            "scene": result["scene"],
                            "design": sha(encode(diagram)),
                            "selected": index,
                            "calls": task.calls,
                            "attempts": attempts,
                            "artApproved": False,
                            "published": False,
                        },
                    )
                    approved.verify()
                    break
        attempts.append({"index": index, **result})
        feedback = {
            "按原清单完整重新设计": True,
            "原稿核心控制点（保留正确部分，按偏差重算错误部位）": controls,
            "读数说明": "actualOverTarget 是实测三边除以设计三边的倍率，1为符合。sections 是逐站相对宽度，和目标截面对齐。不要用改机位修正。",
            "测量偏差": result.get("measurements", []),
            "必须解决": result["issues"][:18],
            "三机位意见": result.get("model"),
        }
    else:
        raise fail("达到重做上限，仍无合格主体")
    task.save("subject-decision", approved.decision)
    return approved
