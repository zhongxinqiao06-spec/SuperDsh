"""纯 CPU 三维渲染覆盖真实深度、相机和非法输入。仪器场景可复用作图片和视频的绘制示例。"""

from copy import deepcopy
from io import BytesIO
from math import cos, radians, sin
from typing import cast

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene


def orrery() -> dict[str, object]:
    """多层黄铜天球仪。共用球体和轨道网格，截面车削出底座，三角网格定义指针。"""
    components: list[dict[str, object]] = [
        {
            "id": "stage",
            "mesh": "disc",
            "position": [0, -0.1, 0],
            "scale": [7, 0.2, 7],
            "material": "slate",
        },
        {"id": "base", "mesh": "turned", "position": [0, 0, 0], "material": "night"},
        {
            "id": "edge",
            "mesh": "disc",
            "position": [0, 0.16, 0],
            "scale": [2.14, 0.04, 2.14],
            "material": "gold",
        },
        {
            "id": "rim",
            "mesh": "disc",
            "position": [0, 0.32, 0],
            "scale": [1.6, 0.04, 1.6],
            "material": "gold",
        },
        {
            "id": "axis",
            "mesh": "disc",
            "position": [0, 0.85, 0],
            "scale": [0.08, 0.8, 0.08],
            "material": "gold",
        },
        {
            "id": "finial",
            "mesh": "spire",
            "position": [0, 2.23, 0],
            "scale": [0.12, 0.35, 0.12],
            "material": "gold",
        },
        {"id": "needle", "mesh": "pointer", "position": [0, 0.219, 0.98], "material": "coral"},
        {
            "id": "sun",
            "mesh": "planet",
            "position": [0, 1.62, 0],
            "scale": [0.96, 0.96, 0.96],
            "material": "amber",
        },
    ]
    for i, (tilt, radius, phase, finish) in enumerate(
        [(61, 1.25, 32, "aqua"), (-34, 1.15, 180, "coral"), (9, 1.39, -42, "night")]
    ):
        components.append(
            {
                "id": f"orbit{i}",
                "mesh": "ring",
                "material": "gold",
                "position": [0, 1.62, 0],
                "scale": [radius * 2, 0.49, radius * 2],
                "rotation": [0, 0, tilt],
            }
        )
        a, b = radians(tilt), radians(phase)
        components.append(
            {
                "id": f"satellite{i}",
                "mesh": "planet",
                "material": finish,
                "position": [
                    radius * cos(a) * cos(b),
                    1.62 + radius * sin(a) * cos(b),
                    radius * sin(b),
                ],
                "scale": [0.36, 0.36, 0.36],
            }
        )
    return {
        "width": 240,
        "height": 160,
        "background": "#0b1731",
        "horizon": "#6b99af",
        "camera": {"eye": [2.8, 2.7, 5.5], "target": [0, 1.32, 0], "fov": 36},
        "light": {"direction": [-0.6, 1, 0.55], "intensity": 1.45},
        "materials": [
            {"id": "slate", "color": "#294057", "roughness": 0.9},
            {"id": "night", "color": "#0a4764", "metallic": 0.6, "roughness": 0.29},
            {"id": "gold", "color": "#ffc976", "metallic": 0.83, "roughness": 0.31},
            {"id": "amber", "color": "#ff871c", "roughness": 0.34, "emission": 0.19},
            {"id": "coral", "color": "#fe493c", "roughness": 0.3},
            {"id": "aqua", "color": "#4be4d9", "metallic": 0.4, "roughness": 0.32},
        ],
        "meshes": [
            {"id": "block", "type": "box"},
            {"id": "disc", "type": "cylinder", "segments": 52},
            {
                "id": "turned",
                "type": "lathe",
                "segments": 52,
                "profile": [
                    [0, 0],
                    [1.04, 0],
                    [1.08, 0.05],
                    [1.05, 0.17],
                    [0.8, 0.23],
                    [0.8, 0.3],
                    [0.4, 0.35],
                    [0.21, 0.46],
                    [0, 0.5],
                ],
            },
            {"id": "planet", "type": "sphere", "segments": 40},
            {"id": "ring", "type": "torus", "segments": 48, "tube": 0.05},
            {"id": "spire", "type": "cone"},
            {
                "id": "pointer",
                "type": "mesh",
                "vertices": [[-0.1, 0, 0], [0.1, 0, 0], [0, 0.18, -0.16], [0, 0.03, 0.07]],
                "faces": [[0, 1, 2], [0, 2, 3], [3, 2, 1]],
            },
        ],
        "objects": components,
    }


def _simple() -> dict[str, object]:
    return {
        "width": 128,
        "height": 128,
        "camera": {"eye": [0, 0, 4], "target": [0, 0, 0]},
        "materials": [{"id": "red", "color": "#ff3322"}, {"id": "blue", "color": "#1177ff"}],
        "meshes": [{"id": "shape", "type": "box"}],
        "objects": [
            {"id": "front", "mesh": "shape", "position": [0, 0, 1], "material": "red"},
            {"id": "rear", "mesh": "shape", "position": [0, 0, -1], "material": "blue"},
        ],
    }


def _pixels(spec: dict[str, object]) -> np.ndarray:
    with Image.open(BytesIO(render_scene(spec))) as image:
        assert image.format == "PNG"
        assert image.size == (spec["width"], spec["height"])
        return np.asarray(image)


def _rows(report: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], report["objects"])


def test_orrery_replay() -> None:
    spec = orrery()
    initial = deepcopy(spec)
    clean = validate_scene(spec)
    assert validate_scene(clean) == clean
    assert spec == initial
    assert render_scene(spec) == render_scene(clean)
    report = scene_report(clean)
    assert {"sun", "orbit1", "satellite1", "base", "finial"}.issubset(
        cast(list[str], report["visibleObjects"])
    )
    coverage = sum(float(str(row["coverage"])) for row in _rows(report))
    assert coverage + float(str(report["backgroundFraction"])) == pytest.approx(1)
    assert np.unique(_pixels(clean).reshape(-1, 3), axis=0).shape[0] > 400


def test_camera_reveals_occlusion_without_moving_objects() -> None:
    spec = _simple()
    front = scene_report(spec)
    seen, hidden = _rows(front)
    assert front["visibleObjects"] == ["front"]
    assert seen["worldMin"] == [-0.5, -0.5, 0.5]
    assert seen["worldMax"] == [0.5, 0.5, 1.5]
    assert seen["nearestDepth"] == pytest.approx(2.5)
    assert hidden["worldMax"] == [0.5, 0.5, -0.5]
    assert hidden["visiblePixels"] == 0
    assert hidden["nearestDepth"] is None and hidden["bounds"] is None
    assert _pixels(spec)[64, 64, 0] > _pixels(spec)[64, 64, 2]
    # 换序不应让远处物体覆盖近处物体。
    reverse = dict(spec, objects=list(reversed(cast(list[object], spec["objects"]))))
    assert render_scene(reverse) == render_scene(spec)
    opposite = dict(spec, camera={"eye": [0, 0, -4], "target": [0, 0, 0]})
    rear = scene_report(opposite)
    assert rear["visibleObjects"] == ["rear"]
    assert rear["geometrySha256"] == front["geometrySha256"]
    assert _pixels(opposite)[64, 64, 2] > _pixels(opposite)[64, 64, 0]
    overhead = dict(spec, camera={"eye": [0, 4, 0], "target": [0, 0, 0]})
    assert scene_report(overhead)["visibleObjects"] == ["front", "rear"]


def test_fov_transform_and_near_clipping() -> None:
    spec = _simple()
    wide = dict(spec, camera={"eye": [0, 0, 4], "target": [0, 0, 0], "fov": 85})
    assert cast(float, scene_report(wide)["backgroundFraction"]) > cast(
        float, scene_report(spec)["backgroundFraction"]
    )
    spec["objects"] = [
        {
            "id": "test",
            "mesh": "shape",
            "material": "blue",
            "position": [0, 0, 0],
            "rotation": [0, 0, 90],
            "scale": [1, 2, 3],
        }
    ]
    assert _rows(scene_report(spec))[0]["worldMax"] == [1, 0.5, 1.5]
    inside = dict(spec, camera={"eye": [0, 0, 0], "target": [1, 1, 0]})
    report = scene_report(inside)
    assert _rows(report)[0]["touchesFrame"]
    assert report["backgroundFraction"] == 0
    assert np.any(_pixels(inside))
    behind = dict(spec, camera={"eye": [0, 0, 4], "target": [0, 0, 5]})
    assert scene_report(behind)["visibleObjects"] == []
    assert _pixels(behind)[0, 0].tolist() == [17, 30, 51]


def test_antialiasing_and_light_response() -> None:
    spec = _simple()
    spec.update(
        meshes=[{"id": "shape", "type": "sphere", "segments": 24}],
        light={"direction": [0, 1, 1], "intensity": 0},
        materials=[
            {"id": "red", "color": "#ff0000", "emission": 1},
            {"id": "blue", "color": "#00ffff"},
        ],
        ambient=0,
        background="#000000",
        horizon="#000000",
    )
    flat = _pixels(spec)
    smooth = _pixels(dict(spec, samples=4))
    assert len(np.unique(flat[:, :, 0])) == 2
    assert len(np.unique(smooth[:, :, 0])) > 2
    spec = orrery()
    lit = _pixels(spec)
    shadowless = _pixels(
        dict(spec, light={"direction": [-0.6, 1, 0.55], "intensity": 1.45, "shadows": False})
    )
    assert np.count_nonzero(lit.astype(int) + 10 < shadowless) > 250
    assert np.all(shadowless >= lit)


@pytest.mark.parametrize(
    "changes",
    [
        {"samples": True},
        {"samples": 3},
        {"width": 63},
        {"height": 1920, "width": 1920},
        {"width": 1920, "height": 1080, "samples": 4},
        {"ambient": float("nan")},
        {"ambient": float("inf")},
        {"ambient": "0.4"},
        {"camera": {"eye": [0, 0, 0], "target": [0, 0, 0]}},
        {"camera": {"eye": [10000, 0, 0], "target": [9999.9999, 0, 0]}},
        {"light": {"direction": [0, 0, 0]}},
        {"background": "transparent"},
        {"sky": "http://example.test"},
        {"meshes": [{"id": "shape", "type": "box", "src": "any.obj"}]},
        {"meshes": [{"id": "shape", "type": "box"}, {"id": "shape", "type": "box"}]},
        {"meshes": [{"id": "shape", "type": "lathe", "profile": [[-1, 2], [0, 0]]}]},
        {"meshes": [{"id": "shape", "type": "lathe", "profile": [[1, 0], [1, 0]]}]},
        {
            "meshes": [
                {
                    "id": "shape",
                    "type": "mesh",
                    "vertices": [[0, 0, 0], [0, 1, 0], [0, 1, 1]],
                    "faces": [[0, 1, 3]],
                }
            ]
        },
        {
            "meshes": [
                {
                    "id": "shape",
                    "type": "mesh",
                    "vertices": [[0, 0, 0], [0, 1, 0], [0, 2, 0]],
                    "faces": [[0, 1, 2]],
                }
            ]
        },
        {"objects": [{"id": "1", "mesh": "shape", "material": "missing", "position": [0, 0, 0]}]},
        {"objects": [{"id": "1", "mesh": "shape", "material": "red", "position": [0, 0, 0]}] * 2},
        {
            "objects": [
                {
                    "id": "1",
                    "mesh": "shape",
                    "material": "red",
                    "position": [0, 0, 0],
                    "scale": [1, 0, 1],
                }
            ]
        },
    ],
)
def test_reject_invalid_scene(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_scene({**_simple(), **changes})


def test_reject_scene_complexity() -> None:
    spec = _simple()
    spec["meshes"] = [{"id": "shape", "type": "torus", "segments": 64}]
    spec["objects"] = [
        {"id": str(i), "mesh": "shape", "material": "red", "position": [0, 0, 0]} for i in range(10)
    ]
    with pytest.raises(ValueError, match="实例展开"):
        validate_scene(spec)
    spec.update(
        width=960,
        height=960,
        samples=4,
        meshes=[{"id": "shape", "type": "box"}],
        camera={"eye": [0, 0, 0.6], "target": [0, 0, 0]},
    )
    with pytest.raises(ValueError, match="过度重叠"):
        render_scene(spec)
