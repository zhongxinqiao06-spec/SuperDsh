"""场景结构低于目标时用成组建模替换环境，再做有依据的盲评，保留不同轮次的可复编输入。"""

from toolkits.studio_chat import art_direction as prompts
from toolkits.studio_chat.art_framing import Subject, frame_subject, locked_parts
from toolkits.studio_chat.art_project import assemble
from toolkits.studio_chat.art_projection import compile_layer
from toolkits.studio_chat.art_rows import SetPlan, rows
from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.art_studio import _layout, _preview, _verdict
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.workspace import encode, sha

_DRESS = """
按题意、构图和上版问题独立重做主体之外的全部环境。需要精美、层次丰富、气氛统一的全幅透视布景。用景深阵列覆盖画面边缘和中远景，给主角留出负空间。
只返回 {seed:0~999999整数,materials:新增材质数组,rows:组合数组}。
每组 {kind,start:[起点底边中心横像素,纵像素,正深度],end:[末件底边中心横像素,纵像素,正深度],size:[首件宽像素,首件高像素,首件厚度像素],material:材质id,trim:可选装饰材质id,count:件数1~48,variation:0~0.95高度随机幅度,yaw:绕Y轴度数}。
实体由底边向上生长。画板1200×700左上(0,0)右下(1200,700)，深度为世界单位到镜头的距离，越小越近。相同世界尺寸向深处自然缩小。多件沿两端点连线延伸，一件时end等于start。
kind可选 block带收顶边梁与装饰线的长方体(每件5实例)，slab实体块(1)，rail上沿带饰边的梁(2)，column带柱础柱头的圆柱(3)，arcade柱列间自动架起半圆拱(15)，crag重叠错落岩体(3)。总计不超过400实例。
以至少三层不同距离构建近大远小关系，成排的结构走向画幅深处，不要把几个孤立的盒子放在空背景里。向画面外延伸，注意最外侧近景可以部分切出画面。
有水时已有真正水平水面，禁止再画竖直方块代替水面。无水时要真实地面与基座，横向延伸承托物体，避免底座漂浮。
材质元素{id,color:'#RRGGBB',metallic:0~1,roughness:0~1,emission:0~3,surface:可选}，surface={kind:grid窗格/stripes横带/grain颗粒/label发光字,color:'#RRGGBB',density:0~1,repeat:[横整数1~128,纵整数1~128],fill:0.01~1,emission:0~8,seed:0~999999整数,text:仅label填1~12字符}。
如果有建筑，材质请精心设计细密的发光窗格和变化明暗，底色暗，局部窗格亮，不要大块纯色发光。自然材质用疏密变化的细颗粒。预留高光。尽量用满空间，生成约10至18组。紧凑JSON 3000 tokens以内。
"""


def finish_scene(task: CreativeSession, project: Record) -> Record:
    """从同一导演意图出发重建结构候选。渲染依据、几何和选片均进入回执。"""
    spec = project["spec"]
    source = project["world"]
    previous = render_scene(spec)
    focus = project["focus"]
    subject = Subject.model_validate(focus)
    context = {"上版问题": project["history"][-1]["remaining"], "主体分镜": focus, "环境": source}

    def sculpt(data: Record) -> Record:
        return frame_subject(assemble(source, compile_layer(source, data)), subject)

    def validate(data: Record) -> None:
        sculpt(data)

    design = task.ask(
        "rebuild",
        prompts.SCULPT
        + "结合原来实际成像重建主角，必须纠正剪影、比例和立体细节，整层只包含主角本身。",
        context,
        validate,
        (("上版全景", previous),),
    )
    hero = sculpt(design)
    photo = _preview(task, "rebuild-model", hero)

    def environment(data: Record) -> Record:
        return assemble(hero, rows(hero, SetPlan.model_validate(data)))

    def check(data: Record) -> None:
        environment(data)

    layout = task.ask("set", _DRESS, context, check, (("新主体预览", photo),))
    world = environment(layout)
    plate = _preview(task, "set-preview", world)

    def detail(data: Record) -> None:
        if not isinstance(data.get("pieces"), list) or not 1 <= len(data["pieces"]) <= 128:
            raise ValueError("补充小件需给出 1 至 128 个 pieces")
        if not isinstance(data.get("materials", []), list) or len(data.get("materials", [])) > 64:
            raise ValueError("装饰材质最多64项")
        if data.keys() - {"materials", "pieces"}:
            raise ValueError("补充小件仅使用 materials 和 pieces")

    additions = task.ask(
        "ornament",
        prompts.DETAIL
        + "文字应有深色背板，亮色笔画。尽量有细节尺度对比，已有的结构不要重复。在主角前勿添加大块遮挡物。",
        {
            "主体分镜": focus,
            "现有材质": world["materials"],
            "物件统计": _layout(world),
            "当前镜头": world["camera"],
        },
        detail,
        (("新环境实拍", plate),),
    )

    def coverage(candidate: Record) -> float:
        objects = scene_report({**candidate, "width": 192, "height": 112, "samples": 1})["objects"]
        assert isinstance(objects, list)
        return sum(float(i["visiblePixels"]) for i in objects if i["id"] in primary)

    primary = {o["id"] for o in hero["objects"]}
    limit = coverage(world) * 0.97
    complete = world
    skipped = []
    # 可选细节互相独立。每件单独校验引用与展开预算，不放宽主体、环境和技术审核。
    for index, part in enumerate(additions["pieces"]):
        try:
            if not isinstance(part, dict):
                raise ValueError("零件必须为对象")
            known = {m["id"] for m in complete["materials"]}
            materials = [
                m
                for m in additions.get("materials", [])
                if isinstance(m, dict)
                and m.get("id") == part.get("material")
                and m.get("id") not in known
            ]
            fragment = compile_layer(complete, {"materials": materials, "pieces": [part]})
            proposal = assemble(complete, fragment)
            if coverage(proposal) < limit:
                raise ValueError("细节遮挡主体投影，拒绝加入")
            # 这一层只能加细节，不能再造一个和主体重叠的大轮廓。
            if part.get("at") and part.get("size"):
                x, y, _ = part["at"]
                w, h, _ = part["size"]
                left, top, right, bottom = subject.rect
                if (
                    left < x < right
                    and top < y < bottom
                    and w * h > (right - left) * (bottom - top) * 0.1
                ):
                    raise ValueError("装饰覆盖主体区域过大")
            complete = proposal
        except (ValueError, TypeError) as error:
            skipped.append({"piece": index, "reason": str(error)[:140]})
    task.save("optional-parts", {"skipped": skipped, "requested": len(additions["pieces"])})
    image = _preview(task, "refined", complete)
    old_first = sha(previous) < sha(image)
    first, second = (previous, image) if old_first else (image, previous)
    vote = task.ask("final-vote", prompts.COMPARE, {}, _verdict, (("A", first), ("B", second)))
    changed = (vote["choice"] == "B") == old_first
    if task.reference and not vote["passed"]:
        old = reference_distance(task.reference, previous)
        new = reference_distance(task.reference, image)
        task.save(
            "style-comparison", {"previous": old, "candidate": new, "modelPrefersNew": changed}
        )
        # 两个方案都没有达标时，按图像差异留下一版待审稿；不改写模型给出的原始评价。
        changed = new["total"] < old["total"]
    selected = complete if changed else spec
    result = {
        **project,
        "spec": selected,
        "artApproved": False,
        "locked": locked_parts(hero) if changed else project["locked"],
        "history": [
            *project["history"],
            {
                **vote,
                "changed": changed,
                "selectedImage": sha(image if changed else previous),
                "selectedSpec": sha(encode(selected)),
            },
        ],
        "calls": task.calls,
    }
    task.save("artwork", result)
    return result
