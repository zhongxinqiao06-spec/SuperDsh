"""由模型解释重复件的空间意图，应用前后用真实三维视图测量，缺乏证据时保留原稿。"""

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_inspection import side_view
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_occlusion import occlusion_report
from toolkits.studio_chat.scene_radial import RadialFit, Ring, array_evidence, dimensions

_PROMPT = """
核查题意要求的最重要的完整一周等角重复结构。只输出 {rings:[{center,axis,count,rows}]}，最多两组。
若没有明确的至少3个共轴等间隔同构方位，输出 {"rings":[]}。严禁把镜像对、非规则生物肢体、嵌套同心圆、半圈、螺旋或线性重复当作整周。
center 为已造出的公共枢轴实例ID，不得是重复件。axis 为世界转轴 x/y/z 或枢轴局部轴 localX/localY/localZ。X向右 Y向上 Z向观者。count 是题意所需完整方向数3~32，不能照抄实物现有数量。
rows 是同类零件行的二维数组，一行收集每个方位上同一子件的全部现有实例ID，数量不足或角度重叠也要收集。示例 [["a","b","c"],["d","e"]] 表示每个方向重复两个子件，第二行现有两个。每行以同一方位为起点，最能代表主体方向的一行放首行，侧边、面片、附属杆分别成行。禁止混入轴心、底座和固定外罩。同一实例只出现一次，标识只能来自实际零件表，不用计划ID。几何引擎负责判断是否缺件与是否修改。
"""


class _Intent(Contract):
    rings: list[Ring] = Field(max_length=2)


def _evidence(hero: Record, primary: list[str], protected: set[str]) -> Record:
    target = set(primary) | protected
    shots = []
    for view in (hero, side_view(hero)):
        rows = occlusion_report(view, target, width=360, height=210)["objects"]
        shots.append({r["id"] for r in rows if r["transmission"] >= 0.1 and r["projected"] >= 3})
    union = shots[0] | shots[1]
    report = scene_report({**hero, "width": 360, "height": 210, "samples": 1})
    objects = report["objects"]
    assert isinstance(objects, list)
    return {
        "front": sorted(set(primary) & shots[0]),
        "bothViewsCombined": sorted(set(primary) & union),
        "hidden": sorted(protected - union),
        "edge": [r["id"] for r in objects if r["touchesFrame"]],
    }


def refine_ring(hero: Record, ring: Ring, priority: set[str]) -> tuple[Record, Record]:
    """同一目标并行比较原相位与半步相位。可见方向不足、引入严重遮挡或裁切时拒绝。"""
    fit = RadialFit(hero, ring)
    initial = fit.measure()
    entry: Record = {"target": ring.model_dump(), "before": initial, "changed": False, "trials": []}
    protected = (priority & set(fit.parts) - set(fit.angles)) | {ring.center}
    visible = _evidence(hero, fit.rows[0], protected)
    initial.update(visible)
    if initial["regular"]:
        return hero, entry
    best: tuple[int, int, float] | None = None
    result = hero
    for half in (False, True):
        trial: Record = {"halfStep": half}
        entry["trials"].append(trial)
        try:
            proposed, new_ring, scale = fit.candidate(half)
            after = RadialFit(proposed, new_ring).measure()
            seen = _evidence(proposed, new_ring.rows[0], protected)
            after.update(seen)
            trial.update(measured=after, scale=round(scale, 6))
            if not after["regular"]:
                raise ValueError("实测方向仍未均分")
            if set(seen["edge"]) - set(visible["edge"]):
                raise ValueError("引入新裁切")
            if set(seen["hidden"]) - set(visible["hidden"]):
                raise ValueError("关键件在两面新受挡")
            coverage = len(seen["bothViewsCombined"])
            front = len(seen["front"])
            if coverage < ring.count or front < min(
                len(visible["front"]), initial["stats"][0]["distinct"]
            ):
                raise ValueError("实测方向未能完整显示")
            score = (coverage, front, scale)
            if best is None or score > best:
                best = score
                result = proposed
                entry.update(changed=True, after=after, selected=half)
        except ValueError as exc:
            trial["reason"] = str(exc)[:160]
    return result, entry


def spatial_refine(task: CreativeSession, plan: Record, hero: Record) -> Record:
    """仅在装配计划有效、静态且预算充足时增加一次语义核对。记录逐组复验和实际改动。"""
    log: Record = {"changed": False, "groups": []}
    if not plan.get("members") or task.budget - task.calls < 15 or hero.get("motions"):
        task.save("spatial", {**log, "skipped": "无静态计划或预算不足"})
        return hero
    try:
        table = dimensions(hero)
    except ValueError as error:
        task.save("spatial", {**log, "skipped": str(error)[:160]})
        return hero

    log["arrays"] = array_evidence(table)

    def check(data: Record) -> None:
        _Intent.model_validate(data)

    catalog = [
        [key, center.round(3).tolist(), size.round(3).tolist()]
        for key, (center, size) in table.items()
    ]
    try:
        answer = task.ask(
            "spatial-plan",
            _PROMPT,
            {"原始装配计划": plan, "实际零件表[ID,世界表面重心XYZ,跨度XYZ]": catalog},
            check,
            attempts=1,
        )
    except InvalidCandidate:
        task.save("spatial", {**log, "skipped": "空间意图无效，保持已生成几何"})
        return hero
    result = hero
    priority = {p["id"] for p in plan["members"] if p.get("show")}
    touched: set[str] = set()
    for ring in _Intent.model_validate(answer).rings:
        try:
            group = set(RadialFit(result, ring).angles) | {ring.center}
            if group & touched:
                raise ValueError("重复结构与已修复零件相交")
            candidate, item = refine_ring(result, ring, priority)
            if item["changed"]:
                touched.update(group)
                touched.update(key for row in item["after"]["rows"] for key in row)
                result = candidate
            log["groups"].append(item)
        except ValueError as exc:
            log["groups"].append(
                {"target": ring.model_dump(), "changed": False, "reason": str(exc)[:160]}
            )
    task.save("spatial", {**log, "changed": result is not hero})
    return result
