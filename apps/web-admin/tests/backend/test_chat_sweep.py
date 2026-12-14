"""通过真实三角面、法线、深度投影和关键帧检验通用立体曲线及阵列。"""

from copy import deepcopy
from typing import cast

import numpy as np
import pytest

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import expand_arrays, prepare
from toolkits.studio_chat.video import frame_document


def _scene(**mesh: object) -> dict[str, object]:
    return {
        "width": 96,
        "height": 64,
        "camera": {"eye": [0, 0, 5], "target": [0, 0, 0]},
        "materials": [{"id": "m", "color": "#f7821d"}],
        "meshes": [{"id": "a", "type": "box", **mesh}],
        "objects": [{"id": "one", "mesh": "a", "material": "m", "position": [0, 0, 0]}],
    }


def _array(**updates: object) -> dict[str, object]:
    return {
        "id": "grid",
        "mesh": "a",
        "material": "m",
        "position": [-1, -0.5, 0],
        "step": [1, 0, 0],
        "count": 3,
        "rowStep": [0, 1, 0],
        "rows": 2,
        "scale": [0.5, 0.5, 0.5],
        **updates,
    }


def _grid(**updates: object) -> dict[str, object]:
    spec = _scene()
    del spec["objects"]
    return {**spec, "arrays": [_array(**updates)]}


def test_loft_tips_have_no_degenerate_faces_and_keep_identity_across_views() -> None:
    spec = _scene(
        type="loft",
        axis=[0, 1, 0],
        sections=[
            [-1.8, 0, 0, 0, 0],
            [-1, 0, 0, 0.45, 0.25],
            [0.1, 0.2, 0, 0.5, 0.3],
            [1.1, 0.5, 0.3, 0.17, 0.09],
            [1.8, 0.5, 0.5, 0, 0],
        ],
        steps=6,
        segments=20,
    )
    before = deepcopy(spec)
    canonical = validate_scene(spec)
    assert validate_scene(canonical) == canonical and spec == before
    _, geo = prepare(spec)
    assert geo.triangles.shape == ((4 * 6 * 2 - 2) * 20, 3, 3)
    normals = np.cross(
        geo.triangles[:, 1] - geo.triangles[:, 0], geo.triangles[:, 2] - geo.triangles[:, 0]
    )
    assert np.all(np.linalg.norm(normals, axis=1) > 0)
    np.testing.assert_allclose(np.linalg.norm(geo.normals, axis=2), 1, atol=1e-6)
    front = scene_report(canonical)
    assert front["visibleObjects"] == ["one"]
    other = {**canonical, "camera": {"eye": [4, 2, 2], "target": [0, 0, 0]}}
    rear = scene_report(other)
    assert rear["geometrySha256"] == front["geometrySha256"] and rear["objects"] != front["objects"]
    assert render_scene(canonical) == render_scene(spec) != render_scene(other)


def test_ellipse_roll_preserves_true_section_axes_and_hard_end_caps() -> None:
    spec = _scene(
        type="loft",
        sections=[[0, 0, 0, 0.6, 0.2], [0, 0, 2, 0.6, 0.2]],
        axis=[1, 0, 0],
        twist=90,
        segments=16,
        steps=8,
    )
    _, geo = prepare(spec)
    vertices = geo.triangles.reshape(-1, 3)
    start = vertices[vertices[:, 2] == 0]
    end = vertices[vertices[:, 2] == 2]
    np.testing.assert_allclose(start.max(axis=0), [0.6, 0.2, 0], atol=1e-6)
    np.testing.assert_allclose(end.max(axis=0), [0.2, 0.6, 2], atol=1e-6)
    assert np.all(geo.normals[-32:-16, :, 2] == -1) and np.all(geo.normals[-16:, :, 2] == 1)
    assert len(geo.triangles) == (2 * 8 + 2) * 16


def test_tube_frame_survives_vertical_tangent_and_inflection() -> None:
    path = [[-1, -1, 0], [0, -0.5, 0], [0, 0.5, 0], [1, 1, 0.2]]
    tube = _scene(type="tube", path=path, radius=0.07, segments=12, steps=8, caps=False)
    _, geo = prepare(tube)
    assert len(geo.triangles) == 2 * 3 * 8 * 12
    # 第一条环带每一圈的零号顶点沿路径连续，半径固定且不会经过拐点时反转。
    rings = geo.triangles[: 3 * 8 * 12, 0].reshape(24, 12, 3)
    centers = rings.mean(axis=1)
    np.testing.assert_allclose(centers[::8], np.asarray(path[:-1], dtype=np.float64), atol=1e-6)
    rays = rings - centers[:, None, :]
    np.testing.assert_allclose(np.linalg.norm(rays, axis=2), 0.07, atol=1e-6)
    assert np.all((rays[:-1] * rays[1:]).sum(axis=2) > 0)
    assert scene_report(tube)["visibleObjects"] == ["one"]


def test_uneven_taper_stays_positive_without_radius_overshoot() -> None:
    sections = [
        [0, 0, 0, 0.01, 0.14],
        [0, 0, 0.03, 0.38, 0.16],
        [0, 0, 2, 0.28, 0.025],
        [0, 0, 2.07, 0, 0],
    ]
    _, geometry = prepare(
        _scene(type="loft", sections=sections, steps=12, segments=16, axis=[1, 0, 0])
    )
    ring = geometry.triangles[: 3 * 12 * 16, 0].reshape(36, 16, 3)
    rx, ry = ring[:, 0, 0], ring[:, 4, 1]
    assert np.all(rx > 0) and np.all(ry > 0)
    assert rx.max() == pytest.approx(0.38) and ry.max() == pytest.approx(0.16)
    assert np.all(np.diff(rx[:13]) > 0) and np.all(np.diff(rx[12:]) < 0)


def test_full_grid_is_bounded_and_preserves_order() -> None:
    scene, geo = prepare(_grid(count=16, rows=32, rowStep=[0, 0, 2]))
    assert len(scene.objects) == 512 and scene.objects[-1].id == "grid.31.15"
    assert scene.objects[-1].position == [14, -0.5, 62]
    np.testing.assert_array_equal(geo.owner, np.repeat(np.arange(512), 12))
    with pytest.raises(ValueError):
        validate_scene({**_scene(), "arrays": [_array(count=16, rows=32)]})


def test_instances_are_stable_and_individually_animatable() -> None:
    spec = _grid()
    original = deepcopy(spec)
    expanded = expand_arrays(spec)
    assert "arrays" not in expanded and spec == original and expand_arrays(expanded) == expanded
    canonical = validate_scene(spec)
    assert validate_scene(canonical) == canonical and validate_scene(expanded) == canonical
    objects = cast(list[dict], canonical["objects"])
    assert [obj["id"] for obj in objects] == [f"grid.{r}.{c}" for r in range(2) for c in range(3)]
    assert objects[4]["position"] == [0, 0.5, 0]
    report = scene_report(spec)
    assert report["triangles"] == 72 and report["visibleObjects"] == [
        item["id"] for item in objects
    ]
    assert render_scene(canonical) == render_scene(spec)
    motion: dict[str, object] = {
        "width": 96,
        "height": 64,
        "frames": 9,
        "fps": 9,
        "tracks": [
            {
                "target": "object:grid.1.1",
                "property": "position",
                "keys": [[0, 0, 0.5, 0], [8, 0, 1.5, 0]],
            }
        ],
    }
    at = frame_document({"action": "scene", "spec": canonical}, motion, 4)
    new = cast(dict, at["spec"])
    assert new["objects"][4]["position"] == [0, 1, 0]
    assert new["objects"][3] == objects[3] and objects[4]["position"] == [0, 0.5, 0]
    assert render_scene(canonical) != render_scene(new)


def test_single_row_can_follow_regular_objects_and_duplicate_ids_are_rejected() -> None:
    grid = _array()
    del grid["rows"], grid["rowStep"]
    spec = {**_scene(), "arrays": [grid]}
    assert [obj["id"] for obj in cast(list[dict], validate_scene(spec)["objects"])] == [
        "one",
        "grid.0.0",
        "grid.0.1",
        "grid.0.2",
    ]
    with pytest.raises(ValueError):
        validate_scene({**spec, "arrays": [grid, grid]})
    with pytest.raises(ValueError):
        validate_scene(
            {
                **spec,
                "objects": [
                    {"id": "grid.0.1", "mesh": "a", "material": "m", "position": [0, 0, 0]}
                ],
            }
        )


@pytest.mark.parametrize(
    "mesh",
    [
        {"type": "tube", "path": [[0, 0, 0], [0, 0, 0]], "radius": 0.1},
        {"type": "tube", "path": [[0, 0, 0], [1, 0, 0], [0, 0, 0]], "radius": 0.1},
        {"type": "tube", "path": [[0, 0, 0], [0, 1, 0]], "radius": 0},
        {"type": "tube", "path": [[0, 0, 0], [0, 1, 0]], "radius": 0.1, "steps": 0},
        {"type": "tube", "path": [[0, 0, 0], [0, 1, 0]], "radius": 0.1, "segments": True},
        {
            "type": "tube",
            "path": [[0, i, 0] for i in range(48)],
            "radius": 0.1,
            "segments": 48,
            "steps": 12,
        },
        {"type": "loft", "sections": [[0, 0, 0, 0, 0], [0, 1, 0, 0, 0]]},
        {"type": "loft", "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 0, 0], [0, 2, 0, 1, 1]]},
        {"type": "loft", "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 0, 1]]},
        {"type": "loft", "sections": [[0, 0, 0, -1, 1], [0, 1, 0, 1, 1]]},
        {"type": "loft", "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 1, 1]], "axis": [0, 1, 0]},
        {"type": "loft", "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 1, 1]], "twist": 720},
        {"type": "loft", "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 1, float("nan")]]},
    ],
)
def test_invalid_sweeps(mesh: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_scene(_scene(**mesh))


@pytest.mark.parametrize(
    "change",
    [
        {"count": True},
        {"rows": 0},
        {"count": 300, "rows": 2},
        {"step": [0, 0, 0]},
        {"rowStep": [2, 0, 0]},
        {"rowStep": [0, 0, 0]},
        {"position": [10000, 1, 0]},
        {"position": [float("inf"), 0, 0]},
        {"mesh": "absent"},
        {"extra": "unknown"},
    ],
)
def test_invalid_arrays(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_scene(_grid(**change))


def test_expanded_triangle_limit_and_time_effects_validation() -> None:
    many = {
        **_grid(count=100),
        "meshes": [
            {"type": "tube", "id": "a", "path": [[0, 0, 0], [0, 1, 0], [0, 2, 0]], "radius": 0.05}
        ],
    }
    with pytest.raises(ValueError, match="实例展开"):
        validate_scene(many)
    for updates in (
        {"time": -1},
        {"time": 3601},
        {"time": float("nan")},
        {"effects": {"hologram": ["unknown"]}},
    ):
        with pytest.raises(ValueError):
            validate_scene({**_scene(), **updates})
    scene = validate_scene(
        {
            **_scene(),
            "time": 3600,
            "effects": {"hologram": ["m"]},
            "materials": [
                {"id": "m", "color": "#ff7722", "surface": {"kind": "dots", "color": "#ffffff"}}
            ],
        }
    )
    assert validate_scene(scene) == scene
