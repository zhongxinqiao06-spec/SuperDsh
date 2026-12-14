"""动作越界仅用合成装配和固定响应复核，不访问实际模型配置。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_motion import choreograph
from toolkits.studio_chat.creative_session import CreativeSession, InvalidCandidate, Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_geometry import prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="摇台",
            concept="缓慢转动的结构",
            rect=[0, 0, 1200, 700],
            silhouette="横梁和立柱",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=490,
            fov=60,
            sky="#112233",
            horizon="#223344",
            fog="#334455",
            extinction=0.01,
            ambient=0.3,
            sun={"direction": [1, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#112233",
            wave=0,
            reflection=0,
        )
    )


def _hero(width: float, x: float) -> Record:
    return {
        "width": 192,
        "height": 112,
        "samples": 1,
        "camera": {"eye": [0, 2, 10], "target": [0, 2, 0], "fov": 60},
        "materials": [{"id": "mat", "color": "#77aaff"}],
        "meshes": [{"id": "block", "type": "box"}],
        "objects": [
            dict(id="bed", material="mat", mesh="block", position=[x, 1, 0], scale=[width, 2, 1])
        ],
        "arrays": [
            dict(
                id="studs",
                material="mat",
                mesh="block",
                position=[x - 2, 2.5, -0.25],
                scale=[0.3, 1, 0.3],
                count=3,
                step=[2, 0, 0],
                rows=2,
                rowStep=[0, 0, 0.5],
            )
        ],
    }


def _session(log: Record, angle: float = 3.0) -> CreativeSession:
    proposal = dict(
        spine="+x",
        direction=[0, 1, 0],
        period=3.0,
        phase=0,
        angle=angle,
        travel=[0, 0, 0],
        sway=[0, 0, 0],
        cycles=0,
        ramp=0,
    )

    def respond(_: dict[str, object]) -> Record:
        message = {"content": json.dumps(proposal)}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": message}],
        }

    def save(label: str, value: bytes) -> None:
        log[label] = json.loads(value)

    return CreativeSession("合成动作", respond, journal=save)


@pytest.mark.parametrize(("width", "x", "shrink"), [(17.0, 1.5, False), (21.0, 0.0, True)])
def test_clip_recovery_preserves_camera_floor_and_array_transform(
    width: float, x: float, shrink: bool
) -> None:
    log: Record = {}
    task = _session(log)
    hero = _hero(width, x)
    original = deepcopy(hero)
    result = choreograph(task, _lens(), hero)
    assert hero == original and task.calls == 4
    audit = log["gesture-recovery.json"]
    assert audit["outOfFrame"] == 4 and not audit["rejected"]
    assert audit["cameraBefore"] == audit["cameraAfter"] == hero["camera"] == result["camera"]
    assert audit["gesture"]["angle"] == result["motions"][0]["angle"] == 3
    assert (audit["scale"] < 1) is shrink
    assert audit["translation"][1] == 0 and log["deformation.json"]["passed"]
    before = prepare_rest(hero)[1].triangles
    after = prepare_rest(result)[1].triangles
    anchor = np.array(audit["pivot"])
    expected = (before - anchor) * audit["scale"] + anchor + audit["translation"]
    np.testing.assert_allclose(after, expected, atol=2e-6)
    assert after[:, :, 1].min() == pytest.approx(before[:, :, 1].min(), abs=1e-6)
    for seconds in audit["samples"]:
        report: Record = scene_report({**result, "time": seconds})
        assert report["visibleObjects"]
        assert not any(item["touchesFrame"] for item in report["objects"])


def test_first_valid_gesture_uses_original_assembly() -> None:
    log: Record = {}
    task = _session(log)
    hero = _hero(12.0, 0)
    result = choreograph(task, _lens(), hero)
    assert task.calls == 1 and "gesture-recovery.json" not in log
    assert {k: v for k, v in result.items() if k != "motions"} == hero


@pytest.mark.parametrize("angle", [0.0, 52.0])
def test_invalid_or_stationary_gesture_never_recovered(angle: float) -> None:
    log: Record = {}
    task = _session(log, angle)
    with pytest.raises(InvalidCandidate):
        choreograph(task, _lens(), _hero(21.0, 0.0))
    assert "gesture-recovery.json" not in log and "deformation.json" not in log


def test_too_large_subject_rejects_instead_of_hiding_parts() -> None:
    log: Record = {}
    task = _session(log)
    with pytest.raises(InvalidCandidate):
        choreograph(task, _lens(), _hero(60.0, 0.0))
    assert len(log["gesture-recovery.json"]["rejected"]) == 4
    assert "deformation.json" not in log
