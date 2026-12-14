"""Flash 的空间设计合同。位置、材质、姿态均由设计者提供，不读取题材名决定几何。"""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from toolkits.studio_chat.art_direction import BAND
from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import Material

type _Number = Annotated[float, Field(ge=-10000, le=10000)]
type _Triple = Annotated[list[_Number], Field(min_length=3, max_length=3)]
type _Width = Annotated[float, Field(gt=0, le=5000)]
type _Unit = Annotated[float, Field(gt=0, le=1)]


class RigNode(Contract):
    """统一使用设计单位和世界坐标。start、end 是整链外端的硬约束。"""

    material: str
    center: _Triple
    start: _Triple | None = None
    end: _Triple | None = None
    axis: _Triple | None = None
    chord: _Triple | None = None
    normal: _Triple | None = None
    station: float | None = Field(default=None, gt=0, lt=1)
    radial: _Triple | None = None
    extent: Annotated[list[_Width], Field(min_length=3, max_length=3)] | None = None
    contour: list[Annotated[list[_Unit], Field(min_length=2, max_length=2)]] | None = Field(
        default=None, min_length=3, max_length=9
    )
    outline: list[Annotated[list[_Unit], Field(min_length=2, max_length=2)]] | None = Field(
        default=None, min_length=3, max_length=9
    )
    radius: list[_Width] | None = Field(default=None, min_length=2, max_length=2)
    kind: Literal["loft", "sphere", "box", "cylinder", "vessel"] | None = None
    bend: _Triple | None = None
    ends: list[_Unit] | None = Field(default=None, min_length=2, max_length=2)
    wall: float | None = Field(default=None, gt=0, lt=1)
    bottom: float | None = Field(default=None, gt=0, lt=1)
    offset: list[Annotated[float, Field(ge=-1, le=1)]] | None = Field(
        default=None, min_length=2, max_length=2
    )

    @model_validator(mode="after")
    def check(self) -> Self:
        if (self.station is None) != (self.radial is None):
            raise ValueError("station 轴向位置和 radial 径向方向须成对使用")
        if self.kind == "vessel":
            if (
                not self.ends
                or self.wall is None
                or self.bottom is None
                or self.wall >= min(self.ends)
            ):
                raise ValueError("容器须填写 ends、wall、bottom，壁厚小于底、口外径比例")
            if self.radius or self.bend or self.axis or self.start or self.end:
                raise ValueError("容器只按 center、开口参数和原有截面生成")
        elif any(v is not None for v in (self.ends, self.wall, self.bottom, self.offset)):
            raise ValueError("只有 vessel 可指定底和开口")
        if self.bend and self.kind not in (None, "loft"):
            raise ValueError("只有放样可指定中点弯曲")
        if self.axis is not None and sum(x * x for x in self.axis) < 1e-8:
            raise ValueError("有向轴不能为零")
        return self


class RigDraft(Contract):
    """一次空间方案恰好覆盖全部单件，材料与实体保持独立命名空间。"""

    parts: dict[str, RigNode] = Field(min_length=1, max_length=18)
    materials: list[Material] = Field(min_length=1, max_length=24)
    hologram: list[str] = Field(default_factory=list, max_length=24)
    frame: Literal["world", "board"] = "world"

    def continuous_material(self, targets: Structure) -> Self:
        """同一焊接域继承主材质，保留原始意图。任何变更都会触发独立复核。"""
        result = self.model_copy(deep=True)
        ids = {m.id for m in self.materials}
        for b in targets.branches:
            if b.fused and b.root in result.parts:
                for k in b.arms:
                    if k in result.parts and self.parts[k].material in ids:
                        if (
                            self.parts[k].material in self.hologram
                            and self.parts[b.root].material not in result.hologram
                        ):
                            result.hologram.append(self.parts[b.root].material)
                        result.parts[k].material = result.parts[b.root].material
        return result

    def bind(self, plan: Record, targets: Structure) -> None:
        """禁止用聚合角色、同名重复材料或未经批准的半条链替换实体。"""
        ids = {m.id for m in self.materials}
        if len(ids) != len(self.materials) or set(self.hologram) - ids:
            raise ValueError("材质 ID 重复或全息材质未定义")
        forms = {f.id: f for f in targets.forms}
        if set(self.parts) != set(forms):
            raise ValueError(
                f"实体 ID 必须完全一致，缺少 {sorted(forms.keys() - self.parts.keys())}，多出 {sorted(self.parts.keys() - forms.keys())}"
            )
        paths = [c["parts"] for c in plan.get("chains", [])]
        links = {k for p in paths for k in p}
        sheets = sheet_ids(plan, targets)
        swept = links | {k for b in targets.branches if b.fused for k in [b.root, *b.arms]}
        for m in plan["members"]:
            if m.get("continuous"):
                swept.update((m["id"], m["parent"]))
        for k, v in self.parts.items():
            if v.extent and k not in sheets:
                raise ValueError(f"{k} 非独立法向薄片，不允许重设计外包络")
            if v.contour and (
                k not in {b.root for b in targets.branches if b.fused} or forms[k].kind != "long"
            ):
                raise ValueError(f"{k} 只有长轴共根母件可重新设计 contour")
            if v.station is not None:
                from toolkits.studio_chat.craft_sheet_contact import free_sheets

                if not any(row[0] == k for row in free_sheets(plan, targets)):
                    raise ValueError(f"{k} 不是独立贴附薄片，不能重排根部")
            if k in sheets:
                if v.kind not in (None, "loft") or v.radius or k in links:
                    raise ValueError(f"{k} 实心薄片应使用非链放样，截面由法向与包络决定")
            elif v.chord or v.normal or v.outline:
                raise ValueError(f"{k} 不是指定法向的实心薄片，不能使用 chord 或 normal 或 outline")
            if v.material not in ids:
                raise ValueError(f"{k} 的材质未定义")
            if (forms[k].cavity == "open") != (v.kind == "vessel"):
                raise ValueError(f"{k} 的容器类别和开口设计不相符")
            if k in swept and v.kind not in (None, "loft"):
                raise ValueError(f"{k} 需要独立放样，kind 选 loft")
            if k in links and v.bend and any(v.bend):
                raise ValueError(f"{k} 为刚性肢段，改 axis 而非 bend")
            inserted = any(m["id"] == k and m.get("insertPose") for m in plan["members"])
            if k not in links and (v.start or v.end or (v.axis and not inserted)):
                raise ValueError(f"{k} 非关节链段，不重写 axis、start 或 end")
            if (
                v.start
                and any(k in p[1:] for p in paths)
                or v.end
                and any(k in p[:-1] for p in paths)
            ):
                raise ValueError(f"{k} 的内部接点由程序计算，只在首节写 start、末节写 end")
        for b in targets.branches:
            if b.fused and len({self.parts[k].material for k in (b.root, *b.arms)}) > 1:
                raise ValueError(f"{b.root} 的共根融合体需共用材质")

    def anchors(self) -> Record:
        """提取纯几何求解器需要的字段。"""
        values = {
            k: v.model_dump(
                include={"center", "start", "end", "radius", "chord"}, exclude_none=True
            )
            for k, v in self.parts.items()
        }
        # 画板位置和空间向量分属两套约定。只转换绝对位置一次，轴向始终采用世界正方向。
        if self.frame == "board":
            for row in values.values():
                for key in ("center", "start", "end"):
                    if key in row:
                        x, y, z = row[key]
                        row[key] = [x - 600, 350 - y, z]
        return values


def sheet_ids(plan: Record, targets: Structure) -> set[str]:
    """仅接受已声明为薄片、以法向验形的实心实体。"""
    solid = {f.id for f in targets.forms if f.kind == "normal" and f.cavity == "none"}
    return {m["id"] for m in plan["members"] if m.get("profile") == "sheet" and m["id"] in solid}


def enabled(plan: Record, targets: Structure) -> bool:
    """限定为完整单件图。阵列、通孔、未定尺寸的装饰和自由薄壳沿用专用建模协议。"""
    if {m["id"] for m in plan["members"]} != {f.id for f in targets.forms}:
        return False
    if any(
        (m.get("count") or 1) != 1 or m.get("profile") in {"ring", "basin"} for m in plan["members"]
    ):
        return False
    if any(f.cavity not in ("open", "none") for f in targets.forms):
        return False
    return bool(
        plan.get("chains")
        or any(b.fused for b in targets.branches)
        or any(m.get("continuous") or m.get("insertPose") for m in plan["members"])
    )


RULES = (
    BAND
    + """
你决定空间姿态、材料和外形，程序生成顶点、截面环和接缝。只输出一个 JSON
{"materials":[{"id":"材质ID","color":"#RRGGBB","roughness":0.5,"metallic":0}],"parts":{"每个实体ID":{"center":[x,y,z],"material":"材质ID","kind":"loft"}},"hologram":[]}
每个实体恰好一次。绝不增项或更名。位置、长度与 size 同一单位，不缩成小数或换算米；例如竖件高200且从地面升起，则其中心y=100。世界坐标 X 右、Y 上、Z 向观众。以整体底部中心为原点，悬空作品用整体重心。不要使用画板像素的绝对位置。材质可选 opacity (0.05~1)、emission (0~3)。hologram 是全息材质ID数组。
center 为首选实体中心。按真实接触点布局，注意从侧后方观察时仍能辨认。禁止填写 radius、size、segments，半径由程序按冻结的尺寸计算。只有弯曲的非链 loft 可选 bend:[x,y,z] 表示中段的侧向偏移。其他实体可选 sphere、cylinder、box。球形件用 sphere。共根分叉使用同材质 loft 共用真实节点，附属物另设 ID，承重物要在支点上方。程序将承重件底部与枝梢对齐。
仅关节链内可以填写 start/end/axis。非链件只写 center、material、kind，弯曲可加 bend，开口加容器参数。有序链的每节用 loft，不能 bend。首节另写 start:[x,y,z] 固定根锚；各节默认沿原轴，可选 axis:[x,y,z] 重新设计从近端到远端的单位方向，程序将按固定节长和轴重排中心及截面。只有题意要求末端到达特定位置时，在最后一节写 end 作为硬目标。不得给内部节段写 start/end。勿将肢体埋入躯干或折回原点，抬举与垂下等意图需在前、侧、背机位都看得清。
开口容器用 kind=vessel，写 ends:[底部外径比例,口部外径比例]、wall:壁厚/最大外半径、bottom:底厚/总高，可选 offset:[口相对底的X、Z偏移占最大半径的倍数]。考虑内腔净空。插入件须留出外露段，程序按 insertPose 定位插入段，附件随动。不要重写装配表、形状描述、size、角度或节长。
"""
)


def request_fields(plan: Record, targets: Structure) -> Record:
    """提供实体表及有向装配。丢弃旧画板位置等非结构标记，模型仍可核对语义。"""
    forms = {f.id: f for f in targets.forms}
    return {
        "唯一允许填写的实体ID": [f.id for f in targets.forms],
        "坐标单位的参考长度，严禁归一化": max(max(f.size) for f in targets.forms),
        "实体设计": {
            m["id"]: dict(
                shape=m["shape"],
                **({"features": m["features"]} if m.get("features") else {}),
                parent=m.get("parent"),
                joint=m.get("joint"),
                **({"insertPose": m["insertPose"]} if m.get("insertPose") else {}),
                **forms[m["id"]].model_dump(exclude={"id"}),
            )
            for m in plan["members"]
        },
        "关节链": plan.get("chains", []),
        "共根与分叉": [b.model_dump() for b in targets.branches],
        "承托": [s.model_dump() for s in targets.supports],
        "其它接点": plan.get("joints", []),
    }
