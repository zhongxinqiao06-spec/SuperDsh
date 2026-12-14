"""将同一份已解装配按两级密度编译，保留空间单位、容器截面与独立零件身份。"""

from copy import deepcopy

import numpy as np

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_branch_surface import preview_forks
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_rig_layout import Placement
from toolkits.studio_chat.craft_sculpt import check_fork_meshes, sculpture
from toolkits.studio_chat.craft_shell_fit import fit_shells, shell_report
from toolkits.studio_chat.craft_shell_mesh import compile_shells
from toolkits.studio_chat.craft_solid_compile import compile_solids, isolate_seams
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest


def _relative(parts: Record, lens: Lens) -> tuple[Record, float]:
    # 统一取端点包围盒中心并限制近裁剪面。后续取景仅做整组相似变换，不单件重排。
    plane = Projection(Camera.model_validate(lens.world()["camera"]))
    ends = np.array([[r["start"], r["end"]] for r in parts.values()])
    origin = (ends.min(axis=(0, 1)) + ends.max(axis=(0, 1))) * 0.5
    span = float(np.linalg.norm(ends - origin, axis=-1).max())
    factor = min(1.0, plane.focal * 0.65 / max(span, 1e-8))
    result = deepcopy(parts)
    for row in result.values():
        for name in ("start", "end", "center"):
            row[name] = ((np.asarray(row[name]) - origin) * factor).tolist()
        row["radius"] = (np.asarray(row["radius"]) * factor).tolist()
    return result, factor


def mesh_rig(
    plan: Record, placement: Placement, lens: Lens, *, coarse: bool
) -> tuple[Record, Record]:
    """同一解仅更换采样密度；两级均用原场景编译器检查合法性，精模才参与正式构图。"""
    design = placement.design
    parts, factor = _relative(placement.rig["parts"], lens)
    plane = Projection(Camera.model_validate(lens.world()["camera"]))
    targets = placement.targets.model_copy(deep=True)
    for f in targets.forms:
        f.size = [d * factor for d in f.size]
    controls: Record = {}
    shells = []
    for key, node in design.parts.items():
        if node.kind == "vessel":
            center = parts[key]["center"]
            x, y, z = np.linalg.solve(plane.axes.astype(float), center)
            ratio = float(plane.focal / (plane.focal + z))
            shells.append(
                dict(
                    id=key,
                    at=[float(600 + x * ratio), float(350 - y * ratio), -float(z)],
                    segments=8 if coarse else 32,
                    **node.model_dump(
                        include={"material", "kind", "ends", "offset", "wall", "bottom"},
                        exclude_none=True,
                    ),
                )
            )
        else:
            row = node.model_dump(
                include={"kind", "material", "bend", "outline"}, exclude_none=True
            )
            if "bend" in row:
                row["bend"] = [v * factor for v in row["bend"]]
            controls[key] = row
    pieces = compile_solids(plan, targets, parts, controls, coarse=coarse, lens=lens)
    raw = compile_shells(
        dict(
            pieces=[*pieces, *shells],
            materials=[m.model_dump(exclude_none=True) for m in design.materials],
            hologram=design.hologram,
        ),
        targets,
    )
    spec = sculpture(lens, raw, framed=not coarse, solved=True)
    spec = isolate_seams(spec, plan, placement.targets)
    if seats := placement.rig.get("sheetSeats"):
        from toolkits.studio_chat.craft_sheet_contact import compensate_cut, fit_terminals

        if any(b.fused for b in placement.targets.branches):
            compensate_cut(
                spec, preview_forks(spec, plan, placement.targets), plan, placement.targets
            )

        fit_terminals(spec, seats)
    check_fork_meshes(spec, targets)
    return spec, raw


def preview_surfaces(plan: Record, placement: Placement, lens: Lens) -> tuple[bytes, Record]:
    """用粗模端环与成像提供证据，避免用相同根点推断远端也未分离。"""
    from toolkits.studio_chat.craft_joint_probe import Probe
    from toolkits.studio_chat.scene import render_scene

    spec, _ = mesh_rig(plan, placement, lens, coarse=True)
    fused = preview_forks(spec, plan, placement.targets)
    probe = Probe(fused)
    gaps = {
        k: round(float(np.linalg.norm(probe.vector(k, row["parent"], row["end"]))), 6)
        for row in placement.rig.get("sheetSeats", [])
        for k in [row["id"]]
    }
    return render_scene(fused), dict(
        ports=fused["forks"],
        surfaceGaps=gaps,
        mounts={
            row["id"]: dict(parent=row["parent"], station=round(row["station"], 5), end=row["end"])
            for row in placement.rig.get("sheetSeats", [])
        },
        materialIds={k: v.material for k, v in placement.design.parts.items()},
    )


def coarse_measure(plan: Record, placement: Placement, lens: Lens) -> Record:
    """对代理体无法确认的接缝交汇、内腔和插入段，用低分段真实拓扑再做一次筛查。"""
    spec, _ = mesh_rig(plan, placement, lens, coarse=True)
    result: Record = dict(issues=[])
    if any(b.fused for b in placement.targets.branches):
        spec = preview_forks(spec, plan, placement.targets)
        result["forks"] = spec["forks"]
    result["faces"] = len(prepare_rest(spec)[1].owner)
    if any(f.cavity == "open" for f in placement.targets.forms):
        # 粗采样的口沿是内接多边形。按真实网格校正整组入口，保留同一公差和分离判据。
        fitted = fit_shells(None, spec, plan, placement.targets)
        result["entryCorrection"] = fitted is not spec
        result["shell"] = shell_report(fitted, plan, placement.targets)
        result["issues"].extend(result["shell"]["issues"])
    return result
