"""两次造型评审未通过时，在剩余预算内生成独立备选，保留原有的有效几何。"""

from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_inspection import (
    brief_evidence,
    coincident_pairs,
    guard_form,
    inspect_form,
)
from toolkits.studio_chat.craft_inspection import (
    side_view as _side,
)
from toolkits.studio_chat.craft_sculpt import _FORM, _ORGANIC, _RIGID, sculpture
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest

_RECOVER = """
上一次主体的正面与侧面在局部修订后仍有结构问题。以全新结构独立重建，不能照抄失败造型。本阶段只验主角，不要把背景建进主体。按参考和题意还原鲜明的主轮廓、比例和识别性细节。应充分利用整个rect范围，主体两端有完整延伸，不能把附属件都挤进主形。
用尽可能少的高质量曲面，选取12~22个关键部件。不使用相互重叠的假内芯或额外壳体来分色，发光表皮用gradient沿纵向分色，保持清晰边光和色相；只有设计要求多层玻璃的真实结构才用独立多层。薄长的结构、末梢和软组织优先loft，形成有厚度且从多个角度连贯的形状。loft从连接处向外，靠近视点的附属件z应大于接壤处主体的厚度半径。大曲面变化平缓、末端细节清晰而不畸变。实景中需要透过外罩看见的内件要有足够大尺寸与局部亮度。避免用等比例球体表示扁长或细长实物。
直线重复必须使用非零step，不写count则不写step。圆周重复请仅对基础件或tube声明orbit:{axis:'x'或'y'或'z',center:[x,y,z],count:2~16,sweep:360}，不再写count和step。所有配件须扣紧。torus默认正立，横放时绕X旋转90度。hologram无值时写[]。
"""


def reconsider(
    task: CreativeSession,
    lens: Lens,
    hero: Record,
    reviews: list[Record],
    plan: Record | None = None,
) -> Record:
    """只在已有两个结果都未通过时触发。模型调用失败、超预算与不合格候选分别处理。"""
    if any(v.get("passed") for v in reviews) or task.budget - task.calls < 15:
        return hero
    initial = inspect_form(hero, plan or {}, task.reference, lens.rect)
    front = render_scene(hero)
    side = render_scene(_side(hero))

    def validate(data: Record) -> None:
        candidate = sculpture(lens, data)
        overlaps = coincident_pairs(*prepare_rest(candidate))
        if len(overlaps) > len(initial["coincident"]):
            raise ValueError(
                f"这些实体占用了完全相同的位置 {overlaps[:6]}。"
                "圆周阵列含起始件。相同实体只声明一个起始件，统一用一个完整阵列，核对朝向和分布中心。"
            )

    try:
        design = task.ask(
            "resculpt",
            _FORM + (_ORGANIC if lens.form == "organic" else _RIGID) + _RECOVER,
            {
                "分镜": lens.model_dump(),
                "装配图，复用设计 ID 并保留约定数量、曲面与接点": plan or {},
                "当前几何问题与参考截面": brief_evidence(initial),
                "两次未通过的意见": [v.get("remaining", []) for v in reviews],
            },
            validate,
            (("待改正面", front), ("待改侧面", side)),
        )
        alt = sculpture(lens, design)
        image = save_version(task, "resculpted", alt)
        oblique = render_scene(_side(alt))
        task.journal("resculpted-side.png", oblique)

        def measure(s: Record, pic: bytes) -> Record:
            return metrics(s, pic, {o.id for o in prepare_rest(s)[0].objects}, task.reference)

        observed = inspect_form(alt, plan or {}, task.reference, lens.rect)
        task.save("resculpt-measured", observed)
        stats: Record = {
            "geometryBlockers": guard_form(initial, observed),
            "before": measure(hero, front),
            "after": measure(alt, image),
            "oblique": {
                "before": measure(_side(hero), side),
                "after": measure(_side(alt), oblique),
            },
        }
        use, vote = compare(
            task,
            "resculpt-review",
            front,
            image,
            stats,
            "主体本身的结构和材质，忽略纯色背景。参考物的形体比例、部件连接和多角度连贯性优先",
            (side, oblique),
        )
        reviews.append(vote)
        return alt if use else hero
    except InvalidCandidate:
        vote = {
            "changed": False,
            "passed": False,
            "remaining": ["重构候选未能通过校验，保留上轮有效结构"],
        }
        task.save("resculpt-review-decision", vote)
        reviews.append(vote)
        return hero
