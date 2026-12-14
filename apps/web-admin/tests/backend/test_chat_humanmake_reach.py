"""手掌世界目标、有限更新及失败回退的纯 CPU 校验。"""

import json
from pathlib import Path

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake_pose import Pose, SidePose, pose_frames
from toolkits.studio_chat.humanmake_reach import solve_contacts


@pytest.fixture(scope="module")
def rig() -> Record:
    root = Path(__file__).resolve().parents[2]
    with np.load(
        root / "backend/toolkits/studio_chat/assets/humanmake.npz", allow_pickle=False
    ) as data:
        return dict(data)


@pytest.mark.parametrize(
    "wrong",
    [{"hand.Q": "foot.L"}, {"hand.L": "unknown"}, {"cheek.L": "shoulder.R"}, {"hand.R": "foot"}],
)
def test_only_explicit_end_effectors(rig: Record, wrong: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        solve_contacts(rig, Pose(), wrong)


def test_no_contact_preserves_pose_and_far_target_fails_closed(rig: Record) -> None:
    p = Pose()
    assert solve_contacts(rig, p, {})[0] is p
    q, r = solve_contacts(rig, p, {"hand.L": "foot.L"})
    assert q is p and not r["adopted"] and r["afterCm"] == r["beforeCm"]
    assert r["iterations"] <= 18


@pytest.mark.parametrize("goal", ["knee.R", "shoulder.R"])
def test_upper_and_lower_reach(rig: Record, goal: str) -> None:
    p = Pose()
    q, r = solve_contacts(rig, p, {"hand.L": goal})
    assert r["adopted"] and r["afterCm"]["hand.L"] < 10
    assert q.right.elbow == p.right.elbow and q.look == p.look
    assert r["soleOrientationValid"]
    if goal == "shoulder.R":
        assert q.right == p.right


@pytest.mark.parametrize("side", ["L", "R"])
def test_bilateral_foot_alignment_and_evidence(rig: Record, side: str) -> None:
    bent = SidePose(hip=58, knee=77, elbow=24, forward=46)
    other = SidePose(hip=-10, knee=32, elbow=32, forward=40)
    p = Pose(bend=50, left=bent if side == "L" else other, right=bent if side == "R" else other)
    target = "foot." + side
    initial = p.model_dump()
    q, report = solve_contacts(rig, p, {"hand.L": target, "hand.R": target})
    assert p.model_dump() == initial and report["adopted"]
    assert max(report["afterCm"].values()) < 10 and report["soleOrientationValid"]
    json.dumps(report, allow_nan=False)
    frames = pose_frames(rig, q)
    h = dict(zip(rig["names"], rig["bone_heads"], strict=True))
    for arm, offset in (("L", 0.26), ("R", -0.26)):
        joint = "finger3-1." + arm
        actual = (frames[joint] @ np.r_[h[joint].astype(float), 1])[:3]
        desired = (frames[target] @ np.r_[h[target] + [offset, 0.08, 0.95], 1])[:3]
        assert report["afterCm"]["hand." + arm] == pytest.approx(
            10 * np.linalg.norm(actual - desired)
        )
