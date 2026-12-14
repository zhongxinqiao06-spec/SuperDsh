"""以真实画面、深度所有权与装配数据发现问题并修订，保留原稿和选片证据。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
from PIL import Image
from pydantic import Field

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.art_studio import _verdict
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_inspection import (
    brief_evidence,
    guard_form,
    inspect_form,
    side_view,
)
from toolkits.studio_chat.craft_sculpt import _FORM, sculpture
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode, sha


def save_version(task: CreativeSession, key: str, spec: Record) -> bytes:
    """每个版本保存原生网格与像素，不接受模型自称已渲染。"""
    png = render_scene(spec)
    task.journal(key + ".png", png)
    task.save(key, {"spec": spec, "imageSHA256": sha(png), "sceneSHA256": sha(encode(spec))})
    return png


def metrics(spec: Record, image: bytes, ids: set[str], reference: bytes | None = None) -> Record:
    """光度、局部对比度与光栅遮挡量独立于投票，参考图仅作统计对照。"""
    with Image.open(BytesIO(image)) as src:
        rgb = np.asarray(src.convert("RGB").resize((384, 224)), float)
    gray = rgb @ np.array([0.2126, 0.7152, 0.0722])
    info = scene_report({**spec, "width": 384, "height": 224, "samples": 1})
    objects = info["objects"]
    assert isinstance(objects, list)
    visible = [o for o in objects if o["id"] in ids]
    stats: Record = {
        "triangles": info["triangles"],
        "instances": len(objects),
        "visible": sum(o["visiblePixels"] > 0 for o in objects),
        "subjectPixels": int(sum(o["visiblePixels"] for o in visible)),
        "subjectEdge": [o["id"] for o in visible if o["touchesFrame"]][:16],
        "invisibleParts": [o["id"] for o in visible if o["visiblePixels"] == 0][:24],
        "luminance": np.percentile(gray, [5, 50, 95]).round(1).tolist(),
        "clipped": round(float((gray > 250).mean()), 5),
        "localContrast": round(float(gray.reshape(7, 32, 12, 32).std(axis=(1, 3)).mean()), 2),
    }
    if reference:
        stats["distance"] = reference_distance(reference, image)
    return stats


class Correction(Contract):
    """替换完整实体或材质，不允许任意 JSON 路径与脚本。"""

    diagnosis: str = Field(min_length=1, max_length=1200)
    materials: list[Record] = Field(default_factory=list, max_length=32)
    pieces: list[Record] = Field(default_factory=list, max_length=32)
    remove: list[str] = Field(default_factory=list, max_length=30)
    hologram: list[str] | None = None


def correct(raw: Record, patch: Correction) -> Record:
    result = deepcopy(raw)
    for name in ("materials", "pieces"):
        items = {o["id"]: o for o in result[name]}
        if name == "pieces":
            for key in patch.remove:
                if key not in items:
                    raise ValueError("删除的零件不存在 " + key)
                del items[key]
        for item in getattr(patch, name):
            items[item["id"]] = deepcopy(item)
        result[name] = list(items.values())
    if patch.hologram is not None:
        result["hologram"] = deepcopy(patch.hologram)
    if result == raw:
        raise ValueError("没有任何实体或材料变化")
    return result


_REPAIR = """
装配测量给出了真实遮挡源和连接间隙。两面均被挡的关键内件优先解决，修正投影层次、开口、薄壁透明度、位置、大小。距离偏大的硬连接应延长杆件或挪动附件；不要把中空件填实。保留已有的辨识细节和连接。核对各轴的方向，必要时纠正旋转。按参考剪影逐段拟合表面，areaRatio>1说明面积偏大，截面半径约为上下边缘差的一半；不要把细小的附属物扩大成新的躯干。悬空装饰应修正或删除。
这次只修订主角，环境与动效稍后加入。检查实拍里主体轮廓、解剖比例、厚度、颜色、装配级别的问题，与参考局部或题意逐项核对。
返回 {diagnosis:问题与要改之处,materials:[完整替换或新增的材质],pieces:[完整替换或新增的零件],remove:[要删除的零件ID],hologram:可选全息材质ID数组}。原ID自动覆盖。只写要改的东西。
重点消除断裂、错误轮廓、浮空、锯齿和两层重合表面。对称曲面多个相同外壳会相互遮挡，用一个实体加上radial材质来画分瓣条纹。lathe截面要从负的底部高度，经中心0到正的顶部，保持上下封口。
如果是点阵或全息造型，点阵会自动生成，无需grid表面叠加。明亮的腹背分色用gradient代替多层重合的外壳，主体暗淡时纠正底色和emission，注意区分上方与下方表面颜色。器官、附肢必须从主体表面伸出，截面变化自然，尖端连接准确。
"""


def compare(
    task: CreativeSession,
    stage: str,
    before: bytes,
    after: bytes,
    diagnostic: Record,
    scope: str,
    side: tuple[bytes, bytes] | None = None,
    *,
    attempts: int = 4,
) -> tuple[bool, Record]:
    old_first = sha(before) < sha(after)
    a, b = (before, after) if old_first else (after, before)
    images: tuple[tuple[str, bytes], ...] = (("A", a), ("B", b))
    if side:
        images = (
            *images,
            ("A斜侧面", side[0 if old_first else 1]),
            ("B斜侧面", side[1 if old_first else 0]),
        )
    vote = task.ask(
        stage,
        "你是严苛的独立美术评委，只审"
        + scope
        + "。选择整体更好的真实图片，按题意构图、造型、连贯性和细节判断。参考图中控件忽略，有缺陷两张都不通过也要选出更好一张。返回 {choice:'A'或'B',reason:明确指出A与B的可见差异,passed:布尔值,remaining:获选图实际遗留问题字符串数组}。",
        {},
        _verdict,
        images,
        attempts=attempts,
    )
    changed = (vote["choice"] == "B") == old_first and (
        before != after or bool(side and side[0] != side[1])
    )
    before_stats, after_stats = diagnostic["before"], diagnostic["after"]
    blocked: list[str] = list(diagnostic.get("geometryBlockers", []))
    if side:
        oblique = diagnostic["oblique"]
        if oblique["after"]["subjectPixels"] < oblique["before"]["subjectPixels"] * 0.7 or (
            oblique["after"]["subjectEdge"] and not oblique["before"]["subjectEdge"]
        ):
            blocked.append("斜侧面丢失或发生新的裁切")
        if (
            "geometryBlockers" not in diagnostic
            and len(after_stats["invisibleParts"]) > len(before_stats["invisibleParts"]) + 1
        ):
            blocked.append("新增多个不可见零件")
    if after_stats["subjectPixels"] < before_stats["subjectPixels"] * 0.6:
        blocked.append("主体可见面积大幅下降")
    if after_stats["clipped"] > max(0.15, before_stats["clipped"] * 2):
        blocked.append("高光大面积截断")
    if after_stats["subjectEdge"] and not before_stats["subjectEdge"]:
        blocked.append("主体新增出框")
    if stage == "reframe-review" and not vote["passed"]:
        blocked.append("复拍未通过视觉复审")
    if task.reference and scope == "完整三维画面":
        if after_stats["distance"]["total"] > before_stats["distance"]["total"] * 1.2:
            blocked.append("与参考图的整体差距增大")
    accepted = changed and not blocked
    decision = {
        **vote,
        "passed": bool(vote["passed"] and not (changed and blocked)),
        "metrics": diagnostic,
        "blockers": blocked,
        "changed": accepted,
        "order": [sha(a), sha(b)],
        "selectedImage": sha(after if accepted else before),
    }
    task.save(stage + "-decision", decision)
    return accepted, decision


def revise_hero(
    task: CreativeSession, lens: Lens, base: Record, raw: Record, plan: Record | None = None
) -> tuple[Record, Record, Record]:
    """两机位和物理测量共同审查装配初稿。"""
    image = save_version(task, "maquette", base)
    stats = metrics(base, image, {o.id for o in prepare_rest(base)[0].objects})
    diagnosis = inspect_form(base, plan or {}, task.reference, lens.rect)
    task.save("assembly-before", diagnosis)
    side = render_scene(side_view(base))
    task.journal("maquette-side.png", side)

    def check(result: Record) -> None:
        sculpture(lens, correct(raw, Correction.model_validate(result)))

    try:
        patch = task.ask(
            "form-repair",
            _FORM[_FORM.index("所有部件") :] + _REPAIR,
            {
                "分镜": lens.model_dump(),
                "原始装配": raw,
                "统计": stats,
                "装配测量": brief_evidence(diagnosis),
            },
            check,
            (("主角实际投影", image), ("斜侧核对", side)),
        )
    except InvalidCandidate:
        decision: Record = {
            "changed": False,
            "passed": False,
            "remaining": ["整体修订不合法，保留有效原件并逐件复核"],
            "selectedImage": sha(image),
        }
        task.save("form-review-decision", decision)
        return base, decision, raw
    revised_raw = correct(raw, Correction.model_validate(patch))
    candidate = sculpture(lens, revised_raw)
    revised = save_version(task, "form-candidate", candidate)
    after = metrics(candidate, revised, {o.id for o in prepare_rest(candidate)[0].objects})
    result = inspect_form(candidate, plan or {}, task.reference, lens.rect)
    task.save("assembly-attempt", result)
    second = render_scene(side_view(candidate))
    task.journal("form-candidate-side.png", second)
    oblique = {
        "before": metrics(side_view(base), side, {o.id for o in prepare_rest(base)[0].objects}),
        "after": metrics(
            side_view(candidate), second, {o.id for o in prepare_rest(candidate)[0].objects}
        ),
    }
    use, decision = compare(
        task,
        "form-review",
        image,
        revised,
        {
            "before": stats,
            "after": after,
            "oblique": oblique,
            "geometryBlockers": guard_form(diagnosis, result),
        },
        "主角造型和材质，忽略背景与动作",
        (side, second),
    )
    return (candidate if use else base), decision, (revised_raw if use else raw)
