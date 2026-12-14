"""用合成主体检验三机位的相机约束、真实遮挡、可重复渲染和失败语义。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.craft_turntable import turntable
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare
from toolkits.studio_chat.workspace import encode, sha


def _subject() -> Record:
    return {
        "camera": {"eye": [0, 6, 0], "target": [0, 6, -11], "fov": 75},
        "width": 256,
        "height": 128,
        "samples": 4,
        "materials": [
            {"id": "shell", "color": "#3355aa"},
            {"id": "brass", "color": "#ffad26", "metallic": 0.4},
        ],
        "meshes": [{"type": "box", "id": "box"}, {"type": "sphere", "id": "ball", "segments": 12}],
        "objects": [
            {
                "id": "panel",
                "material": "shell",
                "mesh": "box",
                "position": [14, -4, -18.2],
                "scale": [5, 3, 0.3],
            },
            {"id": "hub", "material": "brass", "mesh": "ball", "position": [14, -4, -20.4]},
            {
                "id": "unbound",
                "material": "brass",
                "mesh": "box",
                "position": [17, -5, -19],
                "scale": [0.4, 0.4, 0.5],
            },
        ],
        "arrays": [
            {
                "id": "pin",
                "material": "brass",
                "mesh": "box",
                "position": [10.6, -4, -19],
                "scale": [0.25, 1.4, 0.46],
                "count": 2,
                "step": [6.8, 0, 0],
            },
        ],
        "effects": {
            "water": {"level": 0},
            "fog": {"color": "#778899", "density": 1},
            "particles": [
                {"center": [14, -4, -20], "size": [1, 1, 1], "count": 100, "color": "#ffcc00"}
            ],
        },
    }


def test_views_keep_geometry_center_and_reproduce_pixels_without_water() -> None:
    """原镜头偏离实体，水位在主体上方。验收机位须移除水面并围绕实物中心重新构图。"""
    scene = _subject()
    original = deepcopy(scene)
    groups: dict[str, list[str]] = {
        "pair": ["panel", "hub"],
        "pins": ["pin.0.0", "pin.0.1"],
        "missing": [],
    }
    evidence, photos = turntable(scene, groups)
    assert scene == original
    assert len(evidence) == len(photos) == 3
    assert len({row["imageSHA256"] for row in evidence}) == 3
    assert [name for name, _ in photos] == ["主视", "斜侧", "背侧高位"]
    objects, geometry = prepare(scene)
    points = geometry.triangles.reshape(-1, 3).astype(float)
    center = (points.min(axis=0) + points.max(axis=0)) / 2
    directions = []
    for row, (name, png) in zip(evidence, photos, strict=True):
        assert row["label"] == name
        assert row["camera"]["target"] == pytest.approx(center)
        offset = row["camera"]["eye"] - center
        directions.append(offset / np.linalg.norm(offset))
        x0, y0, x1, y1 = row["bounds"]
        assert 0 < x0 < x1 < 576 and 0 < y0 < y1 < 336
        assert min(x0 / 576, y0 / 336, 1 - x1 / 576, 1 - y1 / 336) == pytest.approx(0.07, abs=1e-4)
        override = row["overrides"]
        assert "water" not in override["effects"] and "fog" not in override["effects"]
        replay = {**scene, **override}
        assert row["sceneSHA256"] == sha(encode(replay))
        assert row["imageSHA256"] == sha(png)
        assert png == render_scene(replay)
        with Image.open(BytesIO(png)) as image:
            assert image.size == (576, 336) and image.format == "PNG"
            assert image.getpixel((0, 0)) == image.getpixel((575, 335))
        current, mesh = prepare(replay)
        assert current.objects == objects.objects
        assert np.array_equal(mesh.owner, geometry.owner)
        assert np.array_equal(mesh.triangles, geometry.triangles)
        assert row["scores"]["missing"] == 0 and row["effective"] > 0
    assert directions[0] == pytest.approx([0, 0, 1])
    assert 0 < directions[1] @ directions[0] < 0.9
    assert directions[2][1] > 0.4 and directions[2] @ directions[0] < 0
    assert evidence[0]["scores"] == {"pair": 0.5, "pins": 1.0, "missing": 0.0}
    assert "hub" not in evidence[0]["visible"] and "hub" in evidence[2]["visible"]
    assert "unbound" in evidence[0]["visible"]


def test_transparent_panel_and_motion_use_actual_frame() -> None:
    """穿透外壳可见的内件应计入。运动姿态按输入时间复算，机位不可重置绑定姿势。"""
    scene = _subject()
    scene["materials"][0]["opacity"] = 0.18
    scene["time"] = 1
    scene["motions"] = [
        {
            "type": "rigid",
            "objects": ["panel", "hub", "pin", "unbound"],
            "period": 4,
            "travel": [3, 1, 0],
        }
    ]
    geometry = prepare(scene)[1].triangles
    center = (geometry.min(axis=(0, 1)) + geometry.max(axis=(0, 1))) * 0.5
    result = turntable(scene, {"inside": ["hub"]})
    assert result[0][0]["scores"]["inside"] == 1
    assert result[0][0]["camera"]["target"] == pytest.approx(center)
    assert result == turntable(scene, {"inside": ["hub"]})


def test_vertical_original_camera_and_empty_groups_are_supported() -> None:
    scene = _subject()
    scene["camera"].update(eye=[0, 6, 0], target=[0, 0, 0])
    evidence, _ = turntable(scene, {})
    assert all(view["visible"] and not view["scores"] for view in evidence)
    assert len({tuple(view["camera"]["eye"]) for view in evidence}) == 3


@pytest.mark.parametrize(
    "groups", [{"x": ["pin"]}, {"x": ["hub", "hub"]}, {"x": ["none"]}, {"": ["panel"]}]
)
def test_invalid_group_references_fail(groups: dict[str, list[str]]) -> None:
    with pytest.raises(ValueError, match="设计组"):
        turntable(_subject(), groups)


def test_edge_on_sheet_cannot_pass_as_a_real_view() -> None:
    scene = _subject()
    scene["objects"] = [
        {"id": "sheet", "mesh": "blade", "position": [0, 0, 0], "material": "shell"}
    ]
    scene["meshes"] = [
        {
            "id": "blade",
            "type": "mesh",
            "vertices": [[0, 0, 0], [0, 2, 0], [0, 0, 2]],
            "faces": [[0, 1, 2]],
        }
    ]
    scene.pop("arrays")
    with pytest.raises(ValueError, match="主视.*可辨"):
        turntable(scene, {})


def test_invalid_or_unreachable_camera_never_returns_partial_frames() -> None:
    scene = _subject()
    scene["camera"]["target"] = scene["camera"]["eye"]
    with pytest.raises(ValueError, match="重合"):
        turntable(scene, {})
    scene = _subject()
    for obj in scene["objects"] + scene["arrays"]:
        obj["position"][2] = 9999.9
    with pytest.raises(ValueError, match="主视"):
        turntable(scene, {})
