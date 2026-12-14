"""限次的空间草案、重建比较和两级编译。沿用同一 DSH 会话、模型与预算。"""

from dataclasses import dataclass
from itertools import combinations
from math import hypot
from time import perf_counter

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan_checks import commitments, plan_issues
from toolkits.studio_chat.craft_preflight import review_design
from toolkits.studio_chat.craft_proxy import prefer_proxy
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_rig_design import RULES, RigDraft, request_fields, sheet_ids
from toolkits.studio_chat.craft_rig_layout import Placement, layout_rig
from toolkits.studio_chat.craft_rig_mesh import coarse_measure, mesh_rig
from toolkits.studio_chat.craft_rig_rebuild import alternate_entries, rebuild_proxy
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.workspace import encode, sha


@dataclass
class RigState:
    """在同一件作品中复用已测量的最佳粗模，拒绝修改原始角色、比例与关节身份。"""

    best: Placement | None = None
    last_design: Record | None = None
    last_failures: list[str] | None = None


def _entry_hint(plan: Record, placement: Placement) -> str:
    """在口沿平面算出相邻中心距离，避免把不可能的插入间距推迟到精模。"""
    nodes = placement.design.parts
    forms = {f.id: f for f in placement.targets.forms}
    rows = [m for m in plan["members"] if (m.get("insertPose") or {}).get("offset") is not None]
    tight = []
    for a, b in combinations(rows, 2):
        if a["parent"] != b["parent"]:
            continue
        key = a["parent"]
        vessel = nodes[key]
        if not vessel.ends or vessel.wall is None:
            continue
        dx, dz = [
            x - y for x, y in zip(a["insertPose"]["offset"], b["insertPose"]["offset"], strict=True)
        ]
        x, _, z = forms[key].size
        gap = hypot(x * dx, z * dz) * (vessel.ends[1] - vessel.wall) / 2
        tight.append((gap, a["id"], b["id"]))
    if not tight:
        return ""
    gap, left, right = min(tight)
    return f"{left} 与 {right} 的口沿中心距约 {gap:.3g}，圆杆等径时 radius 两个值均须小于 {gap / 2:.3g}。按原设计直径复核，可调口部尺寸和杆径，不能改 offset。"


def _hints(placement: Placement) -> str:
    if not placement.proxy:
        return ""
    if placement.rig["chains"]:
        return "只改近端 start、姿态 axis 和实际位置。Y 上正，原设计中的画板 y 方向相反。根锚放在父件外缘，关节向外展开，避免两节对折。轴按近端指向远端。"
    if any(f.cavity == "open" for f in placement.targets.forms):
        return "插入件允许另写 axis 调整方位，从入口向外侧扇开，倾角仍需满足 insertPose；不可修改插入深度。附件应高于口沿，勿以弯折穿壁。"
    return "重新核对接点、截面和弯曲方向。"


def _measure(
    task: CreativeSession,
    index: int | str,
    plan: Record,
    placement: Placement,
    lens: Lens,
    book: Record,
    needs: Expectations,
    earlier: Placement | None,
    elapsed: float,
) -> tuple[list[str], Record]:
    draft = placement.design
    t = placement.targets
    rules = plan_issues(plan, t, commitments(task.brief, plan))
    rules.extend(requirement_issues(plan, t, needs, book["bindings"]))
    failures = [*placement.issues(), *[i["reason"] for i in rules]]
    audit: Record = dict(
        design=sha(encode(draft.model_dump())),
        rig=placement.rig,
        proxy=placement.proxy,
        solverAndProxyMs=round(elapsed * 1000, 3),
        structure=t.model_dump(),
        issues=failures,
    )
    if earlier is not None and earlier.proxy and placement.proxy:
        old, new = earlier.proxy, placement.proxy
        # 同一骨架但曲率或材质有改动时仍须重新核对实际几何，不能按代理总分放行。
        better = prefer_proxy(old, new)
        audit["comparison"] = dict(before=old["score"], after=new["score"], improved=better)
        if (
            not better
            and old != new
            and (
                new["faults"]
                or old["score"] > new["score"] + 0.25
                or any(new["best"].get(k, -1) < v - 0.15 for k, v in old["best"].items())
            )
        ):
            failures.append("重建使已通过的可见性退步或引入新冲突，应保留此前清晰的实体及锚点")
    if not failures:
        start = perf_counter()
        try:
            evidence = coarse_measure(plan, placement, lens)
            audit["coarse"] = evidence
            failures.extend(evidence["issues"])
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            failures.append(f"粗模编译失败 {str(exc)[:240]}")
        audit["coarseMs"] = round((perf_counter() - start) * 1000, 3)
    task.save(f"rig-probe-{index}", audit)
    return failures, audit.get("coarse", {})


def build_rig(
    task: CreativeSession,
    lens: Lens,
    plan: Record,
    targets: Structure,
    book: Record,
    needs: Expectations,
    state: RigState,
    feedback: Record | None,
) -> tuple[Record, Record, Structure, Record]:
    """新姿态按原题、同一角色与比例重新签认，拒绝时不细分，不借用旧稿审查。"""
    task.require_output()
    source = sha(encode({"plan": plan, "structure": targets.model_dump()}))
    context = request_fields(plan, targets)
    if state.last_design:
        context.update(上次空间设计=state.last_design, 空间复测=state.last_failures)
    if feedback:
        context["上轮须修复"] = feedback["必须解决"]
    trial = 0
    accepted: Placement | None = None
    measured: Record = {}
    refine = (
        lens.form == "organic"
        and bool(sheet_ids(plan, targets))
        and any(b.fused for b in targets.branches)
    )
    if refine:
        from toolkits.studio_chat.craft_sheet_contact import free_sheets

        contours = [
            b.root
            for b in targets.branches
            if b.fused and any(f.id == b.root and f.kind == "long" for f in targets.forms)
        ]
        seats_required = [k for k, _, _ in free_sheets(plan, targets)]
        context["执行字段要求"] = {
            "下列母件必须补 contour，位置不得等于0或1，保留锐钝和曲率": contours,
            "下列贴片必须同时补 station 和 radial": seats_required,
            "放样说明": "以已冻结的主轴为准，优先保留薄片法向。不要复制旧草稿的错误斜轴。可省略 normal 和 chord，由程序按世界包络推导。",
        }

    def validate(raw: Record) -> None:
        nonlocal accepted, trial, measured
        trial += 1
        draft = RigDraft.model_validate(raw).continuous_material(targets)
        if any(p.extent for p in draft.parts.values()) and not (refine and feedback and state.best):
            raise ValueError("仅在已制网后退回的有机曲面修订中可提议 extent")
        # 落点径向和伸展方向是两个独立约束。只有已成形候选未通过验收且未声明弦向，
        # 才试验沿指定径向的面内投影，仍须复核装配、尺寸和多视图。
        if state.best is not None and feedback:
            from toolkits.studio_chat.craft_sheet_contact import radial_chord

            for k, node in draft.parts.items():
                if (
                    node.station
                    and node.radial
                    and node.chord is None
                    and k in state.best.design.parts
                ):
                    prior = state.best.design.parts[k]
                    if prior.chord is None and prior.radial == node.radial:
                        node.chord = radial_chord(node.radial, targets, k)
        if refine:
            missing = [
                f"{k}.contour"
                for k in contours
                if k not in draft.parts or not draft.parts[k].contour
            ]
            missing.extend(
                f"{k}.station 和 radial"
                for k in seats_required
                if k not in draft.parts or not draft.parts[k].station
            )
            if missing:
                raise ValueError(
                    "请在 parts 里补齐 "
                    + ", ".join(missing)
                    + "。contour 含 5~9 站，位置严格在(0,1)，宽度在(0,1]，最宽处为1。"
                )
        if plan.get("chains") and "frame" not in raw:
            raise ValueError(
                "请在顶层用 frame 声明位置来自 board（y向下）或 world（Y向上），方向始终为世界轴。"
            )
        start = perf_counter()
        initial = layout_rig(plan, targets, draft)
        placement, rebuild = rebuild_proxy(plan, targets, initial)
        if rebuild["trials"]:
            task.save(f"rig-rebuild-{trial}", rebuild)
        issues, coarse = _measure(
            task, trial, plan, placement, lens, book, needs, state.best, perf_counter() - start
        )
        if issues and coarse.get("issues"):
            for step, alternative in enumerate(alternate_entries(plan, placement, coarse), 1):
                start = perf_counter()
                try:
                    rebuilt = layout_rig(plan, targets, alternative)
                except ValueError:
                    continue
                checked, probe = _measure(
                    task,
                    f"{trial}-entry-{step}",
                    plan,
                    rebuilt,
                    lens,
                    book,
                    needs,
                    state.best or placement,
                    perf_counter() - start,
                )
                if not checked:
                    placement, issues, coarse = rebuilt, [], probe
                    break
        state.last_design = placement.design.model_dump(exclude_none=True)
        state.last_failures = issues
        if issues:
            axes = rebuild.get("axes", {})
            improved = {k: [round(v, 4) for v in axis] for k, axis in axes.items()}
            raise ValueError(
                _entry_hint(plan, placement)
                + _hints(placement)
                + " / ".join(issues[:5])
                + (f" 请保留改善后的方向 {improved}" if improved else "")
            )
        accepted, measured = placement, coarse

    room = task.budget - task.calls
    if room < 2:
        raise InvalidCandidate("rig-design", "没有足够预算完成空间设计和三视复核", {}, 0)
    rules = RULES
    if sheets := sheet_ids(plan, targets):
        from toolkits.studio_chat.craft_sheet_contact import free_sheets

        context["可定位的独立贴片，子件、母件和根端"] = free_sheets(plan, targets)
        context["必须真实共用同一种材质的根和各枝"] = [
            [b.root, *b.arms] for b in targets.branches if b.fused
        ]
        rules += """
可定位的独立贴片请给 station 和 radial，station 是根部从母件负轴端到正轴端的分数(0,1)，radial 是从母轴指向挂点的世界向量。镜像配对选择同一 station 和沿截面某轴相反的径向分量，chord 向体外延伸，不能让两件全挤在同一侧。共根枝不填 station。共根分叉的展开方向取母件主轴横向，不能向后插入母体。
长轴共根母件请结合参考给出 contour: 5~9 对[轴向位置,相对宽度]用于细化真实轮廓，取代粗略截面。正端接分叉。钝端需在极靠近起点的数站快速增宽并圆滑过渡，避免两端尖、中央菱形。收束端注意根粗与叶宽。轮廓的格式同 outline。使用 bend 表达流线的整体起伏。全息要求必须在 hologram 填实际使用的材质ID，设计发光亮度与明暗层次。"""
        rules += f"""
实心薄片 {sorted(sheets)} 用 loft。只对这些薄片可补 normal:[x,y,z] 纠正厚度法向，chord:[x,y,z] 指定从根到尖的伸展方向。两者是世界向量且须垂直，不能用法向当作生长方向。按实际包络核对法向，未倾斜时法向应沿最短边。若有 opposedAxis，双枝的 chord 在该世界轴上依次为负、正。省略 chord 时程序按指定展开侧或面内长边推导。共根各枝与母体共用材质ID。
用 outline 指定片在面内从根到尖的形状，3~9对[沿chord位置,相对面内宽]，位置严格递增且在(0,1)，首站≤0.25、末站≥0.75，宽在(0,1]且最宽站取1。它与原法向 sections 独立。流线轮廓给出合理的变宽和收尖，弯曲用 bend。需向两侧展开的分叉避免两片平行或贴合，检查弦向夹角与包络能否留出清晰负空间。"""
    if refine and feedback and state.best:
        context["保留身份与承诺，重做薄面"] = {
            "可修改薄片的世界包络": sorted(sheet_ids(plan, targets)),
            "各零件的独立有向比例约束": book["ratios"],
            "上一轮执行后的分叉轴，按此轴负、正顺序给 chord": [
                b.model_dump() for b in state.best.targets.branches
            ],
        }
        rules += """
本次复审后修订可另给薄片 extent:[世界宽,高,深] 克服最初的包络过小、错向、投影太薄。按真实朝向分配世界跨度，根部与中段保留相应体量，勿沿用导致原缺陷的形状。请让弦长与根到尖走势匹配，注意独立比例仍须通过，长轴母件的总体尺寸与分叉身份不可修改。修改须重新粗模和独立复审，禁止调整原有的数量与比例要求。"""
    if plan.get("chains"):
        rules = rules.replace(
            "以整体底部中心为原点，悬空作品用整体重心。不要使用画板像素的绝对位置。",
            "顶层必填 frame。沿用草图位置选择 board，所有绝对点 center、start、end 均按 1200×700 画板 y 向下；若另以地面为零点重排则选 world，绝对点 Y 向上。axis 和 bend 是向量，始终用世界 Y 向上。绝不能将原画板绝对点当作 world。",
        )
    if any(m.get("insertPose") for m in plan["members"]):
        rules = rules.replace("禁止填写 radius、size、segments", "禁止填写 size、segments").replace(
            "仅关节链内可以填写 start/end/axis",
            "仅关节链可写 start 和 end，insert 或关节链可写 axis",
        )
        rules += """
插入件特例：只为 insert 的独立长杆填写 axis 和 radius:[横向半径,深向半径]，两值使用同一设计单位，依据实物的杆径，不能把斜杆的整件世界包络当截面。按入口偏移和内径验算通过间距，选择不互穿的杆径和方位，入口间距需大于半径之和。相邻细杆入口接近时须避免地下部分相交。开口件、其它构件不写 radius。"""
    raw = task.ask("rig-design", rules, context, validate, attempts=min(3, room - 1))
    if accepted is None:
        raise InvalidCandidate("rig-design", "没有可执行的粗模", raw, trial)
    selected: Placement = accepted
    candidate = selected.targets
    receipt: Record = dict(
        source=source,
        probe=sha(encode(measured)),
        design=sha(encode(raw)),
        solvedDesign=selected.design.model_dump(exclude_none=True),
        structure=candidate.model_dump(),
        pose=selected.rig["parts"],
        passed=False,
    )
    if seats := selected.rig.get("sheetSeats"):
        receipt["sheetSeats"] = seats
    if candidate != targets or selected.design != RigDraft.model_validate(raw) or seats:
        if task.budget - task.calls < 2:
            raise InvalidCandidate("rig-review", "姿态改变，预算不足以独立复审和实测", raw, trial)
        preview = None
        evidence = None
        if sheet_ids(plan, candidate) and measured.get("forks"):
            from toolkits.studio_chat.craft_rig_mesh import preview_surfaces

            preview, evidence = preview_surfaces(plan, selected, lens)
            task.journal("rig-surface.png", preview)
            receipt["surface"] = dict(sha256=sha(preview), facts=evidence)
        vote = review_design(
            task,
            0,
            plan,
            candidate,
            needs,
            book["bindings"],
            shell=measured.get("shell"),
            preview=preview,
            evidence=evidence,
            pose={
                k: {p: [round(v, 4) for v in part[p]] for p in ("start", "end", "center")}
                for k, part in selected.rig["parts"].items()
            },
        )
        receipt["review"] = vote.model_dump()
        if not vote.passed or vote.bindings != book["bindings"]:
            state.last_failures = vote.defects or ["实体映射发生变化"]
            task.save("rig-approval", receipt)
            raise InvalidCandidate("rig-review", " / ".join(state.last_failures), raw, trial)
    receipt["passed"] = True
    task.save("rig-approval", receipt)
    state.best = selected
    try:
        start = perf_counter()
        spec, controls = mesh_rig(plan, selected, lens, coarse=False)
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise InvalidCandidate("rig-compile", str(error), raw, trial) from error
    task.save(
        "rig-compiled",
        dict(
            elapsedMs=round((perf_counter() - start) * 1000, 3),
            approval=sha(encode(receipt)),
            source=sha(encode(controls)),
            scene=sha(encode(spec)),
        ),
    )
    return spec, controls, candidate, receipt
