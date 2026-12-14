"""验证真实顶点和法线随时间变化，不把移动机位或背景当成装配体运动。"""

from copy import deepcopy
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import (
    deform_geometry,
    effective_motions,
    motion_report,
    prepare,
    prepare_rest,
)
from toolkits.studio_chat.video import frame_document, render_video, review_video, sample_video


def _wave(**options: object) -> dict[str, object]:
    return {
        "type": "wave",
        "objects": ["left", "right"],
        "period": 2,
        "start": [-1, 0, 0],
        "end": [1, 0, 0],
        "direction": [0, 1, 0],
        "angle": 30,
        "cycles": 0.6,
        "ramp": 1.2,
        "followers": [{"id": "end", "anchor": [1, 0.25, 0.25]}],
        **options,
    }


def _scene(*motions: dict[str, object]) -> dict[str, object]:
    return {
        "width": 128,
        "height": 80,
        "camera": {"eye": [0, 1, 4], "target": [0, 0, 0]},
        "materials": [{"id": "color", "color": "#de7d13"}],
        "meshes": [{"id": "block", "type": "box"}],
        "objects": [
            {"id": name, "material": "color", "mesh": "block", "position": center, "scale": size}
            for name, center, size in [
                ("left", [-0.5, 0, 0], [1, 0.5, 0.5]),
                ("right", [0.5, 0, 0], [1, 0.5, 0.5]),
                ("end", [1.125, 0.375, 0.375], [0.25, 0.25, 0.25]),
                ("static", [0, -1, 0], [1, 0.1, 0.5]),
            ]
        ],
        "motions": list(motions),
    }


def test_shared_cross_mesh_seams_and_rigid_attachment_arbitrary_frame() -> None:
    spec = _scene(_wave())
    saved = deepcopy(spec)
    scene, rest = prepare_rest(spec)
    original = rest.triangles.copy()
    pose = deform_geometry(scene, rest, 0.4)
    for time in (1.2, 0, 0.75, 0.4):
        moved = deform_geometry(scene, rest, time)
        np.testing.assert_array_equal(moved.owner, rest.owner)
        np.testing.assert_allclose(np.linalg.norm(moved.normals, axis=2), 1, atol=1e-6)
        np.testing.assert_array_equal(moved.triangles[rest.owner == 3], original[rest.owner == 3])
        # 两网格之间共享的一圈接缝及刚性附件的单一接合点逐帧仍重合。
        for old in [[0, y, z] for y in (-0.25, 0.25) for z in (-0.25, 0.25)] + [[1, 0.25, 0.25]]:
            at = np.all(original == old, axis=-1)
            assert len(np.unique(rest.owner[np.any(at, axis=1)])) == 2
            assert np.unique(moved.triangles[at], axis=0).shape == (1, 3)
        before = original[rest.owner == 2].reshape(-1, 3)
        after = moved.triangles[rest.owner == 2].reshape(-1, 3)
        np.testing.assert_allclose(
            np.linalg.norm(before - before[0], axis=1),
            np.linalg.norm(after - after[0], axis=1),
            atol=1e-6,
        )
    np.testing.assert_array_equal(pose.triangles, prepare({**spec, "time": 0.4})[1].triangles)
    np.testing.assert_array_equal(rest.triangles, original)
    assert spec == saved and validate_scene(validate_scene(spec)) == validate_scene(spec)


def test_rigid_array_motion_group_pivot_translation_and_periodicity() -> None:
    rigid: dict[str, object] = {
        "type": "rigid",
        "objects": ["row"],
        "period": 4,
        "angle": 90,
        "axis": [0, 0, 1],
        "pivot": [1, 0, 0],
        "offset": [0, 1, 0],
        "travel": [0.5, 0, 0],
    }
    spec = _scene(rigid)
    del spec["objects"]
    spec["arrays"] = [
        {
            "id": "row",
            "mesh": "block",
            "material": "color",
            "position": [2, 0, 0],
            "count": 3,
            "step": [1, 0, 0],
        }
    ]
    scene, rest = prepare_rest(spec)
    assert effective_motions(scene, rest)[0]["objects"] == ["row.0.0", "row.0.1", "row.0.2"]
    pose = deform_geometry(scene, rest, 1)
    for i in range(3):
        part = pose.triangles[rest.owner == i].reshape(-1, 3)
        np.testing.assert_allclose(
            (part.max(axis=0) + part.min(axis=0)) / 2, [1.5, i + 2, 0], atol=1e-6
        )
    np.testing.assert_allclose(pose.normals[:, :, 0], -rest.normals[:, :, 1], atol=1e-6)
    np.testing.assert_allclose(
        deform_geometry(scene, rest, 5).triangles, pose.triangles + [2, 0, 0], atol=1e-6
    )


def test_motion_report_matches_geometry_and_does_not_count_camera_motion() -> None:
    spec = _scene(_wave(angle=55, ramp=3, cycles=3))
    report = motion_report(spec, [0, 0.31, 0.73])
    assert report["passed"] and report["movedObjects"] == ["left", "right", "end"]
    assert 0 < cast(list[float], report["effectiveAngles"])[0] < 55
    assert cast(float, report["maxDisplacement"]) > cast(float, report["rmsDisplacement"]) > 0
    assert (
        cast(list[str], report["geometrySha256"])[1]
        == scene_report({**spec, "time": 0.31})["geometrySha256"]
    )
    still = _scene()
    assert not motion_report(still, [0, 1])["passed"]
    assert (
        scene_report(still)["geometrySha256"]
        == scene_report({**still, "camera": {"eye": [3, 1, 4], "target": [0, 0, 0]}})[
            "geometrySha256"
        ]
    )
    assert render_scene(spec) != render_scene({**spec, "time": 0.31})


def test_tube_bend_keeps_arclength_and_transports_normals() -> None:
    spec = _scene(_wave(objects=["line"], followers=[], ramp=1, cycles=0.5))
    spec["meshes"] = [
        {
            "id": "line",
            "type": "tube",
            "path": [[-1, 0, 0], [0, 0, 0], [1, 0, 0]],
            "radius": 0.03,
            "segments": 12,
            "steps": 12,
            "caps": False,
        }
    ]
    spec["objects"] = [{"id": "line", "mesh": "line", "material": "color", "position": [0, 0, 0]}]
    scene, rest = prepare_rest(spec)
    moved = deform_geometry(scene, rest, 0.5)
    rings = moved.triangles[:288, 0, :].reshape(24, 12, 3)
    center = rings.mean(axis=1)
    np.testing.assert_allclose(np.linalg.norm(np.diff(center, axis=0), axis=1), 2 / 24, rtol=0.002)
    radial = rings - center[:, None, :]
    np.testing.assert_allclose(
        radial / 0.03, moved.normals[:288, 0, :].reshape(24, 12, 3), atol=1e-5
    )
    assert not np.allclose(moved.normals, rest.normals)


def test_motion_only_movie_has_distinct_decoded_frames(tmp_path: Path) -> None:
    spec = _scene(_wave(offset=[0, 0.25, 0]))
    doc: dict[str, object] = {"action": "scene", "spec": spec}
    timeline: dict[str, object] = {
        "frames": 6,
        "fps": 6,
        "width": 128,
        "height": 80,
        "tracks": [],
        "useMotions": True,
    }
    frame = cast(dict, frame_document(doc, timeline, 3)["spec"])
    assert frame["time"] == 0.5 and frame["camera"] == spec["camera"] and "time" not in spec
    data = render_video(doc, timeline, str(tmp_path))
    report = review_video(data, timeline, str(tmp_path))
    assert report["passed"] and not report["frozenPairs"]
    assert sample_video(data, 0, str(tmp_path)) != sample_video(data, 3, str(tmp_path))
    with pytest.raises(ValueError):
        frame_document({"action": "scene", "spec": _scene()}, timeline, 0)
    with pytest.raises(ValueError):
        frame_document({"action": "scene", "spec": {**spec, "time": 3600}}, timeline, 1)


@pytest.mark.parametrize(
    "motion",
    [
        _wave(start=[1, 0, 0]),
        _wave(direction=[1, 0, 0]),
        _wave(period=0),
        _wave(period=True),
        _wave(objects=["absent"]),
        _wave(objects=["left", "left"]),
        _wave(objects=["end"]),
        _wave(angle=56),
        _wave(cycles=float("inf")),
        _wave(ramp=-1),
        _wave(path="untrusted"),
        {"type": "rigid", "objects": ["left"], "period": 2},
        {"type": "rigid", "objects": ["left"], "period": 2, "angle": 5, "axis": [0, 0, 0]},
    ],
)
def test_invalid_motion(motion: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        prepare(_scene(motion))


def test_overlapping_bindings_or_invalid_time_rejected() -> None:
    with pytest.raises(ValueError):
        prepare(
            _scene(
                _wave(), {"type": "rigid", "objects": ["left"], "period": 3, "offset": [1, 0, 0]}
            )
        )
    scene, rest = prepare_rest(_scene(_wave()))
    for t in (-1, 3601, float("nan"), True):
        with pytest.raises(ValueError):
            deform_geometry(scene, rest, t)
    for times in ([0.0], [0.0] * 33):
        with pytest.raises(ValueError):
            motion_report(_scene(_wave()), times)
