"""从静止三角网格提取节心、轴线以及两端局部接触，不读取设计节长。"""

from collections import Counter

import numpy as np

from toolkits.studio_chat.craft_identity import _families, identity_report
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_load_probe import _zone
from toolkits.studio_chat.craft_section_probe import _front, _principal
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import _Array, _closest


def chain_instances(spec: Record, plan: Record) -> dict[str, str]:
    """只取身份唯一且未经重复展开的实例。别名使用冻结映射，禁止按当前名字重新猜测。"""
    identity = identity_report(plan, spec)
    _, families = _families(spec)
    result: dict[str, str] = {}
    claimed = Counter(k for r in identity["members"] for k in r["instances"])
    for row in identity["members"]:
        if row["status"] not in {"direct", "alias"} or len(row["instances"]) != 1:
            continue
        key = row["instances"][0]
        if key not in families and claimed[key] == 1:
            result[row["id"]] = key
    return result


def _poles(faces: _Array, direction: _Array) -> _Array:
    # 柔性外壳没有端盖。面积加权二阶矩决定长轴，避免细分密度影响；沿实测轴
    # 向两端投射，取真实三角面的最外命中点。设计轴只决定正负号，不写入测量值。
    weights = np.linalg.norm(np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0]), axis=1)
    if weights.sum() == 0:
        raise ValueError("节段无非退化表面")
    weights /= weights.sum()
    center = weights @ faces.mean(axis=1)
    local = faces - center
    measured = _principal(local, weights, direction, "long", [])["measured"]
    if measured is None:
        raise ValueError("没有唯一可测的节段长轴")
    axis = np.asarray(measured)
    side = np.cross(axis, np.eye(3)[np.argmin(abs(axis))])
    side /= np.linalg.norm(side)
    frame = np.column_stack((axis, side, np.cross(axis, side)))
    coords = local @ frame
    far = _front(coords, 0, 0)
    near = _front(-coords, 0, 0)
    if near is None or far is None or min(near, far) <= 0:
        raise ValueError("节段主轴未命中两个实物端点")
    return np.stack((center - near * axis, center + far * axis))


def endpoints(probe: Probe, key: str, axis: _Array, *, ordered: bool) -> _Array:
    """旋转、缩放均取编译后的几何。无指定端序的对称实物按设计轴确定起止方向。"""
    mesh = probe.meshes[probe.items[key].mesh]
    if mesh["type"] not in {"box", "cylinder", "cone", "loft", "tube"}:
        return _poles(probe.faces[key], axis)
    centers = []
    for side in ("start", "end"):
        faces = probe.shell(key, side).faces
        # 端盖三角扇的中心重复，空间分块也会补齐面片。相同点仅计一次。
        points = np.unique(faces.reshape(-1, 3), axis=0)
        centers.append(points.mean(axis=0))
    ends = np.stack(centers)
    if not ordered and mesh["type"] in {"box", "cylinder"} and (ends[1] - ends[0]) @ axis < 0:
        return ends[::-1]
    return ends


def contacts(probe: Probe, names: list[str], points: _Array) -> list[Record]:
    """两端局部裁切后再量最短表面距离，同时记录轴心偏移，排除侧壁相交。"""
    rows: list[Record] = []
    for i, (a, b) in enumerate(zip(names[:-1], names[1:], strict=True)):
        a0, a1 = points[i]
        b0, b1 = points[i + 1]
        left = _zone(probe.faces[a], a1, a0)
        right = _zone(probe.faces[b], b0, b1)
        gap = float(np.linalg.norm(_closest(left, right, 4096)))
        offset = float(np.linalg.norm(a1 - b0))
        scale = float(min(np.linalg.norm(a1 - a0), np.linalg.norm(b1 - b0)))
        rows.append(
            dict(left=a, right=b, gap=gap, offset=offset, relative=max(gap, offset) / scale)
        )
    return rows
