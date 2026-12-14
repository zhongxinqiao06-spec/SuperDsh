"""合成传输只测调用和数据边界，不加载运行配置或联网。"""

import json
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image

from toolkits.studio_chat.art_movie import Shots, audit_frames, check_shots, direct, fit_cameras
from toolkits.studio_chat.art_rows import SetPlan, rows
from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.autonomous import compose, create_experience
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha


def _response(result: Record) -> Record:
    return {
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
    }


def _image(color: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (60, 36), color).save(buffer, "PNG")
    return buffer.getvalue()


def _camera(x: float) -> Record:
    return {"eye": [x, 1, 9], "target": [0, 0, 0], "fov": 45}


def _world() -> Record:
    return {
        "ambient": 0.32,
        "background": "#263654",
        "horizon": "#8795ac",
        "light": {"direction": [-1, 2, 3], "shadows": False},
        "effects": {},
        "camera": _camera(0),
    }


def _draft() -> list[Record]:
    return [
        {"title": "无题", "world": _world(), "direction": "主体居中"},
        {"depth": 8, "rect": [430, 170, 770, 510], "silhouette": "球体"},
        {
            "materials": [{"id": "a", "color": "#774422"}],
            "pieces": [
                {
                    "id": "center",
                    "kind": "sphere",
                    "material": "a",
                    "at": [600, 350, 8],
                    "size": [220, 220, 220],
                }
            ],
        },
        {
            "materials": [{"id": "b", "color": "#447799"}],
            "pieces": [
                {
                    "id": "side",
                    "kind": "box",
                    "material": "b",
                    "at": [980, 360, 9],
                    "size": [90, 110, 50],
                }
            ],
        },
        {
            "pieces": [
                {
                    "id": "detail",
                    "kind": "box",
                    "material": "a",
                    "at": [200, 360, 9],
                    "size": [80, 100, 40],
                }
            ]
        },
        {"critique": "偏暗", "changes": [{"target": "scene", "set": {"ambient": 0.64}}]},
        {"choice": "A", "reason": "层次更清楚", "passed": True, "remaining": []},
    ]


def _shots() -> Record:
    return {
        "main": "主景",
        "views": [{"name": "左", "camera": _camera(-2)}, {"name": "右", "camera": _camera(2)}],
        "tracks": [
            {
                "target": "camera",
                "property": "eye",
                "keys": [[0, 0, 1, 9], [59, 1, 1, 9]],
                "easing": "spline",
            }
        ],
    }


@pytest.mark.parametrize("ref", [None, _image("#ff9966")])
def test_compose_inspects_pixels_and_keeps_auditable_versions(ref: bytes | None) -> None:
    inputs = _draft() + [_shots()]
    log: dict[str, bytes] = {}
    images = []

    def send(request: Record) -> Record:
        assert request["model"] == "deepseek-flash"
        content = request["messages"][1]["content"]
        images.append(
            sum(p["type"] == "image_url" for p in content) if isinstance(content, list) else 0
        )
        return _response(inputs.pop(0))

    task = CreativeSession("球形展台", send, ref, log.__setitem__)
    project = compose(task)
    direct(task, project)
    extra = int(ref is not None)
    assert images == [n + extra for n in [0, 0, 0, 1, 1, 1, 2, 1]]
    assert project["history"][0]["selectedSpec"] == sha(encode(project["spec"]))
    assert project["history"][0]["selectedImage"] == min(
        sha(log["draft.png"]), sha(log["candidate-1.png"])
    )
    assert "data:image" not in log["review-1-1.json"].decode()
    assert not inputs


def test_identity_and_budget_apply_before_another_call() -> None:
    calls = []

    def send(request: Record) -> Record:
        calls.append(request)
        return {"model": "other"}

    task = CreativeSession("test", send, budget=1)
    with pytest.raises(ValueError, match="模型"):
        compose(task)
    with pytest.raises(ValueError, match="上限"):
        compose(task)
    assert len(calls) == 1


def test_model_invalid_output_is_bounded() -> None:
    task = CreativeSession("test", lambda req: _response({"payload": "bad"}))
    with pytest.raises(ValueError, match="四次"):
        compose(task)
    assert task.calls == 4


def test_sample_review_requires_matching_frame_ids_and_respects_budget() -> None:
    frames = [
        (i, _image(color)) for i, color in zip((0, 36, 71), ("red", "blue", "gold"), strict=True)
    ]
    log: dict[str, bytes] = {}
    attempts: list[Record] = []

    def send(request: Record) -> Record:
        attempts.append(request)
        evidence = request["messages"][1]["content"]
        assert sum(c["type"] == "image_url" for c in evidence) == 3
        return _response(
            {
                "observations": ["三帧颜色不同"],
                "blocking": True,
                "remaining": [["37" if len(attempts) == 1 else "36", "主体被遮挡"]],
            }
        )

    task = CreativeSession("灯光展", send, journal=log.__setitem__, budget=5)
    review = audit_frames(task, frames)
    assert review["reviewed"] and review["blocking"] and task.calls == 2
    assert "film-audit-1-invalid.json" in log
    assert not audit_frames(task, frames)["reviewed"]
    assert task.calls == 2
    with pytest.raises(ValueError, match="首中末"):
        audit_frames(task, frames[::-1])


def test_fit_cameras_keeps_original_director_proposal_and_recovers_occlusion() -> None:
    inputs = _draft()
    project = compose(CreativeSession("球体", lambda req: _response(inputs.pop(0))))
    proposal = _shots()
    proposal["views"][0]["camera"]["target"] = [18, 0, 0]
    original = Shots.model_validate(proposal)
    prior = original.model_dump()
    with pytest.raises(ValueError):
        check_shots(project, original)
    fitted, factor = fit_cameras(project, original)
    assert original.model_dump() == prior and 0 < factor < 1
    check_shots(project, fitted)


def test_review_keeps_numeric_indices_and_global_notes_without_reasking() -> None:
    raw = {
        "observations": ["主体完整"],
        "remaining": [[36, "偏暗"], ["全局", "缺少环境光"]],
        "blocking": False,
    }
    task = CreativeSession("展台", lambda request: _response(raw), budget=4)
    review = audit_frames(task, [(i, _image("#ee6622")) for i in (0, 36, 71)])
    assert task.calls == 1 and review["remaining"] == raw["remaining"]


def _project() -> Record:
    return {
        "locked": ["object:hero"],
        "spec": {
            **_world(),
            "width": 192,
            "height": 112,
            "materials": [{"id": "gold", "color": "#FF9922"}],
            "meshes": [{"id": "m0", "type": "box"}],
            "objects": [{"id": "hero", "mesh": "m0", "material": "gold", "position": [0, 0, 0]}],
        },
    }


@pytest.mark.parametrize("kind", ["column", "slab", "arcade", "rail", "block", "crag"])
def test_scatter_preserves_seed_and_does_not_mutate_source(kind: str) -> None:
    spec = _project()["spec"]
    frozen = deepcopy(spec)
    row = {
        "kind": kind,
        "start": [0, 440, 12],
        "end": [350, 450, 14],
        "count": 4,
        "size": [50, 150, 40],
        "material": "stone",
        "variation": 0.3,
    }
    plan = SetPlan.model_validate(
        {"rows": [row], "materials": [{"id": "stone", "color": "#654321"}], "seed": 5}
    )
    built = rows(spec, plan)
    assert len(built["objects"]) >= 4
    assert built == rows(spec, plan)
    assert spec == frozen


def test_camera_visibility_and_motion_guard() -> None:
    shots = Shots.model_validate(_shots())
    project = _project()
    check_shots(project, shots)
    shots.views[0].camera.target = [300, 0, 1]
    with pytest.raises(ValueError, match="遮挡"):
        check_shots(project, shots)
    shots.tracks[0].keys[-1] = [59, 0, 1, 9]
    with pytest.raises(ValueError, match="实际移动"):
        check_shots(project, shots)


def test_style_distance_is_not_a_semantic_verdict() -> None:
    first, second = _image("#553377"), _image("#991122")
    assert reference_distance(first, first)["total"] == 0
    assert reference_distance(first, second)["total"] > 0


def test_experience_requires_output_before_billing() -> None:
    task = CreativeSession("test", lambda req: pytest.fail("未配置输出不能发起请求"))
    with pytest.raises(ValueError, match="私有输出"):
        create_experience(task)
    with pytest.raises(ValueError, match="标识"):
        task.ask("../external", "", {}, lambda row: None)
    assert task.calls == 0


def test_rebuild_rejects_huge_optional_decoration_and_keeps_originals() -> None:
    inputs = _draft()
    inputs[-1].update(passed=False, remaining=["层次不足"])
    inputs.extend(
        [
            inputs[2],
            {
                "materials": [{"id": "stone", "color": "#999999"}],
                "rows": [
                    {
                        "kind": "block",
                        "material": "stone",
                        "start": [100, 520, 10],
                        "end": [300, 520, 15],
                        "size": [100, 260, 60],
                        "count": 4,
                    }
                ],
                "seed": 0,
            },
            {
                "pieces": [
                    {
                        "kind": "box",
                        "id": "hide",
                        "at": [600, 350, 5],
                        "size": [600, 600, 5],
                        "material": "stone",
                    }
                ]
            },
            {
                "choice": "B",
                "reason": "第二张主体更明确",
                "passed": False,
                "remaining": ["进一步检查"],
            },
        ]
    )
    archive: dict[str, bytes] = {}
    task = CreativeSession(
        "test", lambda req: _response(inputs.pop(0)), _image("#323232"), archive.__setitem__
    )
    result = compose(task, rounds=1)
    assert not inputs
    assert not result["artApproved"]
    assert len(result["history"]) == 2
    assert len(json.loads(archive["optional-parts.json"])["skipped"]) == 1
    assert "style-comparison.json" in archive
    assert "draft.png" in archive and "refined.png" in archive
