"""无模型调用，按真实蒙皮、LOD 顶点与支撑域交叉验证双侧捏合约束。"""

import json
from pathlib import Path

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_pose import Pose, SidePose, pose_body, pose_frames, pose_probe
from toolkits.studio_chat.humanmake_reach import solve_contacts


@pytest.fixture(scope="module")
def rig() -> Record:
    path = Path(__file__).resolve().parents[2] / "backend/toolkits/studio_chat/assets/humanmake.npz"
    with np.load(path, allow_pickle=False) as data:
        return dict(data)


@pytest.mark.parametrize("side", ["L", "R"])
def test_grip_on_rendered_surface(rig: Record, side: str) -> None:
    sign = 1 if side == "L" else -1
    contact = {"hand.L": "foot." + side, "hand.R": "foot." + side}
    grips = {
        hand: [2.1 * sign + x, -6.82, 1.58] for hand, x in zip(contact, (0.72, -0.72), strict=True)
    }
    straight = SidePose(knee=12, hip=-6, forward=38, elbow=18, palm=80, wrist=15, spread=6)
    bent = SidePose(knee=78, hip=18, forward=42, elbow=20, palm=82, wrist=12, spread=4)
    p = Pose(
        bend=40,
        turn=-30 * sign,
        left=straight if sign > 0 else bent,
        right=bent if sign > 0 else straight,
    )
    original = p.model_dump()
    q, log = solve_contacts(rig, p, contact, grips=grips)
    assert p.model_dump() == original and log["adopted"] and log["iterations"] <= 56
    assert log["support"]["supportOverflowCm"] <= 2
    assert log["support"]["soleGapCm"] < 2
    assert log["support"]["kneeSeparationCm"] > 10
    assert log["support"]["supportTiltDeg"] < 12
    assert q.left.pinch == q.right.pinch == 1
    json.dumps(log, allow_nan=False)
    frames = pose_frames(rig, q)
    vertices, j = pose_body(rig["vertices"], rig, q)
    visible = vertices[np.unique(rig["lod"])]
    for h, target in contact.items():
        suffix = h[-2:]
        frame = frames[target]
        expected = frame[:3, :3] @ grips[h] + frame[:3, 3]
        a, b = (np.asarray(j[k + suffix]) for k in ("thumbTip", "indexTip"))
        for point in (a, b):
            assert np.linalg.norm(visible - point, axis=1).min() < 1e-7
        gap = 10 * np.linalg.norm(a - b)
        assert 0.1 < gap < 0.8 and gap == pytest.approx(log["grips"][h]["gapCm"])
        error = 10 * np.linalg.norm((a + b) / 2 - expected)
        assert error < 3 and error == pytest.approx(log["afterCm"][h])
    probe = pose_probe(rig)(q)
    for key in ("wrist.L", "foot.R", "upperarm01.R", "head"):
        assert probe[key] == pytest.approx(frames[key])


def test_grip_rejects_missing_or_unreachable_points(rig: Record) -> None:
    p = Pose()
    with pytest.raises(ValueError):
        solve_contacts(rig, p, {}, grips={"hand.L": [1.0, 2.0, 3.0]})
    with pytest.raises(ValueError):
        solve_contacts(rig, p, {"hand.L": "foot.R"}, grips={"hand.L": [0.0, float("nan"), 0.0]})
    q, log = solve_contacts(rig, p, {"hand.L": "foot.R"}, grips={"hand.L": [70.0, 0.0, 0.0]})
    assert not log["adopted"] and q is p
    assert log["beforeCm"] == log["afterCm"]
