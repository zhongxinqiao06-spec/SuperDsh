"""通用整景的装配组动作、镜头安全边距和多方向观察测试。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.art_movie import _film, check_shots
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_motion import deform_geometry
from toolkits.studio_chat.video_timeline import parse_timeline, project_frame
from toolkits.studio_chat.world_camera import (
    Motion,
    attach_motion,
    fit_main,
    inspect_world,
    plan_shots,
)


def _camera(x: float, y: float, z: float) -> Record:
    return {"eye": [x, y, z], "target": [0, 1, 0], "fov": 46}


def _world() -> Record:
    return {
        "width": 192,
        "height": 112,
        "camera": _camera(0, 2, 10),
        "materials": [
            dict(id="frost", color="#89d5b8", opacity=0.45),
            dict(id="clay", color="#ab8075"),
        ],
        "meshes": [dict(id="unit", type="box")],
        "objects": [
            dict(id="outer", mesh="unit", material="frost", scale=[3, 1, 1], position=[0, 1, 0]),
            dict(
                id="inner", mesh="unit", material="clay", scale=[2, 0.65, 0.65], position=[0, 1, 0]
            ),
            dict(
                id="structure", mesh="unit", material="clay", scale=[4, 5, 2], position=[6, 2, -3]
            ),
        ],
    }


def _views() -> list[Record]:
    return [_camera(-5, 2, 4), _camera(2, 6, 6), _camera(1.0, 1.0, 0.2)]


def test_wave_spine_and_motion_bind_only_approved_assembly() -> None:
    source = _world()
    initial = deepcopy(source)
    spec = attach_motion(
        source,
        ["outer", "inner"],
        {
            "type": "wave",
            "spine": "-x",
            "direction": [0, 0, 1],
            "angle": 29,
            "travel": [-0.45, 0.3, 0],
        },
    )
    assert source == initial
    rig = spec["motions"][0]
    assert rig["start"] == [1.5, 1, 0] and rig["end"] == [-1.5, 1, 0]
    scene, rest = prepare_rest(spec)
    moved = deform_geometry(scene, rest, 1.5)
    for i in (0, 1, 2):
        same = np.array_equal(moved.triangles[rest.owner == i], rest.triangles[rest.owner == i])
        assert same == (i == 2)
    with pytest.raises(ValueError, match="重复绑定"):
        attach_motion(spec, ["inner"], {"type": "rigid", "travel": [0, 1, 0]})
    with pytest.raises(ValueError, match="主体实例ID"):
        attach_motion(spec, ["absent"], {"type": "static"})


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "wave", "angle": 8, "spine": "+y", "direction": [0, -1, 0]},
        {"type": "rigid"},
        {"type": "rigid", "direction": [0, 0, 0], "angle": 10},
        {"type": "static", "travel": [0, 1, 0]},
        {"type": "rigid", "angle": float("nan")},
    ],
)
def test_invalid_motion_cannot_fake_movement(bad: Record) -> None:
    with pytest.raises(ValueError):
        Motion.model_validate(bad)


@pytest.mark.parametrize("moving", [False, True])
def test_every_frame_fits_and_motion_is_independent_of_camera(moving: bool) -> None:
    ids = ["outer", "inner"]
    spec = _world()
    if moving:
        spec = attach_motion(spec, ids, {"type": "rigid", "travel": [0, 1, 0], "angle": 6})
    raw = _views()
    original = deepcopy(raw)
    spec = fit_main(spec, ids)
    shots = plan_shots(spec, ids, raw)
    assert raw == original
    check_shots({"spec": spec, "locked": ["object:" + name for name in ids]}, shots)
    source, time = _film(spec, shots)
    timeline = parse_timeline(time)
    assert timeline.frames == (72 if moving else 60)
    for i in range(timeline.frames):
        frame = project_frame(source, timeline, i)["spec"]
        assert isinstance(frame, dict)
        if i == 0:
            assert frame["camera"] == spec["camera"]
        report: Record = scene_report({**frame, "width": 192, "height": 112})
        for obj in report["objects"][:2]:
            assert not obj["touchesFrame"] and obj["visiblePixels"] > 0
    result = inspect_world(spec, ids, shots)
    metrics = result["metrics"]
    assert not result["issues"]
    assert len(metrics["frames"]) == 7 and len(metrics["turns"]) == 24
    assert metrics["emptyViews"] == metrics["skyOnly"] > 0 and metrics["openWater"] == 0
    assert (metrics["maxSubjectDisplacement"] > 0.8) == moving
    assert all(v["visibility"] == pytest.approx(1, abs=1e-3) for v in metrics["views"])


def test_repair_obstructed_camera_without_moving_objects() -> None:
    spec = _world()
    ids = ["outer", "inner"]
    baseline = plan_shots(spec, ids, _views())
    before = baseline.model_dump()
    obstacle = spec["objects"][-1]
    obstacle.update(position=[0, 1.5, 6], scale=[1.7, 2.0, 1.0])
    # 同机位对照不能把被遮挡的机位先自动挪开再计分。
    fixed = inspect_world(spec, ids, baseline)
    assert fixed["metrics"]["views"][0]["visibility"] == 0
    assert any("主景主体被遮挡" in error for error in fixed["issues"])
    assert baseline.model_dump() == before
    with pytest.raises(ValueError, match="主体可见"):
        plan_shots(spec, ids, _views())
    repaired = fit_main(spec, ids)
    assert repaired["objects"] == spec["objects"]
    assert repaired["camera"]["eye"] != spec["camera"]["eye"]
    views = _views()
    views[:2] = [spec["camera"]] * 2
    shots = plan_shots(repaired, ids, views)
    assert len({tuple(v.camera.eye) for v in shots.views}) == 2
    with pytest.raises(ValueError, match="副机位"):
        plan_shots(repaired, ids, [])


def test_no_mesh_over_water_and_near_obstructions_are_distinct() -> None:
    spec = _world()
    spec["effects"] = {"water": {"level": 0}}
    spec["objects"][-1].update(position=[0, 1, 13], scale=[6, 6, 1])
    ids = ["outer", "inner"]
    shots = plan_shots(spec, ids, _views())
    survey = inspect_world(spec, ids, shots)
    assert survey["metrics"]["openWater"] > 0
    assert survey["metrics"]["blockedViews"] > 0
    assert any("占满" in issue for issue in survey["issues"])
