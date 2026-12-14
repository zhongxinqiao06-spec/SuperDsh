"""在布景前用三台可复算的虚拟摄影机验收同一实体。不修改几何、材质、实例或运动时刻。"""

from math import atan2, cos, hypot, radians, sin, tan

import numpy as np
from numpy.typing import NDArray

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_observed
from toolkits.studio_chat.scene_geometry import Camera, Geometry, Scene, prepare, unit
from toolkits.studio_chat.scene_raster import _NEAR, basis, project
from toolkits.studio_chat.workspace import encode, sha

type _Points = NDArray[np.float64]
_WIDTH, _HEIGHT = 576, 336
_FOV = 32.0
_FILL = 0.86


def _angles(camera: Camera) -> list[tuple[str, _Points]]:
    """主视保留原观察方向。斜侧及后上方机位以世界竖轴为准，俯视输入也能绕开极点。"""
    back = np.subtract(camera.eye, camera.target)
    heading = atan2(back[0], back[2])
    elevation = atan2(back[1], hypot(back[0], back[2]))
    shots: list[tuple[str, _Points]] = []
    for name, yaw, pitch in (
        ("主视", heading, elevation),
        ("斜侧", heading + radians(56), radians(10)),
        ("背侧高位", heading + radians(148), radians(36)),
    ):
        axis = np.array([sin(yaw) * cos(pitch), sin(pitch), cos(yaw) * cos(pitch)])
        shots.append((name, axis))
    return shots


def _frame(points: _Points, center: _Points, axis: _Points) -> tuple[Record, list[float]]:
    """求包含全部真实顶点的最短退距。近端与远端各自按透视深度约束，不用包围球近似。"""
    local = (points - center) @ basis(-axis.astype(np.float32))
    focal = _HEIGHT / (2 * tan(radians(_FOV) / 2))
    limits = np.array([_WIDTH, _HEIGHT]) * (_FILL * 0.5)
    depth = np.max(np.abs(local[:, :2]) * focal / limits, axis=1)
    distance = float(np.max(np.maximum(depth, 2 * _NEAR) - local[:, 2]))
    candidate = Camera.model_validate(
        {"eye": (center + axis * distance).tolist(), "target": center.tolist(), "fov": _FOV}
    )
    # 渲染器使用单精度，极大世界坐标下可能丢失眼点与目标的相对位移，必须按实拍精度复验。
    eye = np.asarray(candidate.eye, np.float32)
    direction = np.asarray(candidate.target, np.float32) - eye
    if np.linalg.norm(direction) < 1e-5:
        raise ValueError("摄影机与主体中心重合")
    view = (points.astype(np.float32) - eye) @ basis(unit(direction))
    if not np.isfinite(view).all() or np.min(view[:, 2]) <= _NEAR:
        raise ValueError("主体穿过近裁切面")
    pixels = view[:, :2] * [focal, -focal] / view[:, 2:] + [_WIDTH / 2, _HEIGHT / 2]
    low, high = pixels.min(axis=0), pixels.max(axis=0)
    if np.any(low < 1) or np.any(high > [_WIDTH - 1, _HEIGHT - 1]):
        raise ValueError("主体未完整入框")
    return candidate.model_dump(), np.concatenate([low, high]).round(3).tolist()


def _check_groups(groups: dict[str, list[str]], ids: set[str]) -> None:
    if not isinstance(groups, dict) or len(groups) > 512:
        raise ValueError("设计组应为有界的名称映射")
    for name, members in groups.items():
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(members, list)
            or len(members) > len(ids)
            or any(not isinstance(k, str) or k not in ids for k in members)
            or len(set(members)) != len(members)
        ):
            raise ValueError("设计组须引用不重复的现有展开实例 ID，缺件用空组")


def _inspection_axes(
    scene: Scene, geometry: Geometry, points: _Points, center: _Points, groups: dict[str, list[str]]
) -> list[tuple[str, _Points]]:
    """有分叉时给背侧机位选择俯仰。只用前表面真实像素，不把穿过透明层的推断算作实拍。"""
    shots = _angles(scene.camera)
    wanted = {k for v in groups.values() for k in v}
    if not scene.forks or not wanted:
        return shots
    owners = [i for i, v in enumerate(scene.objects) if v.id in wanted]
    if not owners:
        return shots

    def coverage(axis: _Points) -> tuple[int, int]:
        camera, _ = _frame(points, center, axis)
        probe = scene.model_copy(
            update=dict(
                width=_WIDTH // 2,
                height=_HEIGHT // 2,
                samples=1,
                effects=None,
                camera=Camera.model_validate(camera),
            )
        )
        frame = project(probe, geometry)
        seen = frame.visible.owner[frame.face[frame.face >= 0]]
        hits = np.bincount(seen, minlength=len(scene.objects))[owners]
        return int(np.count_nonzero(hits >= 3)), int(hits.min())

    _, high = shots[-1]
    before = coverage(high)
    if before[0] < len(owners):
        low = high * [1, -1, 1]
        try:
            if coverage(low) > before:
                shots[-1] = ("背侧低位", low)
        except ValueError:
            pass
    return shots


def turntable(
    spec: Record, groups: dict[str, list[str]]
) -> tuple[list[Record], tuple[tuple[str, bytes], ...]]:
    """验收未布景主体，返回三机位证据和同序原始 PNG。非法机位、缺少有效画面时抛 ValueError。

    groups 为设计名到展开实例 ID 的映射。scores 是组内可辨实例占比，空组为零。
    visible 包含未进组的可辨实例。将每行 overrides 与原 spec 浅合并即可复拍。
    """
    scene, geometry = prepare(spec)
    ids = {o.id for o in scene.objects}
    _check_groups(groups, ids)
    points = geometry.triangles.reshape(-1, 3).astype(float)
    if not np.isfinite(points).all() or np.linalg.norm(np.ptp(points, axis=0)) < 1e-6:
        raise ValueError("主体没有可用的三维范围")
    center = (points.min(axis=0) + points.max(axis=0)) * 0.5
    # 水面会遮掉水下实体。只在验收副本移除环境、后期与粒子，保留材质定义和全息表面。
    studio = {
        "width": _WIDTH,
        "height": _HEIGHT,
        "samples": 1,
        "background": "#404650",
        "horizon": "#404650",
        "ambient": max(scene.ambient, 0.42),
        "effects": {
            "bloom": 0.0,
            "hologram": list(scene.effects.hologram) if scene.effects else [],
        },
    }
    evidence: list[Record] = []
    frames: list[tuple[str, bytes]] = []
    fingerprints: set[str] = set()
    for name, axis in _inspection_axes(scene, geometry, points, center, groups):
        try:
            camera, bounds = _frame(points, center, axis)
            overrides = {**studio, "camera": camera}
            candidate = {**spec, **overrides}
            image, objects = render_observed(candidate, ids)
            # 在原始输出分辨率测量透过外壳的有效采样，防止把投影存在等同于可辨。
            seen = {
                row["id"]
                for row in objects
                if row["transmission"] >= 0.1 and row["projected"] * row["transmission"] >= 3
            }
            if not seen:
                raise ValueError("真实投影中没有可辨实例")
            digest = sha(image)
            if digest in fingerprints:
                raise ValueError("实拍画面与其他机位完全相同")
        except ValueError as error:
            raise ValueError(f"{name}机位无法验收，{str(error)[:160]}") from None
        fingerprints.add(digest)
        frames.append((name, image))
        evidence.append(
            {
                "label": name,
                "camera": camera,
                "bounds": bounds,
                "visible": sorted(seen),
                "scores": {
                    k: round(len(seen.intersection(v)) / max(1, len(v)), 6)
                    for k, v in groups.items()
                },
                "effective": round(
                    sum(row["projected"] * row["transmission"] for row in objects), 3
                ),
                "overrides": overrides,
                "imageSHA256": digest,
                "sceneSHA256": sha(encode(candidate)),
            }
        )
    return evidence, tuple(frames)
