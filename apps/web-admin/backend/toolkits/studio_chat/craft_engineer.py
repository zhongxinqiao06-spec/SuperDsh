"""在局部正交坐标中设计机械、建筑及多部件主体，按真实透视和可见性复核候选。"""

from typing import Literal

from pydantic import Field

from toolkits.studio_chat.craft_critic import compare, metrics, save_version
from toolkits.studio_chat.craft_design import Contract, Lens
from toolkits.studio_chat.craft_inspection import brief_evidence, inspect_form, side_view
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_cage import open_frame
from toolkits.studio_chat.scene_geometry import prepare_rest


class Assembly(Contract):
    """装配级元数据。每项零件在编译时按自身几何契约校验。"""

    materials: list[Record] = Field(min_length=1, max_length=32)
    pieces: list[Record] = Field(min_length=1, max_length=40)
    yaw: float = Field(default=0, ge=-70, le=70)
    support: Literal["standing", "floating", "free"] = "free"
    frames: list[str] = Field(default_factory=list, max_length=4)
    hologram: list[str] = Field(default_factory=list, max_length=32)


def compile_assembly(lens: Lens, raw: Record) -> Record:
    """先合成几何，后统一放置支承平面。悬空主体不参与接地。"""
    from toolkits.studio_chat.craft_solid import solid_assembly

    assembly = Assembly.model_validate(raw)
    if len(set(assembly.frames)) != len(assembly.frames):
        raise ValueError("框架ID不可重复")
    hero = solid_assembly(lens, assembly.model_dump(exclude={"frames", "support"}))
    for key in assembly.frames:
        hero = open_frame(hero, key)
    if assembly.support != "free":
        geo = prepare_rest(hero)[1]
        bottom = float(geo.triangles[..., 1].min())
        height = float(geo.triangles[..., 1].max()) - bottom
        immersion = (
            height * 0.08 if assembly.support == "floating" and lens.ground == "water" else 0.0
        )
        for obj in hero["objects"] + hero.get("arrays", []):
            obj["position"][1] -= bottom + immersion
        prepare_rest(hero)
    return hero


_DESIGN = """
你负责设计一件可从不同角度检视的精致实体。观察问题实拍后，独立设计最具辨识度的装配体。此次全部改用局部直角坐标：物体中心[0,0,0]，向右+x、向上+y、朝观察者+z，最大边总长约100个单位。不要使用画板坐标！先决定承载面、轴心、各层前后位置，再准确构造连续结构。复用旧ID指代同一功能，不要复制旧的形态缺陷。只建主体。
输出紧凑JSON {support:落地standing或水上floating或空中free,yaw:整体绕y旋转-70~70度,materials:[...],pieces:[...],frames:[应镂空成骨架的实体ID]}。正脸朝+z，适度整体yaw呈现深度。将最高辨识度的轮廓、连接和细节放到可见侧。材料元素{id,color:"#RRGGBB",metallic:0~1,roughness:0~1,emission:0~3,opacity:0.05~1}。为内部展示留出开口，多层玻璃每层opacity 0.12~0.24，内部高亮细部略发光。
每个零件必有 id、material、kind。id仅简短英文数字下划线。只用下列精确形式：
box/sphere/cylinder/cone/torus 用at:[x,y,z]中心、size:[总宽,总高,总深]正数、可选rotation:[x,y,z]度数。圆柱圆锥和圆环轴一律Y，圆环默认平躺在XZ，正对相机竖环用rotation:[90,0,0]。圆环size第二项为管直径，小于宽深各一半。要朝前的圆柱也要绕x旋转90度。
lathe用at、profile:[[半径,y相对高度],...]从下到上，可加rotation，不写size。绝不把半径填成直径。框架需要镂空时将独立的lathe、box或cylinder的id另列于顶层frames，会自动变成有筋条的通透骨架；不能把大块实心板放在内部特征前方。
beam用points:[两个绝对三元端点]及width正数生成方梁。tube用points:[2~20个绝对三元点]及radius正数构造圆杆。loft用points:[[x,y,z,侧向半径,厚度半径],...]和可选axis:[截面第一半径方向]造曲面；两半径必须为正，仅首尾可同时为零。三种均不写at、size或rotation。
任何零件均可加orbit:{axis:"x"/"y"/"z",center:[x,y,z],count:2~24整数,sweep:360}。圆周重复的各个细节只做一个样本，每件用相同orbit同步复制，沿共同轴转动；不要拆成多个不同的旋转轴。不要用step。用18~30个实体，加粗过细的连接杆，尽量用圆周实例使紧凑JSON少于2700 tokens。
"""


def engineer(
    task: CreativeSession, lens: Lens, plan: Record, hero: Record, reviews: list[Record]
) -> Record:
    """文字驱动的复杂装配可交叉验证两种建模方法，留足布景与摄影预算。"""
    if lens.form != "assembly" or task.budget - task.calls < 18:
        return hero
    front = save_version(task, "perspective", hero)
    side = render_scene(side_view(hero))
    issue = inspect_form(hero, plan, task.reference, lens.rect)

    def validate(raw: Record) -> None:
        compile_assembly(lens, raw)

    try:
        try:
            data = task.ask(
                "solid",
                _DESIGN,
                {
                    "目标": lens.silhouette,
                    "装配图，复用设计 ID 并保留约定数量、曲面与接点": plan,
                    "实际缺陷": brief_evidence(issue),
                    "复审遗留": [v.get("remaining", [])[:2] for v in reviews],
                },
                validate,
                (("主角初稿", front), ("侧面", side)),
            )
        except InvalidCandidate as failure:
            # 可选镂空与原件装配分离。撤回不合法的镂空提案后，原装配必须仍能独立编译并接受盲评。
            if (
                not isinstance(failure.candidate.get("frames"), list)
                or not failure.candidate["frames"]
            ):
                raise
            data = {**failure.candidate, "frames": []}
            try:
                validate(data)
            except (ValueError, KeyError, TypeError, IndexError):
                raise failure from None
            task.save(
                "solid-recovery", {"rejectedFrames": failure.candidate["frames"], "result": data}
            )
        new = compile_assembly(lens, data)
        image = save_version(task, "assembly-solid", new)
        alt = render_scene(side_view(new))
        task.journal("assembly-solid-side.png", alt)
        measured = inspect_form(new, plan, task.reference, lens.rect)
        task.save("assembly-solid-measured", measured)

        def stats(s: Record, pic: bytes) -> Record:
            return metrics(s, pic, {o.id for o in prepare_rest(s)[0].objects}, task.reference)

        # 新旧拓扑不同，不以绝对隐藏零件数裁决。比较可见面积、收边和可辨识性。
        blocks = []
        if len(measured["coincident"]) > len(issue["coincident"]):
            blocks.append("新拓扑增加完全重叠的实体")
        if (
            issue["silhouette"]
            and issue["silhouette"]["confidence"] >= 0.6
            and measured["silhouette"]["error"] > issue["silhouette"]["error"] + 0.035
        ):
            blocks.append("新拓扑剪影与参考轮廓差距增大")
        accepted, vote = compare(
            task,
            "solid-review",
            front,
            image,
            {
                "before": stats(hero, front),
                "after": stats(new, image),
                "geometryBlockers": blocks,
                "oblique": {
                    "before": stats(side_view(hero), side),
                    "after": stats(side_view(new), alt),
                },
            },
            "独立造型。按题目逐件核查可辨认程度、结构比例、零件数量、朝向、贴合、玻璃内件。优先看主要特征和完整性，忽略尚未生成的环境。",
            (side, alt),
        )
        reviews.append(vote)
        return new if accepted else hero
    except InvalidCandidate:
        vote = {"changed": False, "passed": False, "remaining": ["正交装配候选不合法，保留透视稿"]}
        task.save("solid-review-decision", vote)
        reviews.append(vote)
        return hero
