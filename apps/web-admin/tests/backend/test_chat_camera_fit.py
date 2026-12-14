"""真实三维投影、动态视场角和导演候选回退的合成测试，不调用外部模型。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.art_movie import (
    Shots,
    _film,
    _parse_shots,
    check_shots,
    direct,
    fit_cameras,
)
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.video_timeline import parse_timeline, project_frame


def _project() -> Record:
    return {
        "locked": ["object:column"],
        "spec": {
            "camera": {"eye": [0, 0, 10], "target": [0, 0, 0], "fov": 40},
            "width": 192,
            "height": 112,
            "materials": [{"id": "stone", "color": "#998877"}],
            "meshes": [{"id": "solid", "type": "box"}],
            "objects": [
                dict(
                    id="column",
                    mesh="solid",
                    material="stone",
                    position=[0, 0, 0],
                    scale=[1, 5, 1],
                )
            ],
            "motions": [dict(type="rigid", objects=["column"], period=2, angle=12, axis=[0, 0, 1])],
        },
    }


def _proposal() -> Record:
    return {
        "main": "初始",
        "views": [
            dict(name="左侧", camera={"eye": [-4, 0, 4], "target": [0, 0, 0], "fov": 20}),
            dict(name="右侧", camera={"eye": [6, 1, 11], "target": [0, 0, 0], "fov": 42}),
        ],
        "tracks": [
            {
                "target": "camera",
                "property": "eye",
                "easing": "spline",
                "keys": [[0, 0, 0, 10], [33, 1, 0, 5.5], [71, 2, 0, 7]],
            }
        ],
    }


def test_only_explicit_duplicate_main_can_be_removed() -> None:
    anchor = _project()["spec"]["camera"]
    data = _proposal()
    copy = deepcopy(anchor)
    copy["eye"][0] += 0.0000001
    data["views"].insert(1, {"name": data["main"], "camera": copy})
    assert _parse_shots(data, anchor) == Shots.model_validate(_proposal())
    assert len(data["views"]) == 3
    copy["eye"][0] += 1
    with pytest.raises(ValueError):
        _parse_shots(data, anchor)


@pytest.mark.parametrize("zoom", [False, True])
def test_projection_keeps_full_track_without_clipping_any_frame(zoom: bool) -> None:
    project = _project()
    raw = _proposal()
    if zoom:
        raw["tracks"].append(
            dict(target="camera", property="fov", easing="spline", keys=[[0, 40], [71, 45]])
        )
    original = deepcopy(raw)
    requested = Shots.model_validate(raw)
    with pytest.raises(ValueError, match="主体出框"):
        check_shots(project, requested)
    fitted, factor = fit_cameras(project, requested)
    assert factor == 1 and raw == original and requested == Shots.model_validate(original)
    assert fitted.tracks[0] == requested.tracks[0]
    assert fitted.views[0].camera.eye == requested.views[0].camera.eye
    assert fitted.views[0].camera.fov > requested.views[0].camera.fov
    assert fitted.views[1] == requested.views[1]
    assert fitted.tracks[-1].property == "fov"
    start, end = fitted.tracks[-1].keys
    assert end[1] - start[1] == pytest.approx(5 if zoom else 0)
    check_shots(project, fitted)
    source, raw_timeline = _film(project["spec"], fitted)
    parsed = parse_timeline(raw_timeline)
    for i in range(parsed.frames):
        scene = project_frame(source, parsed, i)["spec"]
        assert isinstance(scene, dict)
        report: Record = scene_report({**scene, "width": 192, "height": 112, "samples": 1})
        assert report["objects"][0]["visiblePixels"] >= 32
        assert not report["objects"][0]["touchesFrame"]


def _stub(content: str) -> Record:
    return {
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
    }


@pytest.mark.parametrize(("budget", "expected"), [(1, 1), (2, 1), (3, 1), (5, 3), (8, 4)])
def test_reserve_review_and_keep_first_valid_format_when_later_json_is_truncated(
    budget: int, expected: int
) -> None:
    receipts: dict[str, bytes] = {}
    responses = iter([json.dumps(_proposal()), "{", "{", "{"])
    task = CreativeSession(
        "机位", lambda _: _stub(next(responses)), journal=receipts.__setitem__, budget=budget
    )
    project = _project()
    fitted = direct(task, project)
    assert task.calls == expected
    assert json.loads(receipts["camera-fit.json"])["attempt"] == 1
    check_shots(project, fitted)


def test_reject_stationary_shot_instead_of_fabricating_motion() -> None:
    proposal = _proposal()
    proposal["tracks"][0]["keys"] = [[0, 0, 0, 10], [71, 0, 0, 10]]
    task = CreativeSession("静止", lambda _: _stub(json.dumps(proposal)), budget=2)
    with pytest.raises(InvalidCandidate):
        direct(task, _project())
    assert task.calls == 1
