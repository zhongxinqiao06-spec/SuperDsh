"""根据独立的结构要求构造主演。只允许修改局部方案，装配和运动由程序校验。"""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np
from pydantic import Field

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.world_asset import ASSET_GUIDE
from toolkits.studio_chat.world_asset_geometry import _instances, _probe
from toolkits.studio_chat.world_asset_shapes import Asset
from toolkits.studio_chat.world_constraints import CONSTRAINT_GUIDE, solve_asset
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_observe import Intent
from toolkits.studio_chat.world_plan import Contract
from toolkits.studio_chat.world_retake import budget, rebind


class Blueprint(Contract):
    """部件 ID 必须持久可追踪，装配关系独立于几何声明。"""

    parts: list[Record] = Field(min_length=1, max_length=80)
    materials: list[Record] = Field(min_length=1, max_length=20)
    links: list[Record] = Field(max_length=24)


@dataclass(frozen=True)
class Reconstruction:
    """保留求解后的可编辑输入、真实约束残差与装配场景。"""

    scene: Stage
    solved: Record
    proof: Record


def connected_parts(draft: Blueprint) -> None:
    """只有一个运动主体。两个基件可通过桥接共用一条链，内层允许跟随，场景部件不可混入。"""
    keys = {p["id"] for p in draft.parts if isinstance(p.get("id"), str)}
    if len(keys) != len(draft.parts):
        raise ValueError("构件需要唯一的id")
    seen = {draft.parts[0]["id"]}
    for _ in range(len(keys)):
        size = len(seen)
        for link in draft.links:
            edge = {link["parent"], link["child"]}
            if link.get("to") is not None:
                edge.add(link["to"])
            if not edge <= keys:
                raise ValueError("连接引用了不存在的部件")
            if edge & seen:
                seen.update(edge)
        if len(seen) == size:
            break
    if keys - seen:
        raise ValueError(
            "只重建一件运动主体，以下零件与主体无装配关系。将误入的布景、地面、光效、粒子全部移除，勿用虚假连接规避，其余件明确连接 "
            + ",".join(sorted(keys - seen))[:210]
        )


def resolve_axes(parts: list[Record]) -> tuple[list[Record], list[Record]]:
    """只有截面方向退化时才替换。将横截面基向量投到切平面，选投影最稳定的正交方向。"""
    result = deepcopy(parts)
    changes = []
    for part in result:
        axis = part.get("axis")
        if part.get("kind") != "loft" or axis not in ("x", "y", "z"):
            continue
        samples = np.array(part["sections"], dtype=float)
        if samples.ndim != 2 or len(samples) < 2 or samples.shape[1] != 5:
            raise ValueError("放样至少需要两个五元截面")
        tangent = samples[1, :3] - samples[0, :3]
        length = float(np.linalg.norm(tangent))
        if length < 1e-9 or not np.isfinite(length):
            raise ValueError(f"{part['id']} 首段退化")
        alignment = abs(tangent / length)
        if alignment["xyz".index(axis)] >= 0.999:
            index = int(np.argmin(alignment))
            part["axis"] = "xyz"[index]
            changes.append({"id": part["id"], "declared": axis, "resolved": part["axis"]})
    return result, changes


_BUILD = """
最终输出必须是单个 {"materials":[...],"parts":[...],"links":[...]}。从独立设计和用户原始题意重建主演，参考图优先。不要按失败旧稿或特效造型。局部原点为包围盒中心，目标半长为坐标范围，XYZ分别对应宽、高和进深。真实必要分叉与连接必须有足够明显的投影。用有粗细和曲率变化的连续表面。不要把物体画成两端对称尖头。内部层不应穿出主表面。不要建造气氛粒子、附带路径、背景。
几何换算很重要。loft的axis指定第一条截面半径的方向，沿X延伸时可用axis=y、第一半径为半高，第二半径为半深，禁止沿X延伸还设置axis=x。弯曲路径首段尽量顺着主轴，以免截面扭转。lathe实际Y为center[1]+profile中的相对y，首末半径可用很小的正数。旋转体建议center=[0,0,0]用实际局部高度写profile。不得用大块薄片伪装材质图案。stripes为横向条纹，repeat的第二个数字决定纵向重复。颜色对比和图案填充率要足以在远处辨认。材质还可加gain(线性亮度倍率0.0625~32)，全息点阵与透明雾会显著损失亮度，依据题意提高曝光，保证形成可见的主次明暗。
多部件必须明确 links，点明必要的相接与双端连接。所有构件都应可解释。桥接两端的基件不能再反过来依赖连接件。相接端口从接近目标表面处开始，让程序解决细小偏差。细节与色带优先用纹理。不要生成外部资产、代码、文字解释。控制在3500 tokens。
"""


def sketch_bounds(raw: Record, params: Record) -> Record:
    """用低细分网格实测归一化前的全件尺寸，明确给出中心偏移、轮廓极值和比例代价。"""
    try:
        draft = Blueprint.model_validate(raw)
        data = Asset.model_validate({"parts": draft.parts, "materials": draft.materials})
        if sum(x.count * (2 if x.mirror else 1) for x in data.parts) > params["objects"]:
            raise ValueError("实际展开件数超过预算")
        meshes, items, _ = _instances(data.parts, params["prefix"], 0)
        shapes = _probe(meshes, items, [])
        lo = np.stack([x.min(axis=(0, 1)) for x in shapes]).astype(float)
        hi = np.stack([x.max(axis=(0, 1)) for x in shapes]).astype(float)
        span = hi.max(axis=0) - lo.min(axis=0)
        return {
            "粗网格总尺寸": span.round(3).tolist(),
            "自动适配倍率XYZ": (np.array(params["size"]) / np.maximum(span, 1e-6))
            .round(3)
            .tolist(),
            "零件id与实际最小XYZ最大XYZ": [
                [r["id"], a.round(3).tolist(), b.round(3).tolist()]
                for r, a, b in zip(items, lo, hi, strict=True)
            ][:36],
        }
    except ValueError as exc:
        return {"请修正草稿": str(exc)[:240]}


_VERIFY = """
你是独立的三维装配校核员。忽略草案先从目标推导必要部件，然后对照实测边界和原草图逐一核查。只输出校正后的完整 {"materials":[...],"parts":[...],"links":[...]}。保留正确设计，修复结构缺失、错误分支、相接错位、中心加相对坐标造成的重复偏移以及材质遮挡。注意左右朝向和头尾、主体和附属件实际比例，细长连接件须有可辨识的粗细，正确设置连接。必须剔除误塞进主体的布景、气氛、光路和轨迹。如果自动适配倍率差距很大，请按局部半长重做各轴真实尺寸。不要让少量装饰撑大联合包围盒。不要用增加外壳覆盖纹理。全息效果由程序绘制、点阵与雾会损失亮度，可用材质gain(0.0625~32)补足曝光。普通实体的颜色纹理要鲜明。首要任务是部件和朝向正确，形体美观。"""


def build_checked(scene: Stage, raw: Record) -> Reconstruction:
    """完整校验的显式装配。局部修订必须再次走相同的求解和运动检查。"""
    draft = Blueprint.model_validate(raw)
    if len(draft.parts) > 1 and not draft.links:
        raise ValueError("多件设计须提供与真实结构一致的links，独立内层可用follow")
    connected_parts(draft)
    parts, changes = resolve_axes(draft.parts)
    data = {"parts": parts, "materials": draft.materials}
    adjusted, proof = solve_asset(data, budget(scene), draft.links)
    proof["axes"] = changes
    if not proof["passed"]:
        raise ValueError("装配残差超过容差")
    resolved = rebind(scene, adjusted)
    return Reconstruction(resolved, adjusted, proof)


def reconstruct(
    task: CreativeSession,
    scene: Stage,
    intent: Intent,
    *,
    attempts: int,
    label: str = "precision",
    drafts: int = 1,
) -> Reconstruction:
    """先编译实际几何量测，再把未满足的约束回传，不接受缺少装配声明的多件设计。"""
    params = budget(scene)
    candidates = []

    def check(raw: Record) -> None:
        candidates.append(build_checked(scene, raw))

    info = {
        "交付边界": "只做一个单独的运动对象。原题中所有环境、灯光和特效元素已有专门团队制作，严禁在parts内重复。",
        "独立结构要求": intent.model_dump(),
        "预算": params,
        "半长": [v * 0.5 for v in params["size"]],
        "全息": scene.plan.slots[0].hologram,
        "主机位": scene.spec["camera"],
    }
    guide = (
        ASSET_GUIDE
        + CONSTRAINT_GUIDE
        + """
只做主体原型，先用少量长轴和精心设计的截面表达有效体积，主轮廓与分支优先。左右成对且对称的分支用 mirror，单独定义不超过16种骨干部件，严禁用 .map、运算符或省略号，所有坐标均须在输出前算完。批量装饰、飞散物、光迹、粒子与布景绝不能混进主体，即使题意或诊断提到也不允许。
"""
    )
    raw = task.ask(label + "-build", guide + _BUILD, info, lambda data: None, attempts=drafts)
    bounds = sketch_bounds(raw, params)
    task.save(label + "-bounds", bounds)
    task.ask(
        label + "-verify",
        guide + _VERIFY,
        {**info, "待核对的初稿": raw, "程序实测": bounds},
        check,
        attempts=attempts,
    )
    result = candidates[0]
    task.save(label + "-assembly", {"design": result.solved, "constraints": result.proof})
    return result
