"""双导轨间线束与连接杆。按实测三角面截线采样，导轨本身只读，禁止重复叠加线束。"""

from math import atan2, degrees, hypot
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from toolkits.studio_chat.craft_design import Contract
from toolkits.studio_chat.craft_identity import _families
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import expand_arrays, prepare_rest
from toolkits.studio_chat.scene_occlusion import occlusion_report

type _Array = NDArray[np.float64]


class Bundle(Contract):
    """现有导轨和材料均须明确，spread 指均分截面的世界轴，fan 改为独立沿两轨主方向。"""

    rails: list[str] = Field(min_length=2, max_length=2)
    existing: list[str] = Field(max_length=32)
    material: str
    spread: Literal["x", "y", "z", "fan"]
    count: int = Field(ge=3, le=32)
    style: Literal["wire", "rod"] = "wire"


class _Choice(Contract):
    bundle: Bundle | None


def _cut(faces: _Array, axis: _Array, value: float) -> _Array:
    # 截面内两端点均落在原三角形边上，投影轮廓和轴对齐盒都不能替代表面。
    distance = faces @ axis - value
    a, b = faces, np.roll(faces, -1, axis=1)
    d = np.roll(distance, -1, axis=1)
    mask = (distance < 0) != (d < 0)
    if not mask.any() or mask.sum() > 2048:
        raise ValueError("缺少连续截线或支撑件过密")
    t = distance[mask] / (distance[mask] - d[mask])
    return (a[mask] + t[:, None] * (b[mask] - a[mask])).reshape(-1, 2, 3)


def _nearest(a: _Array, b: _Array) -> tuple[_Array, _Array]:
    pts = a.reshape(-1, 3)
    u = b[:, 1] - b[:, 0]
    if len(pts) * len(u) > 180000:
        raise ValueError("截线候选过多")
    delta = pts[:, None] - b[None, :, 0]
    m = np.sum(delta * u, axis=-1) / np.maximum(1e-15, np.sum(u * u, axis=-1))
    near = b[None, :, 0] + np.clip(m, 0, 1)[:, :, None] * u
    dist = np.linalg.norm(pts[:, None] - near, axis=-1)
    i, j = np.unravel_index(np.argmin(dist), dist.shape)
    return pts[i], near[i, j]


def _paired(a: _Array, b: _Array, pattern: Bundle, margin: float) -> list[tuple[_Array, _Array]]:
    axes: list[_Array] = []
    limits = []
    for faces in (a, b):
        p = faces.reshape(-1, 3)
        if pattern.spread == "fan":
            axis = np.linalg.svd(p - p.mean(axis=0), full_matrices=False)[2][0]
            if axes and axis @ axes[0] < 0:
                axis = -axis
        else:
            axis = np.eye(3)["xyz".index(pattern.spread)]
        axes.append(axis)
        projection = p @ axis
        limits.append((float(projection.min()), float(projection.max())))
    if pattern.spread != "fan":
        lo = max(u for u, v in limits)
        hi = min(v for u, v in limits)
        if lo >= hi:
            raise ValueError("支撑件沿指定方向没有交集")
        limits = [(lo, hi)] * 2
    pairs = []
    for f in np.linspace(margin, 1 - margin, pattern.count):
        left, right = [
            _cut(faces, axis, lo + (hi - lo) * f)
            for faces, axis, (lo, hi) in zip((a, b), axes, limits, strict=True)
        ]
        x, y = _nearest(left, right)
        w, v = _nearest(right, left)
        pairs.append((x, y) if np.linalg.norm(y - x) <= np.linalg.norm(w - v) else (v, w))
    return pairs


def _distance(spec: Record, keys: list[str], rails: list[str]) -> list[list[float]]:
    return [joint_gaps(spec, [(key, r) for key in keys]) for r in rails]


def _seen(spec: Record, keys: list[str]) -> int:
    rows = occlusion_report(spec, set(keys), width=480, height=280)["objects"]
    return sum(r["projected"] >= 3 and r["transmission"] >= 0.2 for r in rows)


def fit_bundle(spec: Record, pattern: Bundle) -> tuple[Record, Record]:
    """先复测已有连接。用共享圆柱和独立姿态补齐，原始 ID 不变，双端重新测量后提交。"""
    if spec.get("motions") or len(set(pattern.rails)) != 2:
        raise ValueError("需要两件独立的静态支撑")
    scene, mesh = prepare_rest(spec)
    ids, families = _families(spec)
    rails = pattern.rails
    if not set(rails) <= ids or pattern.material not in {m.id for m in scene.materials}:
        raise ValueError("支撑或材料不存在")
    existing = [key for group in pattern.existing for key in families.get(group, [group])]
    if (
        len(set(existing)) != len(existing)
        or not set(existing) <= ids - set(rails)
        or len(existing) > pattern.count
    ):
        raise ValueError("存量线束存在冲突，不得覆盖支撑、重复或删件")
    # 只拆开需要改变长度的整组线阵，其余阵列仍由编译器展开，保留其来源和原始步长。
    targets: list[Record] = []
    retained: list[Record] = []
    for array in spec.get("arrays", []):
        root = array["id"]
        keys_in_array = {
            f"{root}.{i}.{j}" for i in range(array.get("rows", 1)) for j in range(array["count"])
        }
        if not keys_in_array.intersection(existing):
            retained.append(array)
        elif keys_in_array.issubset(existing):
            targets.append(array)
        else:
            raise ValueError("不得拆改部分线阵成员")
    objects = expand_arrays({**spec, "arrays": targets})["objects"]
    assert isinstance(objects, list)
    parts = {o["id"]: o for o in objects}
    indices = {o.id: i for i, o in enumerate(scene.objects)}
    supports = [mesh.triangles[mesh.owner == indices[k]].astype(float) for k in rails]

    # 对漏报的已存在细长组保守退出，防止为同一功能重复创建一套几何。
    def slender(key: str) -> bool:
        p = mesh.triangles[mesh.owner == indices[key]].reshape(-1, 3).astype(float)
        s = np.linalg.svd(p - p.mean(axis=0), compute_uv=False)
        return bool(s[0] > 3 * s[1])

    if any(not slender(k) for k in existing):
        raise ValueError("待修订物件并非细长线束")
    if len(existing) < pattern.count:
        omitted = [
            o.id
            for o in scene.objects
            if o.id not in set(existing + rails)
            and o.material == pattern.material
            and slender(o.id)
        ]
        if len(omitted) >= pattern.count - len(existing):
            raise ValueError("同材质细长件未明确对应，禁止重复生成")
    log: Record = {
        "before": _distance(spec, existing, rails),
        "changed": False,
        "existing": existing,
    }
    if len(existing) == pattern.count and np.max(log["before"]) <= 1e-5:
        return spec, log
    keys = existing + [f"lace.{i}" for i in range(len(existing), pattern.count)]
    if set(keys[len(existing) :]) & ids:
        raise ValueError("补件标识冲突")
    mats = spec["meshes"]
    geo = next(
        (m["id"] for m in mats if m["type"] == "cylinder" and m.get("segments", 24) <= 12), None
    )
    if geo is None:
        geo = next(
            f"laceMesh.{i}" for i in range(49) if f"laceMesh.{i}" not in {m["id"] for m in mats}
        )
        mats = [*mats, {"id": geo, "type": "cylinder", "segments": 8}]
    for margin in (0.05, 0.1, 0.16, 0.23):
        pairs = _paired(supports[0], supports[1], pattern, margin)
        lengths = np.array([np.linalg.norm(b - a) for a, b in pairs])
        pitch = float(np.linalg.norm(pairs[-1][0] - pairs[0][0]) / (len(pairs) - 1))
        width = min(
            pitch * (0.13 if pattern.style == "wire" else 0.32),
            float(np.median(lengths)) * (0.016 if pattern.style == "wire" else 0.07),
        )
        if width >= 0.001 and min(lengths) > width * 3 and min(lengths) > 0.07 * max(lengths):
            break
    else:
        raise ValueError("支撑面相交或间距不足")
    for key, (a, b), length in zip(keys, pairs, lengths, strict=True):
        x, y, z = b - a
        angles = [degrees(atan2(z, hypot(x, y))), 0.0, degrees(atan2(-x, y))]
        parts[key] = {
            "id": key,
            "position": ((a + b) / 2).tolist(),
            "rotation": angles,
            "material": pattern.material,
            "mesh": geo,
            "scale": [width, float(length) + width, width],
        }
    revised = {**spec, "arrays": retained, "objects": list(parts.values()), "meshes": mats}
    scene, mesh = prepare_rest(revised)
    if len(mesh.triangles) > 18500 or len(scene.objects) > 160:
        raise ValueError("线束超过运动主体预算")
    after = _distance(revised, keys, rails)
    visible = _seen(revised, keys)
    log.update(keys=keys, after=after, visible=visible, diameter=width, margin=margin)
    if np.max(after) > 1e-5 or visible < max(
        0.6 * pattern.count, _seen(spec, existing) if existing else 0
    ):
        return spec, {**log, "reason": "未通过两端接触或可见性复核"}
    return revised, {**log, "changed": True}


_INTENT = """
只识别有明确数量、跨接于两条不同实物支撑之间的等距直线束或细杆阵列。禁止把单端悬挂、径向件、支撑自身、弯曲装饰、短销或纹理作为线束。证据不足或没有此结构输出 {"bundle":null}。
存在时只返回 {"bundle":{"rails":["支撑1","支撑2"],"existing":["原线束阵列根ID或逐个实例ID"],"count":3至32,"material":"场内材料ID","style":"wire或rod","spread":"x或y或z或fan"}}。从实际物件表选ID，已有线束即使悬空偏短也必须全部写入existing，完全缺失才可空。spread 是从第一根排到最后一根的分布方向而非连线方向，x 左右、y 高低、z 前后。两轨无公共投影间距时选 fan，分别沿两件主方向采样。
"""


def lace(task: CreativeSession, plan: Record, main: Record) -> Record:
    """仅向当前会话请求一次几何意图，非适用场景或未通过约束时保留原件。"""
    if not plan.get("members") or task.budget - task.calls < 11 or main.get("motions"):
        task.save("lacing", {"changed": False, "skipped": "计划不可用或预算不足"})
        return main

    def check(r: Record) -> None:
        _Choice.model_validate(r)

    inventory = [
        [o["id"], o["mesh"], o["material"], o.get("count", 1)]
        for o in main["objects"] + main.get("arrays", [])
    ]
    try:
        answer = task.ask(
            "lacing-plan",
            _INTENT,
            {"装配": plan["members"], "实际物件[ID,网格,材质,数量]": inventory},
            check,
            attempts=1,
        )
    except InvalidCandidate:
        task.save("lacing", {"changed": False, "skipped": "结构判断不合法"})
        return main
    intent = _Choice.model_validate(answer).bundle
    if intent is None:
        task.save("lacing", {"changed": False, "skipped": "未要求跨接线束"})
        return main
    try:
        result, log = fit_bundle(main, intent)
    except ValueError as exc:
        result, log = main, {"changed": False, "reason": str(exc)[:180]}
    task.save("lacing", {**log, "request": intent.model_dump()})
    return result
