"""以离线合成主体回归自动剪影、轴向坐标、杂点抑制和几何复测。"""

import json
from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.creative_session import Record


def _encode(image: Image.Image) -> bytes:
    buf = BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def _shape(vertical: bool = False, dark: bool = False) -> bytes:
    y = np.linspace(15, 90, 350, dtype=float)[:, None]
    if vertical:
        y = np.linspace(15, 90, 600, dtype=float)[None, :]
    background = y + np.random.default_rng(105).normal(0, 5, (350, 600))
    field = np.clip(background, 0, 255).astype(np.uint8)
    picture = Image.fromarray(255 - field if dark else field).convert("RGB")
    draw = ImageDraw.Draw(picture)
    draw.ellipse(
        (235, 65, 365, 285) if vertical else (130, 115, 470, 235),
        fill="#25222A" if dark else "#D5F5E9",
    )
    draw.rectangle((100, 90, 108, 155), fill="red")
    return _encode(picture)


@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("dark", [False, True])
def test_axis_aligned_envelopes_reject_detached_noise(vertical: bool, dark: bool) -> None:
    pixels = _shape(vertical, dark)
    rect = [405, 60, 795, 640] if vertical else [200, 170, 1000, 530]
    info = silhouette(pixels, rect)
    assert info["axis"] == ("y" if vertical else "x")
    assert 0.65 <= info["confidence"] <= 1
    expected = [470, 130, 730, 570] if vertical else [260, 230, 940, 470]
    np.testing.assert_allclose(info["bounds"], expected, atol=6)
    centers = [row[0] for row in info["sections"]]
    assert len(centers) == 21 and centers == sorted(set(centers))
    assert all(row[1] < row[2] for row in info["sections"])
    assert abs(info["widest"][0] - (350 if vertical else 600)) <= 50
    assert "error" not in info


@pytest.mark.parametrize(
    "rect", [[], [-12, 2, 400, 320], [0, 0, 1202, 700], [0, 0, 28, 30], [0, 0, 60, float("nan")]]
)
def test_reject_unreliable_bounds(rect: list[float]) -> None:
    assert silhouette(_shape(), rect) == {}


def test_missing_or_uniform_reference_produces_no_constraint() -> None:
    bounds = [100, 50, 900, 590]
    assert silhouette(None, bounds) == {}
    assert silhouette(b"bad", bounds) == {}
    assert silhouette(_encode(Image.new("RGB", (600, 350), "#444444")), bounds) == {}
    rng = np.random.default_rng(10)
    noise = Image.fromarray(rng.integers(0, 255, size=(350, 600, 3), dtype=np.uint8))
    assert silhouette(_encode(noise), bounds) == {}


def test_small_gap_preserves_a_nearby_attachment_but_not_the_edge_of_the_frame() -> None:
    image = Image.new("RGB", (600, 350), "black")
    draw = ImageDraw.Draw(image)
    draw.ellipse((160, 120, 340, 230), fill="white")
    draw.ellipse((357, 165, 407, 185), fill="#88AABB")
    draw.rectangle((130, 110, 135, 220), fill="white")
    result = silhouette(_encode(image), [260, 160, 880, 540])
    np.testing.assert_allclose(result["bounds"], [320, 240, 814, 460], atol=5)


def test_measures_real_geometry_with_transparency_and_overflow() -> None:
    ref = Image.new("RGB", (600, 350), "black")
    ImageDraw.Draw(ref).rectangle((200, 125, 399, 224), fill="white")
    pixels = _encode(ref)
    box = [340, 210, 860, 490]
    project: Record = {
        "camera": {"eye": [0, 0, 3.55], "target": [0, 0, 0], "fov": 90},
        "meshes": [{"type": "box", "id": "unit"}],
        "objects": [
            {
                "mesh": "unit",
                "material": "glass",
                "position": [0, 0, 0],
                "id": "shape",
                "scale": [4, 2, 0.1],
            }
        ],
        "materials": [{"id": "glass", "color": "#101920", "opacity": 0.2}],
    }
    backup = deepcopy(project)
    aligned = silhouette(pixels, box, project)
    assert aligned["error"] < 0.05 and 0.95 < aligned["areaRatio"] < 1.05
    assert json.loads(json.dumps(aligned)) == aligned and project == backup
    project["objects"][0]["scale"] = [8, 2, 0.1]
    over = silhouette(pixels, box, project)
    assert 0.46 < over["error"] < 0.54 and over["areaRatio"] > 1.9
    project["objects"][0]["position"] = [20, 0, 0]
    assert silhouette(pixels, box, project)["error"] == 1
