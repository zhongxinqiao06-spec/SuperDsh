"""冻结插入意图与制网前的必要条件。外部高度已知，未设计的内径、底厚和插入深度不填默认值。"""

from math import atan2, copysign, cos, degrees, hypot, isclose, radians, sin
from typing import Annotated, Self

from pydantic import Field, ValidationError, model_validator

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


class Insertion(Contract):
    """深度按容器外高归一，入口相对内口半径，倾角是实物长轴相对世界竖直方向的锐角。"""

    depth: list[Annotated[float, Field(gt=0, lt=1)]] = Field(min_length=2, max_length=2)
    offset: list[Annotated[float, Field(gt=-1, lt=1)]] | None = Field(
        default=None, min_length=2, max_length=2, exclude_if=lambda v: v is None
    )
    tilt: list[Annotated[float, Field(ge=0, lt=90)]] | None = Field(
        default=None, min_length=2, max_length=2, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def directed(self) -> Self:
        """允许指定单一深度或角度，拒绝倒序区间和在整个椭圆开口之外的入口。"""
        if self.depth[0] > self.depth[1] or (self.tilt and self.tilt[0] > self.tilt[1]):
            raise ValueError("insertPose 的 depth、tilt 均应按下限、上限顺序填写")
        if self.offset and hypot(*self.offset) >= 1:
            raise ValueError("insertPose.offset 必须落在内口椭圆内，X、Z 偏移平方和须小于1")
        return self


def axis_tilt(axis: list[float]) -> float:
    """无向主轴，正向或反向标注不改变倾角。"""
    x, y, z = axis
    return degrees(atan2(hypot(x, z), abs(y)))


def project_tilts(plan: Record, targets: Structure) -> tuple[Structure, list[Record]]:
    """将长轴投影至设计者指定的倾角区间，保持方位角和上下朝向。缺少方位时不猜。"""
    poses = {
        m["id"]: m["insertPose"]
        for m in plan["members"]
        if m.get("joint") == "insert" and m.get("insertPose")
    }
    locked = {k for c in plan.get("chains", []) for k in c["parts"]}
    if not poses:
        return targets, []
    proposal = targets.model_copy(deep=True)
    changes = []
    for f in proposal.forms:
        interval = poses.get(f.id, {}).get("tilt")
        if not interval or f.id in locked or f.kind != "long" or f.cavity != "none":
            continue
        angle = axis_tilt(f.axis)
        target = min(max(interval[0], angle), interval[1])
        x, y, z = f.axis
        horizontal = hypot(x, z)
        if abs(target - angle) < 1e-8 or horizontal < 1e-10 or abs(y) < 1e-10:
            continue
        a = radians(target)
        after = [x / horizontal * sin(a), copysign(cos(a), y), z / horizontal * sin(a)]
        changes.append(dict(id=f.id, before=f.axis, after=after, degrees=[angle, target]))
        f.axis = after
    return (proposal, changes) if changes else (targets, [])


def insert_evidence(plan: Record, targets: Structure) -> Record:
    """逐件给出设计尺寸下的可验算边界，真正的开口净空、入口截面和部件交叠留待制网复核。"""
    members = {m["id"]: m for m in plan.get("members", [])}
    forms = {f.id: f for f in targets.forms}
    issues: list[Record] = []
    rows: list[Record] = []
    for key, member in members.items():
        raw = member.get("insertPose")
        if member.get("joint") != "insert":
            if raw is not None:
                issues.append(
                    {
                        "code": "insert-joint",
                        "id": key,
                        "reason": "insertPose 仅用于部分插入 insert",
                    }
                )
            continue
        parent = member.get("parent")
        shell = forms.get(parent)
        child = forms.get(key)
        row: Record = {
            "id": key,
            "parent": parent,
            "status": "pending" if raw is None else "constrained",
        }
        rows.append(row)
        if (
            shell is None
            or shell.cavity != "open"
            or members.get(parent, {}).get("profile") != "vessel"
        ):
            row["status"] = "missing"
            issues.append(
                {
                    "code": "insert-parent",
                    "id": key,
                    "reason": f"{parent} 缺少独立的有壁开口容器设计",
                }
            )
            continue
        height = shell.size[1]
        row["outerHeight"] = height
        if child is None:
            if member.get("tier") == "core":
                row["status"] = "missing"
                issues.append(
                    {"code": "insert-size", "id": key, "reason": "插入核心件缺少冻结尺寸"}
                )
                continue
            row["pendingSize"] = True
        else:
            row["insertHeight"] = child.size[1]
            row["depthUpperExclusive"] = min(1.0, child.size[1] / height)
            if child.kind == "long":
                row["axisTilt"] = axis_tilt(child.axis)
        if raw is None:
            row["pending"] = "未指定插入姿态，制网后按真实净空求解"
            continue
        try:
            pose = Insertion.model_validate(raw)
        except ValidationError as exc:
            row["status"] = "invalid"
            issues.append(
                {
                    "code": "insert-pose",
                    "id": key,
                    "reason": f"插入姿态无效，{exc.errors(include_input=False, include_url=False)[0]['msg']}",
                }
            )
            continue
        row["intent"] = pose.model_dump()
        lower, upper = (height * ratio for ratio in pose.depth)
        row["requestedDepth"] = [lower, upper]
        row["bottomFractionUpperExclusive"] = 1 - pose.depth[0]
        # 只有必经的外轮廓是已知的。内口、偏心量、壁厚和插入段各高度的横截面仍未定。
        row["requiredOuterSections"] = [
            [u, width] for u, width in shell.sections if u >= 1 - pose.depth[0]
        ]
        row["pending"] = "内底、口沿、插入段以及附属件须按实际三角面复核"
        start = len(issues)
        if pose.offset and (member.get("count") or 1) > 1:
            issues.append(
                {
                    "code": "insert-offset-group",
                    "id": key,
                    "reason": "入口偏移只对应单件，多个不同入口须分列实例",
                }
            )
        if child is not None:
            row["exposureRange"] = [child.size[1] - upper, child.size[1] - lower]
            if lower >= child.size[1] or isclose(lower, child.size[1], rel_tol=1e-12):
                issues.append(
                    {
                        "code": "insert-depth",
                        "id": key,
                        "reason": f"最浅插入 {pose.depth[0]:.6g} × {height:.6g} = {lower:.6g}，达到或超过单件高度 {child.size[1]:.6g}，口外没有露出段",
                    }
                )
            if pose.tilt and "axisTilt" in row:
                angle = row["axisTilt"]
                if angle < pose.tilt[0] - 1e-8 or angle > pose.tilt[1] + 1e-8:
                    issues.append(
                        {
                            "code": "insert-tilt",
                            "id": key,
                            "reason": f"设计长轴倾角 {angle:.6g}° 超出 insertPose.tilt {pose.tilt}°",
                        }
                    )
        if len(issues) > start:
            row["status"] = "conflict"
    return {"inserts": rows, "issues": issues}
