"""从三角面和多视图证据定位缺件或比例误差，用有界补丁重新求解一份候选。"""

from pydantic import Field

from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.world_asset import ASSET_GUIDE
from toolkits.studio_chat.world_builder import Reconstruction, build_checked
from toolkits.studio_chat.world_constraints import CONSTRAINT_GUIDE
from toolkits.studio_chat.world_direction import Stage
from toolkits.studio_chat.world_observe import Intent, Plate
from toolkits.studio_chat.world_plan import Contract


class Edit(Contract):
    """只接纳有限的局部构件、材质和连接变化，禁止对整个世界做任意补丁。"""

    reason: str = Field(min_length=1, max_length=550)
    remove: list[str] = Field(default_factory=list, max_length=16)
    parts: list[Record] = Field(default_factory=list, max_length=20)
    materials: list[Record] = Field(default_factory=list, max_length=16)
    links: list[Record] = Field(default_factory=list, max_length=24)

    def merge(self, source: Reconstruction) -> Record:
        """部件和材质按 id 整项替换，连接按从件更新，父件被删除时必须重新说明关系。"""
        removed = set(self.remove)
        if len(removed) != len(self.remove) or not removed <= {
            p["id"] for p in source.solved["parts"]
        }:
            raise ValueError("不能重复删除或删除不存在的构件")
        result = {}
        original = {**source.solved, "links": source.proof["links"]}
        for kind, key in (("parts", "id"), ("materials", "id"), ("links", "child")):
            patch = getattr(self, kind)
            keyed = {x[key]: x for x in patch}
            if len(keyed) != len(patch):
                raise ValueError(f"{kind}不可重复提交同一身份")
            if kind != "materials" and removed & keyed.keys():
                raise ValueError(
                    f"已经删除的构件不能同时编辑。请从 remove 移除这些被替换的 id {sorted(removed & keyed.keys())}，只保留确实消失的 id"
                )
            rows = {
                x[key]: x for x in original[kind] if kind == "materials" or x[key] not in removed
            }
            result[kind] = list({**rows, **keyed}.values())
        return result


_EDIT = """
本次只输出局部改动，不要重复完整方案。独立看题意、参考图和实拍的右上主体特写，再用实测表核查。重点逐一对照必须存在的分支、天然形体与可读性。只有名称没有轮廓贡献的构件可能被埋进了主体。接合通过不代表比例正确。把漏掉的结构补上，让重要分叉真正出现在主视和侧视轮廓，避免重复壳体拼接、极小末梢、漂浮和过长附带光迹。检测受遮挡的颜色和原题要求的条纹，用同一实体的surface材质表达。全息被雾吞没时可用材质gain(线性0.0625~32)提高曝光。需要连为同一曲面的壳体优先用一条连续轴和截面实现，避免简单叠球。只改主体，禁止带入环境。
严格返回 {"reason":"最影响成图的具体问题","parts":[完整替换或新增的部件],"materials":[完整替换或新增的材质],"links":[本次新增或更改的连接]}。只提交有变化的项，保留正确部件，优先处理最关键的1至4个结构。现有id按键直接覆盖，不用先删。优先用一整条放样表达从根部到末梢的变化。新增件要明确连接。只有确实需要让某个构件彻底消失时才可另加 remove 字段，其值是已有id数组，不得出现在其他字段内，不能用实例名或虚构id。若无可证实的提升只写reason。"""


def improve(
    task: CreativeSession,
    scene: Stage,
    model: Reconstruction,
    plate: Plate,
    intent: Intent,
    measure: Record,
    *,
    attempts: int,
    label: str = "precision",
) -> Reconstruction | None:
    """复查验收清单中未体现的部件，校验失败时保留先前可用的版本。"""
    candidates = []

    def check(raw: Record) -> None:
        edit = Edit.model_validate(raw)
        if edit.remove or edit.parts or edit.materials or edit.links:
            candidates.append(build_checked(scene, edit.merge(model)))

    task.ask(
        label + "-surgery",
        ASSET_GUIDE + CONSTRAINT_GUIDE + _EDIT,
        {
            "必须核验": intent.criteria,
            "目标外观": intent.appearance,
            "主体全长": scene.plan.slots[0].size,
            "局部实测": measure["summary"],
            "已有设计": model.solved,
            "已有连接": model.proof["links"],
        },
        check,
        (("解算后的三维实拍", plate.board),),
        attempts=attempts,
    )
    if not candidates:
        return None
    candidate = candidates[0]
    task.save(
        label + "-surgery-proof", {"design": candidate.solved, "constraints": candidate.proof}
    )
    return candidate
