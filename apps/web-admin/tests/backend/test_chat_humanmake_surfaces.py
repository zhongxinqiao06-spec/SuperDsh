"""真实三角面上的捏合、站姿复验与服装运动，不访问用户配置或外网。"""

import numpy as np
import pytest
from pydantic import ValidationError

from toolkits.studio_chat.humanmake import HumanDesign, _data, studio
from toolkits.studio_chat.humanmake_director import _adjust, _Intent
from toolkits.studio_chat.humanmake_fabric import folds
from toolkits.studio_chat.humanmake_garment import dress
from toolkits.studio_chat.humanmake_pose import pose_body
from toolkits.studio_chat.workspace import encode


@pytest.mark.parametrize("side", ["L", "R"])
def test_both_tips_reach_emitted_strands_and_replay_unchanged(side: str) -> None:
    targets = {"hand.L": "foot." + side, "hand.R": "foot." + side}
    intent = _Intent.model_validate(
        dict(bend=True, raised=0, contacts=targets, stride=False, laces=True)
    )
    legs = [
        dict(hip=-6, knee=12, elbow=18, forward=38, palm=80),
        dict(hip=18, knee=78, elbow=20, forward=42, palm=82),
    ]
    if side == "R":
        legs.reverse()
    raw = dict(goal="bend", outfit="sport", pose=dict(bend=40, left=legs[0], right=legs[1]))
    design, log = _adjust(raw, intent)
    assert log["adopted"] and log["support"]["supportOverflowCm"] <= 2
    spec, proof = studio(design, 400, 480)
    assert proof["faces"] <= 18500 and len(encode(spec)) < 512 * 1024
    vertices = {
        k: np.concatenate(
            [np.array(m["vertices"]) for m in spec["meshes"] if m["id"].startswith("hm_" + k)]
        )
        for k in ("skin", "edge")
    }
    for h, g in proof["grips"].items():
        assert g["contact"] and g["foot"] == targets[h]
        for name in ("thumbTip", "indexTip"):
            pt = proof["joints"][name + "." + h[-1]]
            skin = vertices["skin"]
            tip = skin[np.argmin(np.linalg.norm(skin - pt, axis=1))]
            assert np.linalg.norm(tip - pt) < 0.001
            assert np.linalg.norm(vertices["edge"] - tip, axis=1).min() * 10 < 0.18
    replay, record = _adjust(design.model_dump(), intent)
    assert replay == design and record["iterations"] == 0
    assert encode(studio(replay, 400, 480)[0]) == encode(spec)


def test_garment_moves_without_moving_fingers_or_face() -> None:
    rig = _data()
    design = HumanDesign.model_validate(dict(pose=dict(bend=30, left=dict(elbow=75, knee=55))))
    dressed, _ = dress(rig, design)
    body, _ = pose_body(dressed, rig, design.pose)
    result = folds(rig, dressed, body, design)
    diff = np.linalg.norm(result - body, axis=1)
    assert np.count_nonzero(diff > 0.01) > 100
    names = rig["names"][rig["ids"][np.arange(len(body)), rig["weights"].argmax(axis=1)]]
    assert diff[np.char.startswith(names, "finger")].max() < 1e-6
    assert diff[rig["vertices"][:, 1] > 6.0].max() < 1e-6


def test_unreachable_grips_do_not_grow_arbitrary_laces() -> None:
    design = HumanDesign.model_validate(dict(grips={"hand.L": "foot.R"}))
    scene, record = studio(design, 300, 400)
    assert not record["grips"]["hand.L"]["contact"]
    assert scene["meshes"] == studio(HumanDesign(), 300, 400)[0]["meshes"]
    with pytest.raises(ValidationError):
        _Intent.model_validate(dict(raised=0, contacts={}, bend=True, stride=False, laces=True))
    with pytest.raises(ValidationError):
        HumanDesign.model_validate(dict(grips={"hand.L": "knee.R"}))
