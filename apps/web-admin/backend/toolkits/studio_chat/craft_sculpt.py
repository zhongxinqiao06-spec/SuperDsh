"""表面造型、主体局部轮廓测量与三维装配。统一画板坐标，无外部网格与纹理。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
from PIL import Image

from toolkits.studio_chat.art_direction import BAND
from toolkits.studio_chat.art_framing import frame_subject
from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.art_projection import Projection, compile_layer
from toolkits.studio_chat.craft_condition import regularize_panels
from toolkits.studio_chat.craft_continuous import attached_blade, open_basin
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_outline import outline
from toolkits.studio_chat.craft_parametric import PARAMETRIC, compile_parameters
from toolkits.studio_chat.craft_pattern import Orbit, recover_pattern, repeat_radial
from toolkits.studio_chat.craft_seam import stitch_spines
from toolkits.studio_chat.craft_shell import align_rail, fair_panel, fair_shell
from toolkits.studio_chat.craft_shell_mesh import SHELL_RULE, compile_shells, vessel_component
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.craft_trace import TRACE_RULE, compile_trace, trace
from toolkits.studio_chat.craft_turning import TURNING, apply_axes
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import Camera, Scene, _build, prepare
from toolkits.studio_chat.scene_patch import patch_mesh

_FORM = (
    BAND
    + """
你负责主角三维雕刻，不生成背景、粒子和环境。仅返回 {materials:[...],pieces:[...],hologram:[用全息材质的ID，非全息留空]}。
装配草图是持久身份清单，优先保持全部id原拼写，不翻译或改写。同组多件围绕共轴应共用同一个orbit而非另外复制相同位置。长连续主形体由一条曲线贯穿，两端及中段不得另叠球。半透明表面中的高光由渐变、菲涅尔与点阵表达，不要创造参考中没有的内层几何。
所有部件对准分镜的1200×700画板坐标，左上为0,0。第三轴z是相对主角中心朝镜头凸出的像素数，主体轴线通常在0附近；靠近观众为正，远离为负。形体必须连接，能从左右侧面观看。
materials元素{id,color:'#RRGGBB',metallic:0~1,roughness:0~1,emission:0~3,opacity:可选不透明度0.05~1,surface:可省略}。透明介质要真实建出各层和内部结构，薄玻璃通常0.15~0.35，全息或半透发光体通常0.55~0.85，实物省略。除上述band外，还可用surface={kind:'gradient'上原色下第二色或'radial'纵向分瓣或'grid'格纹或'stripes'平面重复条纹或'grain'颗粒,color:'#RRGGBB',repeat:[横向次数整数1~128,纵向次数整数1~128],fill:图案占比0.01~1,emission:第二色发光0~8}。发光造型要保留中间调和体积，避免整体发白。普通表面不过曝。
pieces每项必有 id、kind、material (引用已定义ID)。同类id唯一，简短英文。只允许以下类型及字段，坐标单位均为像素。
1. kind=loft，points:[[x,y,z,正面法向半径,厚度方向半径],...]，沿三维曲线变截面造型。只有首尾可双零。避免两个相邻截面重合。
2. kind=tube，points:[[x,y,z],...]，radius:正数。可用来塑造细缆、表面线、轮廓、刻痕。以上曲线可设segments每圈6~48，steps段间1~8。不再写at和size。
3. kind=box/cylinder/cone/sphere/torus，at:[中心x,y,z]，size:[宽,高,厚]，可选rotation:[rx,ry,rz]依次XYZ度角。torus是正对屏幕立环，size为[主圈宽,主圈高,管粗]。圆形可选segments整数8~48。
4. kind=lathe 旋转体，at:[中轴x,中心y,z], profile:[[半径像素,相对中心向上高度像素],...]高度相对中心上正下负，从底到顶例如[-高度/2到+高度/2]，轴向世界Y。可选segments整数8~48，不能写size。
5. kind=patch 可弯曲的自由薄壳，grid为3或4行，每行等长3或4个[x,y,z]控制点，沿横纵向双向贝塞尔。每行从左至右，每列从上至下，不得有重合或折叠。thickness可选厚度像素。适合有弧度的薄翼、叶片、瓦面和异形面板。弯曲要留出空间。
loft可设twist沿轴扭转度数，roundStart或roundEnd布尔值使对应零半径端平滑圆钝。相同形的切片用一个外壳加gradient，避免多个壳面相交。重复直线排列的基础件用count与step:[dx,dy,dz]等间隔像素。尺寸与深度匹配。
6. kind=rail，edges为3或4组左右边界点对[[[x,y,z],[x,y,z]],...]，从根到末端排列，不交叉。camber为横向中拱像素，thickness为厚度像素。适合渐缩且弯曲的薄片。两端仍保留微小宽度。
7. 斜向拉杆、连接轴直接用tube给两个端点和半径。围绕任意支点复制用orbit:{axis:"x"或"y"或"z",center:[x,y,z],count:2~32,sweep:360}，如绕正面中心旋转请用z轴。与step互斥，无需零增量。torus默认正立，横放才绕x轴90度。
8. kind=blade 有厚度的流线型分枝，parent:所依附的独立loft或trace的id，points:[[根部x,y,z],[弯曲控制点x,y,z],[尖端x,y,z]]，中间控制点可有两个。width为最大总宽，thickness为最大总厚，均为正像素，可选twist扭转度数。根部自动锚定到指定侧真实网格，宽厚沿弧线自然收尖。分叉应使用共享根部、独立尖端的两个blade。每个分枝独立id。仅写上述字段与id、material、kind。
9. kind=basin 适合profile标为basin的敞口凹面。at:[圆口中心x,y,z]，radius为开口半径，depth为正凹深，自动生成连续抛物面。局部开口朝上，rotation:[90,0,0]开口朝观者。与同轴torus共享口沿中心，basin的rx应为torus的rx加90度。不得用镂空支架替代连续表面。
参考装配图的ID与主从连接，允许把连续曲面合成一件，保留主要承载件ID。画板尺寸为绝对坐标，按各截面的半径而非直径建模。轮廓测量比初始比例估计更优先。不要用独立发光壳或内核覆盖已有表面，色带、发光和点阵用同一个材质表达。相互套合须留出开口让关键内件露出。只输出主角及其所属零件，最多26件，总计16000三角面以内，紧凑JSON约2600 tokens。
"""
)

_ORGANIC = """
长而扁、有尖端的外伸有机附肢首选blade。近侧根部z取正，远侧取负，依照弧线充分向外展开，尖端须伸出母体轮廓，根部与尖端不能重合，改变纵深与方向分开近远两侧。不要用矩形patch模拟这些附肢或体内色斑。
有机形体主躯干必须用单条loft贯穿，至少13个截面，合理的钝端、弯曲和渐细末端；独立塑造每个附肢，靠近镜头一侧要通过z值表现前后差，不能全贴在一个平面。真实还原眼部和口线等辨识特征，置于体表外沿。侧面、腹部发光颜色不同可用gradient。
点阵、网格或全息质感必须把相应主材质id也写进顶层hologram数组；gradient中color决定下侧色，材料底色决定上侧色。主形轮廓必须保持柔顺，不把采样噪点带入曲面；眼部放在朝向观众一侧外表，z需接近该处厚度半径。\n若有参考测量，样本是画板[x,中心y,垂直半径]的粗估，自行平滑去除噪声和局部尖刺。测量可能因明暗截断，一定用视觉补齐首尾与薄片。充分利用画面参考细节。
"""
_RIGID = """
对于轴对称弧形主结构优先用lathe多段渐变半径塑造流畅的连续轮廓。按已确定的结构表现分色、结构线与真实附属物。所有长线的端点必须和支撑位置一致。横向环绕的分色用band，禁止把表面图案单列为pieces。"""


def _component(base: Record, part: Record, *, sheet_axis: list[float] | None = None) -> Record:
    plane = Projection(Camera.model_validate(base["camera"]))
    pitch = 20 / plane.focal

    def convert(coords: list[float]) -> list[float]:
        x, y, z, *rest = coords
        depth = 20 - z * pitch
        if depth <= 0:
            raise ValueError("局部深度穿过镜头")
        return [x, y, depth, *rest]

    if "orbit" in part:
        pattern = Orbit.model_validate(part["orbit"])
        # 重复声明同一数量没有歧义，出现不同数量或第二套排布则拒绝。
        if "step" in part or (
            "count" in part and (type(part["count"]) is not int or part["count"] != pattern.count)
        ):
            raise ValueError("环形阵列不能与直线阵列混用")
        component = _component(base, {k: v for k, v in part.items() if k not in {"orbit", "count"}})
        return repeat_radial(component, pattern, plane.world(convert(pattern.center)))
    if part.get("kind") in {"patch", "rail", "lathe", "basin"} and "count" in part:
        step = part.get("step")
        if (
            type(part["count"]) is not int
            or not 2 <= part["count"] <= 256
            or not isinstance(step, list)
            or len(step) != 3
            or not all(type(v) in (float, int) and abs(v) <= 10000 for v in step)
            or not any(step)
        ):
            raise ValueError("重复曲面应补充非零三元 step，或删除 count 并逐件给出不同的控制网")
        component = _component(base, {k: v for k, v in part.items() if k not in {"count", "step"}})
        obj = component.pop("objects")[0]
        dx, dy, dz = step
        component["arrays"] = [
            {
                **obj,
                "count": part["count"],
                "step": (plane.axes @ np.array([dx, -dy, -dz]) * pitch).round(6).tolist(),
            }
        ]
        return component
    if part.get("kind") == "vessel":
        return vessel_component(part, plane.world(convert(part["at"])), pitch)
    if part.get("kind") == "rail":
        from toolkits.studio_chat.craft_rail import loft_rail

        try:
            part = loft_rail(part)
        except ValueError as error:
            if "左右边界翻转" not in str(error):
                raise
            part = align_rail(part)
    if part.get("kind") == "patch":
        if set(part) - {"id", "kind", "material", "grid", "steps", "thickness", "rotation"}:
            raise ValueError("曲面只接受grid、steps、thickness及局部rotation")
        grid = part["grid"]
        if (
            not isinstance(grid, list)
            or not 2 <= len(grid) <= 4
            or not all(isinstance(line, list) and 2 <= len(line) <= 4 for line in grid)
            or any(len(line) != len(grid[0]) for line in grid)
        ):
            raise ValueError("曲面控制网需要2至4行、等长的2至4列")
        for row in grid:
            for point in row:
                if (
                    not isinstance(point, list)
                    or len(point) != 3
                    or any(type(v) not in (int, float) or not abs(v) <= 10000 for v in point)
                ):
                    raise ValueError("曲面坐标应为有限三元组")
        thickness = part.get("thickness", 0)
        if type(thickness) not in (int, float) or not 0 <= thickness <= 1000:
            raise ValueError("薄壳厚度必须在0至1000像素内")
        origin = plane.world(convert(grid[0][0]))
        # 旋转绕未变形控制网的均值进行，再应用外层阵列的公转，避免首角点被误作轴心。
        placement: Record = {}
        if "rotation" in part:
            angles = part["rotation"]
            if (
                not isinstance(angles, list)
                or len(angles) != 3
                or not all(type(a) in (int, float) and abs(a) <= 3600 for a in angles)
            ):
                raise ValueError("局部 rotation 需要三个有界角度")
            origin = np.mean(
                [plane.world(convert(p)) for row in grid for p in row], axis=0
            ).tolist()
            placement["rotation"] = angles
        local = [
            [(np.subtract(plane.world(convert(p)), origin)).round(6).tolist() for p in row]
            for row in grid
        ]
        # 一阶贝塞尔沿世界空间做精确升阶，增加中点但不改变曲面或采样预算。
        if min(len(local), len(local[0])) == 2:
            net = np.asarray(local, float)
            for dim in (0, 1):
                if net.shape[dim] == 2:
                    net = np.insert(net, 1, net.mean(axis=dim), axis=dim)
            local = net.tolist()
        key = "patch." + str(part["id"])
        # 面板内外偏置超过曲率半径会互穿。只对模型草稿逐级收敛厚度，保持中面与控制点原样。
        steps = part.get("steps", 10)
        if type(steps) is int and 3 <= steps <= 24:
            local = fair_panel(local, steps, pitch * thickness)
        if type(steps) is int and 3 <= steps <= 24 and thickness > 0:
            for _ in range(7):
                try:
                    patch_mesh(local, steps, pitch * thickness)
                    break
                except ValueError as error:
                    if "反折" not in str(error):
                        raise
                    thickness *= 0.5
        return {
            "meshes": [
                {
                    "type": "patch",
                    "id": key,
                    "grid": local,
                    "steps": part.get("steps", 10),
                    "thickness": pitch * thickness,
                }
            ],
            "objects": [
                {
                    "id": part["id"],
                    "mesh": key,
                    "material": part["material"],
                    "position": origin,
                    **placement,
                }
            ],
        }
    rim_origin = part.get("kind") == "basin"
    if rim_origin:
        part = open_basin(part)
    if part.get("kind") == "lathe":
        if set(part) - {"kind", "id", "at", "material", "profile", "segments", "rotation"}:
            raise ValueError("lathe只接受at、profile和segments")
        at = convert(part["at"])
        key = "lathe." + str(part["id"])
        profile = part["profile"]
        if not isinstance(profile, list) or not 2 <= len(profile) <= 48:
            raise ValueError("lathe 需要2至48个截面")
        if not all(
            isinstance(row, list)
            and len(row) == 2
            and all(type(v) in (float, int) and abs(v) <= 10000 for v in row)
            for row in profile
        ):
            raise ValueError("profile 中每项包含有限的半径和高度")
        if profile[0][1] > profile[-1][1]:
            profile = list(reversed(profile))
        midpoint = (max(h for _, h in profile) + min(h for _, h in profile)) * 0.5
        if rim_origin:
            midpoint = 0
        return {
            "objects": [
                {
                    "id": part["id"],
                    "mesh": key,
                    "position": plane.world(at),
                    **({"rotation": part["rotation"]} if "rotation" in part else {}),
                    "material": part["material"],
                }
            ],
            "meshes": [
                {
                    "type": "lathe",
                    "id": key,
                    "segments": part.get("segments", 32),
                    "profile": [[x * pitch, (y - midpoint) * pitch] for x, y in profile],
                }
            ],
        }
    node = deepcopy(part)
    if "step" in node:
        dx, dy, dz = node["step"]
        node["step"] = [dx, dy, -dz * pitch]
    if "at" in node:
        node["at"] = convert(node["at"])
    if "points" in node:
        node["points"] = [convert(p) for p in node["points"]]
    if node.get("kind") == "loft":
        node.setdefault("segments", 20)
    if sheet_axis is not None:
        # 仅可信骨架使用真实板面方向。点列相同也可能面向不同，先隔离再验曲面。
        result = compile_layer({**base, "meshes": []}, {"pieces": [node]})
        key = f"m{len(base['meshes'])}"
        result["meshes"][0].update(id=key, axis=sheet_axis)
        result["objects"][0]["mesh"] = key
    else:
        result = compile_layer(base, {"pieces": [node]})
    if node.get("kind") == "loft":
        for mesh in result["meshes"]:
            fair_shell(mesh)
    return result


def _fair_curve(piece: Record) -> Record:
    """消除轮廓采样锯齿。用归一弧长拟合平滑曲线，保留首尾连接点，短附肢保持原样。"""
    if (
        piece.get("kind") != "loft"
        or not isinstance(piece.get("points"), list)
        or not 9 <= len(piece["points"]) <= 48
    ):
        return piece
    raw = np.asarray(piece["points"], dtype=float)
    if raw.shape != (len(raw), 5) or not np.isfinite(raw).all() or (np.abs(raw) > 10000).any():
        raise ValueError("长截面需为有界五元组")
    s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(raw[:, :3], axis=0), axis=1))]
    if np.any(np.diff(s) < 1e-5) or np.any(raw[1:-1, 3:] <= 0):
        raise ValueError("主轮廓相邻位置不能重合且内部半径必须正数")
    s /= s[-1]
    chord = raw[:1] + (raw[-1:] - raw[:1]) * s[:, None]
    fit = s[:, None] * (1 - s[:, None]) * np.polynomial.chebyshev.chebvander(2 * s - 1, 3)
    smooth = chord + fit @ np.linalg.lstsq(fit, raw - chord, rcond=None)[0]
    # 半径是直接的艺术控制量。局部加权抑制孤立噪声，同时保持收尖、钝端和薄边。
    smooth[:, 3:] = raw[:, 3:]
    smooth[1:-1, 3:] = 0.75 * raw[1:-1, 3:] + 0.125 * (raw[:-2, 3:] + raw[2:, 3:])
    return {**piece, "points": (0.2 * raw + 0.8 * smooth).round(4).tolist()}


def _tessellate(spec: Record) -> None:
    """只调整细分密度，保留控制点和物件数。实例越多，预算扣除越多。"""
    from collections import Counter

    for _ in range(8):
        parsed = Scene.model_validate(spec)
        count = Counter(item.mesh for item in parsed.objects)
        total = 0
        for mesh in parsed.meshes:
            total += len(_build(mesh)[0]) * count[mesh.id]
        if total <= 18500:
            return
        for item in spec["meshes"]:
            if "segments" in item:
                minimum = 6 if item["type"] in {"loft", "tube"} else 8
                item["segments"] = max(minimum, int(0.86 * item["segments"]))
            if "steps" in item:
                item["steps"] = max(3 if item["type"] == "patch" else 1, item["steps"] - 1)
    raise ValueError("主角面数超预算，减少重复物件或细分")


def sculpture(
    lens: Lens,
    data: Record,
    *,
    framed: bool = True,
    measured: Record | None = None,
    solved: bool = False,
) -> Record:
    """编译装配草稿。实测中轴已通过平滑，原位复用时不再二次拟合。"""
    if (
        data.keys() - {"materials", "pieces", "hologram"}
        or not isinstance(data["pieces"], list)
        or not 1 <= len(data["pieces"]) <= 32
    ):
        raise ValueError("只能输出 materials, pieces(1至32件), hologram")
    spec = lens.world()
    # 模型对「无全息材质」会返回空字符串或 null。非空值仍按唯一 ID 列表校验。
    tags = data.get("hologram")
    spec["effects"]["hologram"] = [] if tags is None or tags == "" else tags
    spec.update(materials=data["materials"], meshes=[], objects=[])

    def shape(piece: Record) -> Record:
        if solved or lens.form != "organic":
            return piece
        if measured and piece.get("kind") == "loft" and isinstance(piece.get("points"), list):
            points = piece["points"]
            if all(isinstance(p, list) for p in points) and [p[:3] for p in points] == [
                p[:3] for p in measured["sections"]
            ]:
                return piece
        return _fair_curve(piece)

    for part in data["pieces"]:
        if not isinstance(part, dict):
            raise ValueError("部件必须是对象")
        try:
            root_axis: list[float] = []
            if part.get("kind") == "blade":
                parents = [
                    p
                    for p in data["pieces"]
                    if isinstance(p, dict)
                    and p.get("id") == part.get("parent")
                    and p.get("kind") == "loft"
                ]
                if len(parents) != 1 or {"count", "step", "orbit"} & parents[0].keys():
                    raise ValueError("blade.parent 必须指向唯一独立的 loft 或 trace")
                base = {**spec, "meshes": [], "objects": [], "arrays": []}
                parent = shape(parents[0])
                part = attached_blade(part, base, _component(base, parent), root_axis=root_axis)
            else:
                part = shape(part)
            if solved and part.get("kind") == "loft" and "sheetAxis" in part:
                part = part.copy()
                sheet_axis = part.pop("sheetAxis")
                component = _component(spec, part, sheet_axis=sheet_axis)
            else:
                component = _component(spec, part)
            if root_axis:
                mesh = component["meshes"][0]
                trial = {**mesh, "axis": root_axis}
                fair_shell(trial)
                mesh.update(trial)
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ValueError(f"部件 {part.get('id')} 存在问题 {str(exc)[:270]}") from None
        for key, items in component.items():
            spec.setdefault(key, []).extend(items)
    _tessellate(spec)
    # 细分调整可能改变三角形对角线与相邻环带夹角，必须按实际交付密度再验一次。
    for mesh in spec["meshes"]:
        if mesh["type"] == "loft":
            fair_shell(mesh)
    stitch_spines(spec)
    spec = assemble(spec, {})
    if len(prepare(spec)[1].triangles) > 18500:
        raise ValueError("主角面数超预算，减少重复物件或细分")
    return frame_subject(spec, lens.subject()) if framed else spec


def _measured_frame(task: CreativeSession, lens: Lens, data: Record, track: Record) -> Record:
    """量测主轴已经带有绝对构图，不能因单个长附件把整组强行缩进粗框。"""
    from toolkits.studio_chat.craft_reference import contour_window
    from toolkits.studio_chat.craft_silhouette import silhouette
    from toolkits.studio_chat.scene_raster import project

    raw = sculpture(lens, data, framed=False)
    placed = frame_subject(raw, lens.subject())
    if not task.reference or not track:
        return placed
    window = contour_window(task.reference, lens.rect)
    original = silhouette(task.reference, window, raw)
    framed = silhouette(task.reference, window, placed)
    try:
        measured = sculpture(lens, data, framed=False, measured=track)
        score = silhouette(task.reference, window, measured)
    except ValueError:
        score = {}
    if score and original and score["error"] < original["error"] - 0.003:
        raw, original = measured, score
    if not original or not framed or original["error"] >= framed["error"] - 0.003:
        return placed
    # 不接受被画框截断的候选。补单位缩放，保持后续局部手术的变换契约。
    view = project(*prepare({**raw, "width": 240, "height": 140, "samples": 1}))
    hits = view.face.reshape(140, 240) >= 0
    if hits[[0, -1], :].any() or hits[:, [0, -1]].any():
        return placed
    for obj in [*raw["objects"], *raw.get("arrays", [])]:
        obj.setdefault("scale", [1.0, 1.0, 1.0])
    task.save("measured-frame", {"before": framed["error"], "after": original["error"]})
    return raw


def check_fork_meshes(spec: Record, targets: Structure) -> None:
    """共根融合要求独立带端环的放样，先看编译后的网格类型，接点和半径交给装配器复验。"""
    fused = {k for branch in targets.branches if branch.fused for k in (branch.root, *branch.arms)}
    if not fused:
        return
    lofts = {m["id"] for m in spec["meshes"] if m["type"] == "loft"}
    missing = fused - {o["id"] for o in spec["objects"] if o["mesh"] in lofts}
    if missing:
        raise ValueError(
            f"共根融合的 {sorted(missing)} 缺少同名实心放样，须改成 kind=loft，汇合端两半径均为正，不能用 lathe、tube 或球代替。"
        )


def sculpt(
    task: CreativeSession,
    lens: Lens,
    plan: Record | None = None,
    *,
    targets: Structure | None = None,
    feedback: Record | None = None,
    previous: tuple[tuple[str, bytes], ...] = (),
    attempts: int = 4,
) -> tuple[Record, Record]:
    """依照装配草图和可用的轮廓量测生成三维主体。"""
    measured = outline(task.reference, lens.rect)
    task.save("outline", {"rect": lens.rect, "measurements": measured})
    images: tuple[tuple[str, bytes], ...] = ()
    if task.reference:
        with Image.open(BytesIO(task.reference)) as src:
            left, top, right, bottom = lens.rect
            region = src.resize((1200, 700), Image.Resampling.LANCZOS).crop(
                (left, top, right, bottom)
            )
            buf = BytesIO()
            region.save(buf, "PNG")
            images = (("主角局部细节", buf.getvalue()),)

    track = trace(task.reference, lens)
    validated: tuple[Record, Record, Record] | None = None
    protected = {key for c in (plan or {}).get("chains", []) for key in c["parts"]}
    protected.update(m["id"] for m in (plan or {}).get("members", []) if m.get("insertPose"))
    if targets is not None:
        protected.update(key for b in targets.branches if b.fused for key in (b.root, *b.arms))

    def compile_raw(result: Record) -> tuple[Record, Record]:
        raw = compile_trace(result, track)
        if targets is None:
            if any(
                isinstance(row, dict) and row.get("kind") == "vessel"
                for row in raw.get("pieces", [])
            ):
                raise ValueError("vessel 必须先冻结 open 结构目标")
            return raw, {}
        parts = compile_shells(apply_axes(raw, targets), targets)
        raw, record = compile_parameters(parts, targets, lens, plan)
        if protected and not isinstance(raw.get("pieces"), list):
            raise ValueError("需要按冻结的实体 ID 提交 pieces 数组")
        missing = protected - {
            p["id"]
            for p in raw.get("pieces", [])
            if isinstance(p, dict) and isinstance(p.get("id"), str)
        }
        if missing:
            raise ValueError(
                f"找不到冻结的主体 ID {sorted(missing)}。主实体沿用原名，细节另命名，禁止用若干近似名称代替一个接点。"
            )
        return raw, record

    def validate(result: Record) -> None:
        nonlocal validated
        raw, record = compile_raw(result)
        # 模型答复校验与进入装配使用同一份编译产物，避免重复解析、放样与取景。
        ready = sculpture(lens, raw)
        if targets is not None:
            check_fork_meshes(ready, targets)
        validated = (raw, record, ready)

    context: Record = {"构图": lens.model_dump(), "可选轮廓测量": measured}
    extra_rules = ""
    if protected:
        extra_rules += f"\n以下主实体各自必须原样保留一个同名 pieces.id，附件另命名，不可拆掉主体：{sorted(protected)}。"
    if targets is not None:
        context["核心件验收约束"] = targets.model_dump()
        if plan and plan.get("chains"):
            from toolkits.studio_chat.craft_articulation import chain_evidence

            context["近端原点为零的有向链展开，按统一画板比例放置，世界Y向上，画板y向下"] = (
                chain_evidence(plan, targets)["chains"]
            )
        if any(f.cavity == "open" for f in targets.forms):
            extra_rules += SHELL_RULE
            if plan and any(m.get("insertPose") for m in plan.get("members", [])):
                extra_rules += (
                    "\n遵守冻结的 insertPose。depth 是从口沿到插入件最低点的垂直深度/容器总外高，"
                    "底厚与插入深度之和小于总高。offset 是口沿平面切出插入件截面的包围框中心"
                    "相对口心的局部 X、Z 偏移，分别以内口半径为单位，区别于 vessel.offset。"
                    "tilt 是实物长轴与竖直线的无向夹角范围（度）。勿在 pieces 中重写这些约束。"
                )
        if any(b.fused for b in targets.branches):
            extra_rules += (
                "\nfused=true 时 root 和每条 arm 均用单独的正常带盖 loft，使用相同材质。"
                "各件汇合的端截面中心必须重合，两半径均为正，向外分开方向并留出足够直段。"
                "程序会移除交汇处的端盖并补面，禁止另加盖、球或重叠件。"
            )
    if feedback is not None:
        context["上次未通过，按测量重做主体"] = feedback
        images += previous
    if plan:
        context["装配草图"] = plan
        if any(m.get("endFit") for m in plan.get("members", [])):
            context["双端安装"] = (
                "三件均用 kind=param。中央直杆给 at，端件无需 at 或 mount，沿杆局部首尾直接按已定尺寸求中心。seat 用 cylinder 配两件 sphere，face 用直杆配平面接触。"
            )
        if any(m.get("continuous") or m.get("features") for m in plan.get("members", [])):
            context["连续形态约束"] = (
                "features 的 region 用原件的截面与曲率表现，surface 用原件材质和光效表现，两者均不可生成独立零件。continuous 声明的两段均用非重复 loft，在共用端点使用相同中心、半径、截面方向与切线，端部半径大于零，两段共同运动。"
            )
    if track:
        task.save("trace", track)
        context["实测连续中轴"] = track
    if task.reference:
        from toolkits.studio_chat.craft_reference import contour_window, profile

        contour = profile(task.reference, lens.rect)
        if contour:
            context["实测剪影（按axis切片的[位置,起边,止边]，含附件）"] = contour
            task.save(
                "silhouette", {**contour, "window": contour_window(task.reference, lens.rect)}
            )
    try:
        data = task.ask(
            "sculpt",
            _FORM
            + (_ORGANIC if lens.form == "organic" else _RIGID)
            + (TRACE_RULE if track else "")
            + (TURNING + PARAMETRIC if targets is not None else "")
            + extra_rules
            + (
                "这是一次自主重新设计。结合未通过实拍和测量重新计算相关主轴、控制截面、空腔、比例、分叉与接点，优先改变致错几何。保留可用部分。返回完整新造型，不得修改设计目标，不得靠换色、换角度或减少零件通过。"
                if feedback is not None
                else ""
            ),
            context,
            validate,
            images,
            attempts=attempts,
        )
        if validated is None:
            raise ValueError("缺少已经校验的造型")
        data, record, ready = validated
        if record:
            task.save("parameters", record)
        if not track:
            return ready, data
    except InvalidCandidate as error:
        try:
            error.candidate, _ = compile_raw(error.candidate)
        except (ValueError, TypeError, KeyError):
            raise error from None
        if targets is not None and ("左右边界翻转" in str(error) or "与纵向路径平行" in str(error)):
            from toolkits.studio_chat.craft_rail import recover_rails

            try:
                repaired = recover_rails(error.candidate)
                recovered = _measured_frame(task, lens, repaired, track)
            except (TypeError, ValueError, KeyError, IndexError):
                raise error from None
            task.save("rail-recovery", {"result": repaired})
            return recovered, repaired
        if "曲面反折" in str(error) and isinstance(error.candidate.get("pieces"), list):
            for strength in (0.125, 0.25, 0.5, 0.75):
                try:
                    fixed = regularize_panels(error.candidate, strength)
                    candidate = sculpture(lens, fixed)
                except (TypeError, ValueError, KeyError, IndexError):
                    continue
                task.save("surface-recovery", {"strength": strength, "result": fixed})
                return candidate, fixed
        if not isinstance(error.candidate.get("pieces"), list) or not any(
            isinstance(p, dict)
            and p.get("step") in (None, [0, 0, 0])
            and "count" in p
            and "orbit" not in p
            for p in error.candidate["pieces"]
        ):
            raise
        if targets is not None and task.budget - task.calls < 5:
            # 补问排布最多四次，不能占用最后一次三机位验收。
            raise
        try:
            data = recover_pattern(task, error.candidate)
        except (ValueError, TypeError, KeyError, IndexError):
            raise error from None
    try:
        result = _measured_frame(task, lens, data, track)
    except ValueError as failure:
        if targets is None:
            raise
        raise InvalidCandidate("sculpt", str(failure), data, attempts) from failure
    return result, data
