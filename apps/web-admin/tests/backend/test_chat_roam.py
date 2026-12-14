"""验证离线自由观察的静态契约、真实网格和防篡改，不以静态检查冒充浏览器实测。"""

import json
from base64 import b64decode
from typing import cast

import numpy as np
import pytest

from toolkits.studio_chat.interaction import build_interaction, check_interaction
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.interaction_raster import BAND_MASK
from toolkits.studio_chat.interaction_template import DATA_CLOSE, DATA_OPEN
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest


def _gallery() -> dict[str, object]:
    return {
        "width": 384,
        "height": 240,
        "camera": {"eye": [0, 1.3, 4], "target": [0, 0, 0]},
        "meshes": [{"id": "stand", "type": "box"}, {"id": "ball", "type": "sphere"}],
        "materials": [
            {
                "id": "wall",
                "color": "#232949",
                "surface": {"kind": "grid", "color": "#ffd692", "emission": 1.2, "repeat": [5, 8]},
            },
            {"id": "gold", "color": "#fda855", "metallic": 0.3},
        ],
        "objects": [
            {"id": "sample", "mesh": "ball", "material": "gold", "position": [0, 0.3, 0]},
        ],
        "arrays": [
            {
                "id": "walls",
                "mesh": "stand",
                "material": "wall",
                "position": [-2, 0, -1.5],
                "scale": [0.8, 2, 1],
                "count": 5,
                "step": [1, 0, 0],
            },
        ],
        "motions": [
            {
                "type": "wave",
                "objects": ["sample"],
                "start": [0, -0.2, 0],
                "end": [0, 0.8, 0],
                "direction": [1, 0, 0],
                "angle": 25,
                "offset": [0.4, 0, 0],
                "period": 4,
            }
        ],
        "effects": {
            "water": {"level": -0.3},
            "pointLights": [{"position": [1, 1, 1], "color": "#ffad62", "radius": 2}],
            "particles": [
                {
                    "count": 90,
                    "size": [5, 2, 2],
                    "center": [0, 0.5, 0],
                    "velocity": [0.5, 0.2, 0],
                    "color": "#ddf7ff",
                }
            ],
        },
    }


def _views(scene: dict[str, object]) -> list[tuple[str, bytes]]:
    right = {**scene, "camera": {"eye": [2, 1.5, 3], "target": [0, 0, 0]}}
    return [("正面", render_scene(scene)), ("右侧", render_scene(right))]


def test_embedded_geometry_matches_real_world_triangles() -> None:
    scene = _gallery()
    views = _views(scene)
    plain = build_interaction("展览", views)
    assert not check_interaction(plain)["hasRoam"]
    assert b'id="world"' not in plain
    html = build_interaction("展览", views, scene=scene)
    assert html == build_interaction("展览", views, scene=scene)
    assert BAND_MASK.encode() not in html and b'"span":' not in html
    report = check_interaction(html)
    assert report["passed"] and report["hasRoam"] and not report["browserTested"]
    assert b'id="world"' in html and b"connect-src 'none'" in html
    assert b"webgl" not in html.lower() and b"fetch(" not in html
    _, geometry = prepare_rest(scene)
    assert report["triangles"] == len(geometry.triangles)
    world = json.loads(html.split(DATA_OPEN)[1].split(DATA_CLOSE)[0])["world"]
    points = np.frombuffer(b64decode(world["vertices"]), "<f4").reshape(-1, 9)
    faces = np.frombuffer(b64decode(world["indices"]), "<u4").reshape(-1, 3)
    np.testing.assert_array_equal(points[faces, :3], geometry.triangles)
    np.testing.assert_array_equal(points[faces, 3:6], geometry.normals)
    np.testing.assert_array_equal(points[faces[:, 0], 8], geometry.owner)
    assert world["motions"][0]["objects"] == ["sample"]
    for changed in (
        html.replace(world["indices"].encode(), b"AAAA"),
        html.replace(b'"vertices":', b'"arbitrary":'),
        html.replace(b"function makeRaster", b"function altered"),
    ):
        assert not check_interaction(changed)["passed"]


def test_roam_bundle_keeps_band_and_rejects_missing_shader() -> None:
    scene = _gallery()
    materials = cast(list[dict], scene["materials"])
    materials[1]["surface"] = {"kind": "band", "color": "#0033ff", "span": [0.3, 0.5]}
    html = build_interaction("展览", _views(scene), scene=scene)
    assert BAND_MASK.encode() in html
    assert check_interaction(html)["passed"]
    assert not check_interaction(html.replace(BAND_MASK.encode(), b""))["passed"]


def test_roam_rejects_scripts_and_mismatched_frame_dimensions() -> None:
    scene = _gallery()
    views = _views(scene)
    materials = cast(list[dict], scene["materials"])
    surface = {"kind": "label", "color": "#ffffff", "text": "</script>"}
    for changed in (
        {**scene, "script": "anything"},
        {**scene, "width": 280},
        {**scene, "materials": [{**materials[0], "surface": surface}, materials[1]]},
    ):
        with pytest.raises(ValueError):
            build_interaction("展览", views, scene=changed)


@pytest.mark.parametrize("kind", ["radial", "gradient"])
def test_surface_coordinates_are_bound_to_rest_shape(kind: str) -> None:
    scene = _gallery()
    cast(list[dict], scene["materials"])[1]["surface"] = {"kind": kind, "color": "#aabbcc"}
    world = compile_scene(scene, (384, 240))
    points = np.frombuffer(b64decode(str(world["vertices"])), "<f4").reshape(-1, 9)
    ball = points[points[:, 8] == 0]
    if kind == "radial":
        np.testing.assert_allclose(ball[:, 6:8], ball[:, [0, 2]], atol=1e-6)
    else:
        height = ball[:, 1]
        assert ball[np.argmax(height), 7] == pytest.approx(0)
        assert ball[np.argmin(height), 7] == pytest.approx(1)
