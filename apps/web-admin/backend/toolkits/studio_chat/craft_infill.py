"""以参考和完整工程的区域差异触发一次补建。坐标通过当前相机反投影，新增几何供所有机位共享。"""

from copy import deepcopy

import numpy as np
from pydantic import Field, model_validator

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_blocking import exposure, visibility_guard
from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Color, Contract
from toolkits.studio_chat.craft_exposure import _rgb
from toolkits.studio_chat.craft_refine import Cluster, decorations
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_geometry import Camera, prepare_rest


class Placement(Cluster):
    """首个支点采用画板位置，地面物体用实际地面求交，其余物体沿视线定深。"""

    x: float = Field(ge=0, le=1200)
    y: float = Field(ge=0, le=700)
    grounded: bool


class Infill(Contract):
    """只允许补建缺失的环境实体和修订已有介质，锁定主体、相机和运动。"""

    reason: str = Field(min_length=1, max_length=800)
    groups: list[Placement] = Field(min_length=1, max_length=6)
    wave: float | None = Field(default=None, ge=0, le=1)
    reflectivity: float | None = Field(default=None, ge=0, le=1)
    haze: Color | None = None
    density: float | None = Field(default=None, ge=0, le=3)

    @model_validator(mode="before")
    @classmethod
    def medium_groups(cls, source: object) -> object:
        """允许把同一介质的参数写在一组。拒绝歧义、未知字段和修改介质所在平面。"""
        if not isinstance(source, dict):
            return source
        data = dict(source)
        for name, fields in (
            ("water", {"reflectivity": "reflectivity", "wave": "wave"}),
            ("haze", {"color": "haze", "density": "density"}),
        ):
            if not isinstance(data.get(name), dict):
                continue
            group = data.pop(name)
            for key, value in group.items():
                if key not in fields or fields[key] in data:
                    raise ValueError("介质字段重复或越界")
                data[fields[key]] = value
        return data


def _locate(view: Projection, group: Placement, plane: float) -> Cluster:
    ray = np.array(view.world([group.x, group.y, 1])) - view.eye
    depth = group.depth * 20
    if group.grounded:
        if abs(ray[1]) < 1e-5:
            raise ValueError("支点视线平行地面")
        depth = (plane - view.eye[1]) / ray[1]
    if not 2 <= depth <= 300:
        raise ValueError("地面支点没有落在可用景深内，请检查地平线和支点")
    base = view.eye + depth * ray
    unit = 20 / view.focal
    scale = depth / 20
    data = group.model_dump(exclude={"grounded"})
    data.update(x=float(base[0] / unit), y=float(base[1] / unit), depth=float(-base[2] / 20))
    data["step"] = [n * scale for n in group.step]
    if group.grounded:
        # 重复落地件的透视升降由深度产生，每个支点必须仍在同一支撑面。
        data["step"][1] = 0.0
    for item in data["parts"]:
        for key in ("at", "size"):
            item[key] = [n * scale for n in item[key]]
    if group.count > 1 and np.linalg.norm(data["step"]) < 1e-5:
        raise ValueError("重复组间距必须非零")
    return Cluster.model_validate(data)


def fill(spec: Record, patch: Infill) -> Record:
    """拒绝重叠复制和新增不存在的介质。渲染器重新验证面数和实例预算。"""
    updated = deepcopy(spec)
    optical = updated.setdefault("effects", {})
    for kind, key, value in [
        ("water", "wave", patch.wave),
        ("water", "reflectivity", patch.reflectivity),
        ("fog", "density", patch.density),
        ("fog", "color", patch.haze),
    ]:
        if value is not None:
            if not optical.get(kind):
                raise ValueError(f"没有 {kind}，不得添加介质")
            optical[kind][key] = value
    view = Projection(Camera.model_validate(spec["camera"]))
    plane = (optical.get("water") or {}).get("level", 0)
    groups = [_locate(view, g, plane) for g in patch.groups]
    if sum(g.count * len(g.parts) for g in groups) > 512 - len(prepare_rest(spec)[0].objects):
        raise ValueError("补建实体总数超过剩余名额")
    expanded = decorations(updated, groups, prefix="infill.")
    added = expanded["objects"][len(spec["objects"]) :]
    keys = {(o["mesh"], tuple(o["position"]), tuple(o["scale"])) for o in added}
    if len(keys) != len(added):
        raise ValueError("多件新增几何完全重合")
    return expanded


def _residuals(reference: bytes, actual: bytes) -> list[list[int]]:
    """按参考的局部高频和实际亮度排序，返回低细节区域的屏幕中心及亮度差。"""

    def areas(image: bytes) -> np.ndarray:
        gray = _rgb(image) @ np.array([0.2126, 0.7152, 0.0722])
        return gray.reshape(7, 32, 12, 32).transpose(0, 2, 1, 3)

    src, now = areas(reference), areas(actual)
    change = src.mean(axis=(2, 3)) - now.mean(axis=(2, 3))
    detail = src.std(axis=(2, 3)) - now.std(axis=(2, 3))
    rows = sorted(((float(detail[i, j]), i, j) for i, j in np.ndindex(detail.shape)), reverse=True)
    return [
        [100 * j + 50, 100 * i + 50, round(d), round(float(change[i, j]))]
        for d, i, j in rows[:16]
        if d > 4
    ]


_INSTRUCTIONS = """
核对参考图与实拍在空间、结构和环境上的缺漏。忽略界面、文字和所有控件。保持主体不变，只补有参考依据且有助纵深的立体景物，避开主体，检查中远层空洞、物体附着、近处细节与光源。禁止贴片。优先用重复组形成连续细节。
仅输出 JSON {"reason":"图中依据","groups":[{"x":500,"y":580,"depth":1.2,"grounded":true,"count":1,"step":[0,0,0],"parts":[{"type":"box","at":[0,5,0],"size":[15,10,8],"color":"#336699","emission":0}]}]}。自行设计数值。最多6组，每组1~24次，每次1~10件，零件类型box/sphere/cylinder/cone。实际件数为各组count乘parts长度后求和，严格遵守余量。材质按色值和发光强度组合去重，emission取0~3。
画板1200×700原点在左上。x,y是首组底部支点在图中的像素位置。grounded=true自动算地面或水面交点，支点必须低于地平线；悬空或依附其他物体用false，depth给距离相对主体的倍数0.1~15。at是中心相对于支点的位置，size是全宽高厚，step是每次复制的间距，均按首组的投影像素，以右上朝观众为正。Y向上，向远处重复用负Z。可在顶层选择修订现有水面wave、reflectivity(0~1)，或现有雾色haze及浓度density，但不得新增介质。
"""


def infill(task: CreativeSession, spec: Record, ids: set[str], reviews: list[Record]) -> Record:
    """参考实拍有系统性缺口时进行有界补建，技术指标与盲评分别保留。"""
    if not task.reference or task.budget - task.calls < 8:
        return spec
    image = save_version(task, "infill-source", spec)
    old = metrics(spec, image, ids, task.reference)
    regions = _residuals(task.reference, image)
    if len(regions) < 3 or old["instances"] >= 512 or len(spec["materials"]) >= 64:
        return spec
    start = exposure(spec, ids)
    staged: Record = {}

    def check(raw: Record) -> None:
        built = fill(spec, Infill.model_validate(raw))
        if reasons := visibility_guard(start, exposure(built, ids)):
            raise ValueError("、".join(reasons))
        staged.update(built)

    try:
        task.ask(
            "infill",
            _INSTRUCTIONS,
            {
                "实拍细节缺失区域[x,y,对比度缺口,参考亮度减实拍亮度]": regions,
                "审图线索": [v.get("remaining", [])[:2] for v in reviews[-3:]],
                "水面": spec["effects"].get("water"),
                "雾": spec["effects"].get("fog"),
                "剩余实体": 512 - old["instances"],
                "剩余材质": 64 - len(spec["materials"]),
            },
            check,
            (("最新主视实拍", image),),
            attempts=min(2, task.budget - task.calls - 7),
        )
        revised = save_version(task, "infill-proposal", staged)
        new = metrics(staged, revised, ids, task.reference)
        # 光学修订可能抵销补建收益。复用原介质独立重绘同一组实体，仍须通过相同的遮挡、色差与匿名审图。
        if (
            staged.get("effects") != spec.get("effects")
            and new["distance"]["total"] > old["distance"]["total"]
        ):
            locked = {**staged, "effects": deepcopy(spec["effects"])}
            structural = save_version(task, "infill-geometry", locked)
            report = metrics(locked, structural, ids, task.reference)
            use = report["distance"]["total"] < new["distance"]["total"]
            task.save(
                "infill-isolation", {"combined": new, "geometryOnly": report, "keepOptics": use}
            )
            if use:
                staged, revised, new = locked, structural, report
        veto = visibility_guard(start, exposure(staged, ids))
        if new["distance"]["total"] > old["distance"]["total"] + 0.002:
            veto.append("参考色彩与构图偏差上升")
        if new["visible"] <= old["visible"]:
            veto.append("没有增加可见实体")
        accept, vote = compare(
            task,
            "infill-review",
            image,
            revised,
            {"before": old, "after": new, "geometryBlockers": veto},
            "完整三维画面，核查空间纵深、层次和真实细节是否接近参考，若存在漂浮或遮挡要扣分。",
            attempts=1,
        )
    except InvalidCandidate as error:
        task.save("infill-audit", {"changed": False, "reason": str(error)[:240]})
        return spec
    task.save("infill-audit", {"changed": accept, "regions": regions, "blockers": vote["blockers"]})
    reviews.append(vote)
    return staged if accept else spec
