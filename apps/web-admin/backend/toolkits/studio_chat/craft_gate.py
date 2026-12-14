"""环境生成之前的实拍验收。几何与模型分别给出证据，任何一侧均不能覆盖另一侧的否决。"""

from toolkits.studio_chat.craft_branch_surface import missing_branch_surfaces
from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_measures import verify_measures
from toolkits.studio_chat.craft_seam_fusion import missing_seams
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_turntable import turntable
from toolkits.studio_chat.craft_verification import validate_audit
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import geometry_cache
from toolkits.studio_chat.workspace import encode, sha

_REVIEW = """
只验收主角本身，场地、环境灯和背景尚未生成。按用户题意、参考（如有）和三张无布景实拍独立检查。
逐一核对实际可辨的主件、关键轮廓、结构比例、主轴、收放与截面、分叉、贯通和开口、接点与支撑。留意远侧遮挡、错向、断缝和悬空。
不要把设计清单当成已呈现的证据。正视看似正确但斜侧或背面呈纸片、穿插、缺件时必须拒绝。只有题意确实需要的结构才检查。
只返回 {visible:{每一核心ID:[能实际认出的机位编号]},observations:[1到8条指出机位和具体部位的可见证据],defects:[0到12条阻塞问题，指出ID与具体修正方向],passed:布尔值}。机位从0到2。每个ID均须有键，不可辨写[]。每条文字不超过240字。有阻塞缺陷或主体与参考明显不符时填 false。
"""


def adjudicate(geometry: Record, views: list[Record], vote: Record | None) -> list[str]:
    """各关键组须在同一个机位获得实拍与投影的双重证据。每一实例至少被一个机位覆盖。"""
    groups = geometry["core"]
    reasons = list(geometry["issues"])
    if len(views) != 3 or not groups:
        return [*reasons, "三机位或关键组证据不完整"]
    if vote is None:
        return [*reasons, "没有有效的三机位主体复审"]
    validate_audit(vote, groups)
    if vote["passed"] is not True:
        reasons.extend(vote["defects"] or ["审图拒绝当前主体"])
    confirmed: set[int] = set()
    for key, ids in groups.items():
        actual = [set(row["visible"]).intersection(ids) for row in views]
        if not ids or set(ids).difference(*actual):
            reasons.append(f"{key} 有核心实例在所有机位均不可辨")
        seen = vote["visible"][key]
        if not seen or any(not actual[i] for i in seen):
            reasons.append(f"{key} 未获辨认或实拍与该机位的投影矛盾")
        elif set(ids).difference(*(actual[i] for i in seen)):
            reasons.append(f"{key} 仍有实例未被已确认的机位覆盖")
        else:
            confirmed.update(seen)
    if len(confirmed) < 2:
        reasons.append("只有单一方向的辨认证据，无法核对空间造型")
    return list(dict.fromkeys(reasons))


@geometry_cache()
def inspect_subject(
    task: CreativeSession,
    spec: Record,
    plan: Record,
    targets: Structure,
    *,
    measures: Record | None = None,
    branch_errors: list[str] | None = None,
) -> tuple[Record, tuple[tuple[str, bytes], ...]]:
    """归档可复拍的场景、机位与图片。模型只看到独立实拍，不接收几何结论或上一轮投票。"""
    try:
        geometry = measure_core(spec, plan, targets)
        if measures is not None:
            geometry["ratios"] = verify_measures(
                measures, geometry["forms"], geometry.get("articulation")
            )
            geometry["issues"].extend(geometry["ratios"]["issues"])
        geometry["issues"].extend(missing_seams(spec, plan))
        if branch_errors:
            geometry["issues"][:0] = branch_errors
        geometry["issues"].extend(missing_branch_surfaces(spec, plan, targets))
        views, pictures = turntable(spec, geometry["core"])
    except ValueError as error:
        failed: Record = {
            "scene": sha(encode(spec)),
            "passed": False,
            "issues": [f"主体复测失败 {str(error)[:220]}"],
            "model": None,
        }
        task.save("verdict", failed)
        return failed, ()
    for i, (_, pixels) in enumerate(pictures):
        task.journal(f"view-{i}.png", pixels)
    task.save("projections", views)
    task.save("measured", geometry)
    groups = geometry["core"]
    vote = None

    def confirm(value: Record) -> None:
        if isinstance(value.get("visible"), dict) and set(value["visible"]) != set(groups):
            raise ValueError(
                "visible 键必须逐字且仅含这些核心 ID，接点中的次要件不要列入 " + str(sorted(groups))
            )
        validate_audit(value, groups)
        # 同一部件在某些视角会完全被遮挡。只要通过票举出的机位与实拍冲突，
        # 在原有两次格式预算内让复核者重新读图，不透露正确机位或自动删掉错误编号。
        if value["passed"] and spec.get("forks") and not geometry["issues"]:
            for key, indices in value["visible"].items():
                if any(not set(groups[key]).intersection(views[i]["visible"]) for i in indices):
                    raise ValueError(
                        f"{key} 有机位辨认与实拍冲突。逐视角独立重查，只有能明确辨认该件才写入编号，"
                        "不可用镜像推断被遮挡的实体。不可辨或造型有误仍须拒绝。"
                    )

    if task.calls < task.budget and any(groups.values()):
        try:
            vote = task.ask(
                "core-review",
                _REVIEW,
                {
                    "核心ID及设计意图": {
                        m["id"]: m["shape"] for m in plan["members"] if m["id"] in groups
                    },
                    "接合意图": plan.get("joints", []),
                    "编号": [f"{i} {label}" for i, (label, _) in enumerate(pictures)],
                },
                confirm,
                pictures,
                attempts=min(2, task.budget - task.calls),
            )
        except InvalidCandidate:
            # 格式纠正耗尽才拒绝。供应商或日志故障由宿主处理，不重复提交未知请求。
            vote = None
    issues = adjudicate(geometry, views, vote)
    result = {
        "scene": sha(encode(spec)),
        "geometry": sha(encode(geometry)),
        "pictures": [sha(data) for _, data in pictures],
        "projections": sha(encode(views)),
        "passed": not issues,
        "issues": issues,
        "model": vote,
        "measurements": [
            {
                "key": r["instance"],
                "actualOverTarget": r["sizeRatio"],
                "sections": [s["actual"] for s in r["sections"]],
            }
            for r in geometry["forms"][:26]
            if "sizeRatio" in r
        ],
    }
    task.save("verdict", result)
    return result, pictures
