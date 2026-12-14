"""实拍审图后的局部重建。模型负责提出新拓扑，几何复核与换位审图共同决定是否提交。"""

from pydantic import ValidationError

from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_inspection import (
    guard_form,
    inspect_form,
    side_view,
)
from toolkits.studio_chat.craft_multijoint import joint_regressions, joint_report
from toolkits.studio_chat.craft_readability import focus_groups, readability
from toolkits.studio_chat.craft_rebuild import REBUILD
from toolkits.studio_chat.craft_rebuild_scope import compile_candidate, prove_addition, scope_for
from toolkits.studio_chat.craft_semantics import semantic_report
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha


def _screen(plan: Record, measured: Record, semantic: Record) -> Record:
    groups = focus_groups(plan, measured["identity"])
    return {
        "issues": semantic["issues"],
        "hidden": measured["hidden"],
        "silhouette": measured["silhouette"],
        "joints": measured["joints"],
        **{k: readability(measured[k]["objects"], groups) for k in ("front", "side")},
    }


def safeguards(old: Record, new: Record) -> list[str]:
    """逐一保护两机位的识别特征和冻结装配边，禁止用改坏另一处来抵销改善。"""
    baseline = {(r["code"], r["id"], r.get("parent")): r for r in old["issues"]}
    problems = []
    for issue in new["issues"]:
        prior = baseline.get((issue["code"], issue["id"], issue.get("parent")))
        if not prior or (issue["blocking"] and not prior["blocking"]):
            problems.append(f"{issue['id']} {issue['reason']}")
        elif issue.get("distance", 0) > prior.get("distance", 0) + 1e-5:
            problems.append(f"{issue['id']} 越界加深")
    gaps = {(r["child"], r["parent"]): r["relative"] for r in new["joints"]}
    physical = {(r["child"], r["parent"]): r["gap"] for r in new["joints"] if "gap" in r}
    for link in old["joints"]:
        pair = link["child"], link["parent"]
        if gaps.get(pair, float("inf")) > max(0.005, link["relative"] + 0.0001) or (
            "gap" in link and physical.get(pair, float("inf")) > link["gap"] + 1e-5
        ):
            problems.append(f"{pair[0]} 与 {pair[1]} 原有连接丢失或间隙扩大")
    for view in ("front", "side"):
        before, after = old[view], new[view]
        if (
            after["score"] + 0.025 < before["score"]
            or after["effective"] < before["effective"] * 0.82
        ):
            problems.append(f"{view} 主体可读性下降")
        for name, value in before["scores"].items():
            if after["scores"].get(name, 0) < value - 0.15:
                problems.append(f"{view} 关键件 {name} 受挡")
    a, b = old["silhouette"], new["silhouette"]
    if a and a["confidence"] >= 0.6 and (not b or b["error"] > a["error"] + 0.003):
        problems.append("参考剪影劣化")
    return problems


def remodel(
    task: CreativeSession, lens: Lens, plan: Record, hero: Record, reviews: list[Record]
) -> Record:
    """最多重提一次。仅在新件通过量测与复审后替换 plan.identity，既有成员绑定不变。"""
    log: Record = {
        "changed": False,
        "callsBefore": task.calls,
        "callsLeft": task.budget - task.calls,
    }

    def finish(reason: str, chosen: Record = hero) -> Record:
        log.update(
            reason=reason,
            changed=chosen is not hero,
            callsAfter=task.calls,
            selectedSHA256=sha(encode(chosen)),
        )
        task.save("rebuild-audit", log)
        return chosen

    # 保留动画、布景、摄影和交付终审的调用空间，低预算不启动半程重建。
    room = task.budget - task.calls - 10
    if room < 2 or hero.get("motions") or not plan.get("members"):
        return finish("预算不足、已绑定运动或没有装配图")
    base = inspect_form(hero, plan, task.reference, lens.rect)
    initial = _screen(plan, base, semantic_report(plan, hero))
    pending = [v.get("remaining", [])[:3] for v in reviews if v.get("remaining")][-2:]
    contacts = joint_report(plan, hero)
    log.update(before=initial, contactsBefore=contacts, originalSHA256=sha(encode(hero)))
    if not (
        initial["issues"] or initial["hidden"] or contacts["issues"] or pending or task.reference
    ):
        return finish("实测与审图均未提出重建需求")
    scope = scope_for(plan, hero, base["identity"], initial, contacts)
    allowed = set(scope.directory["editable"])
    log.update(editable=sorted(allowed), missing=scope.missing, linked=scope.directory["linked"])
    if not allowed and not scope.missing:
        return finish("无可安全重建的独立件")
    front = save_version(task, "rebuild-source", hero)
    side = render_scene(side_view(hero))
    task.journal("rebuild-source-side.png", side)
    candidate: Record = {}
    candidate_plan = plan

    def check(data: Record) -> None:
        nonlocal candidate, candidate_plan
        trace: Record = {}
        try:
            proposed, trial = compile_candidate(plan, hero, scope, data, trace)
            after = inspect_form(proposed, trial, task.reference, lens.rect)
            measured = _screen(trial, after, semantic_report(trial, proposed))
            latest = joint_report(trial, proposed)
            trace.update(candidateSHA256=sha(encode(proposed)), measured=measured, contacts=latest)
            prove_addition(proposed, trace["added"], after, measured, latest, trace)
            veto = guard_form(base, after) + safeguards(initial, measured)
            veto += joint_regressions(contacts, latest)
            if veto:
                trace["reasons"] = veto
                raise ValueError("、".join(veto[:4]) + "。缩小范围，保持其余部件和接点。")
        except ValueError as exc:
            reason = str(exc)[:260]
            if isinstance(exc, ValidationError):
                error = exc.errors(include_input=False, include_url=False)[0]
                reason = f"{error['loc']} {error['msg']}"
            trace.setdefault("reasons", [reason])
            log.setdefault("rejected", []).append(trace)
            raise ValueError(reason) from None
        candidate, candidate_plan = proposed, trial
        log.update(after=measured, candidate=trace, added=trace["added"])

    try:
        data = task.ask(
            "rebuild",
            REBUILD
            + "这是装配求解后的实拍。只修正仍可证实的主体缺陷。优先恢复结构连通、截面过渡、孔洞与正确比例，保留有效的接点、剪影与各视角细节。只改能证明有问题的最少零件，禁止用增厚放大遮挡其他件。实测坐标单位与设计草图不同。",
            {
                "当前世界空间": scope.directory,
                "实测待修": scope.issues[:8],
                "双机位关键遮挡": sorted(set(initial["hidden"]) & allowed),
                "必须维持的实体连接": scope.contacts,
                "待恢复的设计接点": plan.get("joints", []),
                "端面约束": [[r["child"], r["parent"], r["end"]] for r in contacts["contacts"]],
                "参考剪影": initial["silhouette"],
                "先前审图线索，须核对当前图片": pending[-1:],
                "范围": "优先单独补建一个可证明的 missing 设计件，否则选 editable 中一件。只有需联动时才同时选 linked 中直接或间接相连的邻件。",
            },
            check,
            (("装配完成的主视图", front), ("同一实体斜侧面", side)),
            attempts=min(2, room - 1),
        )
        log.update(edited=[r["id"] for r in data["pieces"]], diagnosis=data["reason"])
        image = save_version(task, "rebuild-proposal", candidate)
        other = render_scene(side_view(candidate))
        task.journal("rebuild-proposal-side.png", other)
        all_ids = {o.id for o in prepare_rest(hero)[0].objects}
        new_ids = all_ids | set(log["added"])
        diagnostics = {
            "before": metrics(hero, front, all_ids, task.reference),
            "after": metrics(candidate, image, new_ids, task.reference),
            "geometryBlockers": [],
            "oblique": {
                "before": metrics(side_view(hero), side, all_ids),
                "after": metrics(side_view(candidate), other, new_ids),
            },
        }
        use, vote = compare(
            task,
            "rebuild-review",
            front,
            image,
            diagnostics,
            "主体双视角的有形结构。核对细小接点、零件相互位置、完整轮廓和自然连续性，忽略环境。不要把更粗、更亮等同于更准确。",
            (side, other),
            attempts=1,
        )
    except InvalidCandidate as failure:
        return finish(str(failure)[:230])
    reviews.append(vote)
    log["blockers"] = vote["blockers"]
    if use:
        chosen = finish("结构复测通过，匿名复审选择重建稿", candidate)
        # 所有校验、模型回执和日志持久化成功后再提交身份增量，任何异常保持原计划。
        if candidate_plan is not plan:
            plan["identity"] = candidate_plan["identity"]
        return chosen
    return finish("复审未支持重建，保留原结构")
