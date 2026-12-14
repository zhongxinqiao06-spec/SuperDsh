"""仅使用合成控制网和几何投影核验三维弯曲、逆变换与回退。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.craft_bend import fit_bend
from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation, prepare
from toolkits.studio_chat.scene_raster import project


def _subject(vertical: bool = False, bent: bool = False) -> Record:
    orientation = [0, 0, 90 if vertical else 0]
    knots = np.linspace(-2, 2, 9)
    sections = [[float(x), float(0.4 - 0.25 * x * x if bent else 0), 0, 0.36, 0.24] for x in knots]
    return {
        "width": 600,
        "height": 350,
        "samples": 1,
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0], "fov": 45},
        "materials": [{"id": "albedo", "color": "#7788AA", "opacity": 0.5}],
        "objects": [
            {
                "id": "core",
                "material": "albedo",
                "mesh": "shape",
                "position": [0, 0, 0],
                "rotation": orientation,
                "scale": [1.2, 0.9, 0.8],
            }
        ],
        "meshes": [{"id": "shape", "type": "loft", "axis": [0, 1, 0], "sections": sections}],
    }


def _pixels(spec: Record) -> bytes:
    mask = project(*prepare(spec)).face.reshape(350, 600) >= 0
    buf = BytesIO()
    Image.fromarray(mask.astype(np.uint8) * 255).save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.parametrize("vertical", [False, True])
def test_fit_tracks_bend_on_each_axis_with_unchanged_topology(vertical: bool) -> None:
    box = [470.0, 80.0, 730.0, 620.0] if vertical else [320.0, 220.0, 880.0, 480.0]
    src = _subject(vertical)
    original = deepcopy(src)
    img = _pixels(_subject(vertical, True))
    candidate, log = fit_bend(src, img, box)
    assert src == original and candidate != src
    assert log["changed"] and log["after"] < log["before"] - 0.15
    assert log["after"] == min(item["error"] for item in log["trials"])
    assert log["after"] == silhouette(img, log["window"], candidate)["error"]
    assert candidate["materials"] == src["materials"] and candidate["camera"] == src["camera"]
    assert candidate["objects"][0]["rotation"] == src["objects"][0]["rotation"]
    old, new = (prepare(p)[1] for p in (src, candidate))
    assert new.triangles.shape == old.triangles.shape and not np.allclose(new.normals, old.normals)
    assert np.isfinite(new.normals).all()


def test_companions_retain_coincident_control_points_across_rotations() -> None:
    box = [320.0, 220.0, 880.0, 480.0]
    src = _subject()
    src["meshes"].extend(
        [
            {
                "id": "cable",
                "type": "tube",
                "path": [[0, 0, 0], [0, 1, 0], [0, 2, 0]],
                "radius": 0.04,
            },
            {
                "id": "surface",
                "type": "patch",
                "grid": [[[x * 0.5, y * 0.07, 0] for x in range(3)] for y in range(3)],
            },
            {"id": "pin", "type": "sphere", "segments": 8},
        ]
    )
    for mesh, rotation, scale in (
        ("cable", [0, 0, -90], [0.4, 1.2, 0.6]),
        ("surface", [0, 0, 0], [2.4, 1, 1]),
        ("pin", [10, 25, 11], [0.12, 0.12, 0.12]),
    ):
        anchor = [2.4, 0, 0] if mesh == "pin" else [0, 0, 0]
        src["objects"].append(
            {
                "id": mesh,
                "mesh": mesh,
                "material": "albedo",
                "position": anchor,
                "rotation": rotation,
                "scale": scale,
            }
        )
    before = deepcopy(src)
    updated, dec = fit_bend(src, _pixels(_subject(bent=True)), box)
    assert dec["changed"] and src == before
    by_id = {m["id"]: m for m in updated["meshes"]}
    nodes = [
        by_id["shape"]["sections"][-1][:3],
        by_id["cable"]["path"][-1],
        by_id["surface"]["grid"][0][-1],
        [0, 0, 0],
    ]
    attachment = updated["objects"][-1]["position"]
    assert not np.allclose(attachment, [2.4, 0, 0])
    for p, obj in zip(nodes, updated["objects"], strict=True):
        world = _rotation(obj["rotation"]) @ (np.asarray(obj["scale"]) * p) + obj["position"]
        np.testing.assert_allclose(world, attachment, atol=2e-6)


@pytest.mark.parametrize(
    "mode",
    ["empty", "unreliable", "duplicate", "array", "stationary", "occluded", "short", "moving"],
)
def test_unsupported_inputs_and_unchanged_shapes_preserve_original(mode: str) -> None:
    subject = _subject()
    image = _pixels(_subject(bent=True))
    if mode == "empty":
        image = b""
    elif mode == "unreliable":
        image = b"not an image"
    elif mode == "duplicate":
        subject["objects"].append({**subject["objects"][0], "id": "second"})
    elif mode == "array":
        subject["arrays"] = [{"id": "group"}]
    elif mode == "stationary":
        image = _pixels(subject)
    elif mode == "occluded":
        subject["objects"][0]["position"] = [-60, 0, 0]
    elif mode == "short":
        subject["meshes"][0]["sections"] = subject["meshes"][0]["sections"][:3]
    elif mode == "moving":
        subject["motions"] = [{"type": "wave"}]
    before = deepcopy(subject)
    updated, dec = fit_bend(subject, image, [320.0, 220.0, 880.0, 480.0])
    assert updated is subject and subject == before and not dec["changed"]
