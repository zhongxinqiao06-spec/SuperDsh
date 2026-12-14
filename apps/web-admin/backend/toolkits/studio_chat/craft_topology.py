"""区分有体积的构件、同一实体的局部区域及表面表现。特征没有独立装配身份。"""

import re
from typing import Annotated, Literal

from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.creative_session import Record


class Feature(Contract):
    """从属于单个原型的外形或外观。沿该原型约定的正轴描述区域。"""

    kind: Literal["region", "surface"]
    label: str = Field(min_length=1, max_length=100, pattern=r"\S")
    zone: Literal["start", "middle", "end", "whole"] = "whole"


type Features = Annotated[list[Feature], Field(max_length=8)]

# 只阻止明示为纯光学效果、无实体的条目。发光的实物、灯具、透明外罩仍由审核者判断。
_EFFECT = re.compile(
    r"^(?:纯(?:视觉|光学)?(?:特效|光效|粒子效果|贴图|光晕)|(?:无实体|纯表面)(?:效果|特效|装饰)|(?:表面)?(?:贴图|纹理|粒子拖尾|光晕|辉光|反射光|阴影)(?:效果)?(?:[，,、。；：]|$))"
)


_SURFACE_ONLY = re.compile(
    r"^[^，。；]{0,12}(?:表面|体表|表皮|外轮廓)(?:上|附着)?的?[^，。；]{0,18}(?:光晕|辉光|纹理|花纹|色带|光效|光斑|粒子|发光点阵)(?:效果)?[。]?$"
)

# 允许粒子发生器、喷口、灯罩等实体；仅在主语明确是运动留下的光学轨迹时阻止独立装配。
_TRAIL = re.compile(
    r"^(?:[^，,。；;]{1,28}(?:形成|产生|延伸|留下|发出|喷出|投射)的)?"
    r"(?:[\u4e00-\u9fff]{0,6}色)?(?:发光|闪烁|细密|流动)?(?:粒子|光点|光粒|辉光)(?:尾流|拖尾|尾迹|轨迹)(?:效果)?(?:[，,。；;]|$)"
)


def check_features(description: str, features: list[Feature]) -> None:
    """实体和盲推角色共用同一条边界。不能用重复标签或特效充当独立实体。"""
    if _TRAIL.match(description.strip()):
        raise ValueError(
            "光学轨迹应作为所属实体的 surface 特征，不能充当实体或装配接点。保留承载它的真实构件。"
        )
    if (
        features
        and all(f.kind == "surface" for f in features)
        and re.search(
            r"(?:粒子流|粒子尾流|光点流|光点轨迹|发光拖尾)(?:[，,、。；：]|$)",
            description.split("，")[0].strip(),
        )
        and not re.search(
            r"(?:实体|壳体|装置|支架|发生器|发射器|管道|灯具)", description.split("，")[0]
        )
    ):
        raise ValueError(
            "轨迹只有表面效果，不能独立建件。将其并入发光实体的 features，并移除对虚构部件的关系。"
        )
    if _EFFECT.match(description.strip()) or (
        features
        and all(f.kind == "surface" for f in features)
        and _SURFACE_ONLY.fullmatch(description.strip())
    ):
        raise ValueError("纯表面效果必须写入所属实体的 features，不能独立占位或承担连接")
    keys = {(f.label.strip(), f.zone) for f in features}
    if len(keys) != len(features):
        raise ValueError("同一部位的特征不可重复声明")


def check_continuity(members: list[Record]) -> None:
    """共环仅能连接两段同属一个实体的可测核心件，不支持多对多合并。"""
    parts = {m["id"]: m for m in members}
    degree: dict[str, int] = {}
    for row in members:
        if not row.get("continuous"):
            continue
        parent = parts.get(row.get("parent", ""))
        if (
            not parent
            or row.get("joint") != "touch"
            or any(
                (m.get("count") or 1) != 1
                or m.get("tier") != "core"
                or m.get("profile") in {"ring", "basin", "vessel"}
                for m in (row, parent)
            )
        ):
            raise ValueError(f"{row['id']} 连续接缝只适用于两个单件核心段，须指定直接 touch 父件")
        for key in (row["id"], parent["id"]):
            degree[key] = degree.get(key, 0) + 1
            if degree[key] > 2:
                raise ValueError(f"{key} 连续链上同一段最多两端，不得用接缝代替分叉")


def topology_issues(plan: Record, structure: Record) -> list[Record]:
    """一个接点不能既为无断面的连续延伸，又为独立受力面或共根分叉。"""
    members = {m["id"]: m for m in plan["members"]}
    pairs = {frozenset((k, m["parent"])): k for k, m in members.items() if m.get("continuous")}
    issues = []

    def issue(key: str, reason: str) -> None:
        issues.append(dict(code="continuity", id=key, reason=reason))

    for k, group in (("branches", ("root", "arms")), ("supports", ("load", "bases"))):
        for row in structure[k]:
            for item in row[group[1]]:
                key = pairs.get(frozenset((item, row[group[0]])))
                if key:
                    issue(key, "同一接点的连续链与分叉或独立承托冲突，保留真实拓扑关系")
    for f in structure["forms"]:
        if f["cavity"] != "none" and any(f["id"] in pair for pair in pairs):
            issue(f["id"], "空腔边界不能按实心接缝融合")
    return issues


def topology_map(plan: Record, structure: Record) -> Record:
    """在预审前列出实体数、连续段、分叉及依附特征。区域和外观不参与计数。"""
    members = plan["members"]
    links = [[m["parent"], m["id"]] for m in members if m.get("continuous")]
    features = [dict(owner=m["id"], **f) for m in members for f in m.get("features", [])]
    return {
        "instances": sum(m.get("count") or 1 for m in members),
        "bodies": sum(m.get("count") or 1 for m in members) - len(links),
        "continuous": links,
        "features": features,
        "branches": structure["branches"],
        "supports": structure["supports"],
    }


FEATURE_GUIDE = """
同一实物上的局部隆起、轮廓转折、收尖、花纹、发光或粒子表现统一写到所属条目内部可选 features:[{kind:"region"或"surface",label:"局部特征",zone:"start"或"middle"或"end"或"whole"}]。region 是同一连续实体的局部，surface 是表面效果。两者均无独立ID，不算零件，不连接或承重。一个主轴能表达的平滑过渡尽量用一件、多个截面。若末端真的分成多条独立伸展的枝、叶、瓣，必须列出根及每条枝或重复原型的真实数量，不能写成局部区域、贴图或单片。成对但在不同挂点生长的附件按普通接触处理。"""
