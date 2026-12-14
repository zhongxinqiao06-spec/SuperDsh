"""按 Flash 指定的局部装配关系求解。只改源码副本，不写入共享世界或修改预算。"""

from copy import deepcopy
from typing import Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation
from toolkits.studio_chat.world_asset_shapes import Asset, Key, Part
from toolkits.studio_chat.world_constraint_geometry import Snapshot, measure, verify_gap

CONSTRAINT_GUIDE = """
局部装配 links 数组，最多24项。只用本组 parts 的原始 id，不加组前缀或镜像、重复后缀。
每项 {child:待调整部件id,parent:基件id,kind:"touch"或"gap"或"bridge"或"follow"}。
touch 沿最近真实表面平移至接触，已接触不动。gap 另给 gap:正数，表示世界单位的表面净距。
bridge 仅用于 tube/loft，另给 to:另一个基件id，路径第一端连接 parent、最后端连接 to，自动调整两端。先正确设计端点，选最近表面，避免路径穿过基件。两端都要附着的狭长连接件优先用 bridge。
follow 只保持相对平移，适用于已放在实体内的附属层。每个 child 只能出现一次，允许链式依赖，不得形成环；基件为单件或与子件同数成对。不要把自由悬浮物、特效或同心材质层强行吸到外表面。无需约束可用 []。
"""


class _Link(BaseModel):
    """方向为基件到从件，桥接时两个支点都是依赖。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    child: Key
    parent: Key
    kind: Literal["touch", "gap", "bridge", "follow"] = "touch"
    to: Key | None = None
    gap: float = Field(default=0, ge=0, le=10000)

    @model_validator(mode="after")
    def verify(self) -> Self:
        if (self.kind == "gap") != (self.gap > 0):
            raise ValueError("仅 gap 关系需要正的目标净距")
        if (self.kind == "bridge") != (self.to is not None) or self.to == self.parent:
            raise ValueError("仅 bridge 需要两个不同的支点 parent 和 to")
        return self


def _order(parts: dict[str, Part], links: list[Record]) -> list[_Link]:
    if not isinstance(links, list) or len(links) > 24:
        raise ValueError("装配关系最多 24 条")
    pending: dict[str, _Link] = {}
    for row in links:
        link = _Link.model_validate(row)
        if link.child in pending:
            raise ValueError(f"{link.child} 存在冲突，一个子件只能有一条关系")
        if not {link.child, link.parent, link.to or link.parent} <= parts.keys():
            raise ValueError("装配关系必须引用本组 parts 的原始 id")
        if link.to and parts[link.child].kind not in ("tube", "loft"):
            raise ValueError(f"{link.child} 桥接必须使用 tube 或 loft")
        pending[link.child] = link
    # 实体依赖是有向无环图，按层求解；重复声明顺序不能改变最终零件的位置。
    ordered: list[_Link] = []
    while pending:
        ready = sorted(
            k
            for k, relation in pending.items()
            if relation.parent not in pending and relation.to not in pending
        )
        if not ready:
            raise ValueError("循环依赖，必须保留可定位的基件")
        ordered.extend(pending.pop(k) for k in ready)
    return ordered


def solve_asset(data: Record, params: Record, links: list[Record]) -> tuple[Record, Record]:
    """按真实三角面求解装配净距和双端连接；每轮重新编译，检验三轴缩放后的结果。"""
    design = deepcopy(data)
    asset = Asset.model_validate(design)
    parts = {p.id: p for p in asset.parts}
    rows = {p["id"]: p for p in design["parts"]}
    ordered = _order(parts, links)
    before: list[Record] = []
    proportions: Record = {}
    moves: list[Record] = []
    history: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    size = np.asarray(params["size"], float)
    tolerance = max(1e-6, float(size.max()) * 2e-6)
    if any(relation.gap >= np.linalg.norm(size) for relation in ordered):
        raise ValueError("所需净距超出整体包络，不可达")
    if any(0 < relation.gap <= tolerance for relation in ordered):
        raise ValueError("所需净距过小，无法与实际接触可靠区分")
    for iteration in range(13):
        frame = Snapshot(design, params)
        checks = []
        offsets: dict[str, np.ndarray] = {}
        for link in ordered:
            parents = [link.parent] + ([link.to] if link.to else [])
            targets = [offsets.get(k, np.zeros(3)) for k in parents]
            evidence, step = measure(
                frame, link.child, parents, targets, link.kind, link.gap, tolerance
            )
            checks.append(evidence)
            if link.kind == "gap" and not np.any(targets[0]):
                # 间距本身会撑大装配整体，重新归一后间距会缩小。连续同向时用割线外推。
                raw = step
                if link.child in history:
                    previous, applied = history[link.child]
                    diff = previous - raw
                    if raw @ previous > 0 and diff @ diff > 1e-20 and raw @ diff > 0:
                        step = raw * np.clip((applied @ diff) / (diff @ diff), 1.0, 32.0)
                history[link.child] = (raw, step)
            else:
                history.pop(link.child, None)
            if step.ndim == 1:
                offsets[link.child] = step
            else:
                offsets[link.child] = step.mean(axis=0)
            if np.max(np.abs(step)) < 1e-11:
                continue
            p = rows[link.child]
            if step.ndim == 1:
                p["center"] = (np.array(p.get("center", [0.0, 0.0, 0.0])) + step).tolist()
            else:
                name = "path" if p["kind"] == "tube" else "sections"
                # 路径点先旋转、再平移。回写点位时须逆转旋转，子件跟随量仍是装配系位移。
                step = step @ _rotation(parts[link.child].rotation)
                path = np.array(p[name], dtype=float)
                arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(path[:, :3], axis=0), axis=1))]
                if arc[-1] <= 1e-8:
                    raise ValueError("桥接路径不可退化")
                path[:, :3] += step[0] + (arc / arc[-1])[:, None] * (step[1] - step[0])
                p[name] = path.tolist()
            moves.append({"iteration": iteration, "id": link.child, "delta": step.tolist()})
        if not iteration:
            before = checks
            proportions["before"] = frame.report()
        if all(e["passed"] for e in checks):
            for link in ordered:
                if link.kind == "gap":
                    verify_gap(frame, link.child, link.parent, link.gap, tolerance)
            proportions["after"] = frame.report()
            return design, {
                "before": before,
                "after": checks,
                "links": [relation.model_dump(exclude_none=True) for relation in ordered],
                "moves": moves,
                "proportions": proportions,
                "passed": True,
                "tolerance": tolerance,
            }
    failure = next(e for e in checks if not e["passed"])
    raise ValueError(
        f"约束冲突或不可达：{failure['child']} → {failure['parent']}，实测偏差 {failure['error']:.6g}。请检查比例、镜像或支点"
    )
