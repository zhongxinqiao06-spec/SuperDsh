"""HumanMake 成人姿态合同、稀疏蒙皮、关节方向和局部变形保护。"""

from pathlib import Path
from typing import Literal, TypedDict

import numpy as np
import pytest
from numpy.typing import NDArray

from toolkits.studio_chat.humanmake_pose import Pose, SidePose, pose_body, pose_frames

type _Array = NDArray[np.float64]


class _Bundle(TypedDict):
    vertices: _Array
    faces: NDArray[np.int32]
    names: NDArray[np.str_]
    parents: NDArray[np.int32]
    bone_heads: _Array
    bone_tails: _Array
    ids: NDArray[np.int32]
    weights: _Array


@pytest.fixture(scope="module")
def rig() -> _Bundle:
    path = Path(__file__).resolve().parents[2] / "backend/toolkits/studio_chat/assets/humanmake.npz"
    with np.load(path, allow_pickle=False) as data:
        result = _Bundle(
            vertices=data["vertices"].astype(float),
            faces=data["faces"],
            names=data["names"],
            parents=data["parents"],
            bone_heads=data["bone_heads"].astype(float),
            bone_tails=data["bone_tails"].astype(float),
            ids=data["ids"],
            weights=data["weights"].astype(float),
        )
    for value in result.values():
        assert isinstance(value, np.ndarray)
        value.setflags(write=False)
    return result


@pytest.mark.parametrize(
    "raw",
    [
        {"left": {"forward": 161}},
        {"right": {"elbow": -1}},
        {"left": {"swivel": 151}},
        {"right": {"knee": 160}},
        {"left": {"palm": "30"}},
        {"left": {"raiseSide": float("nan")}},
        {"bend": 91},
        {"nod": -51},
        {"look": 200},
        {"turn": float("inf")},
        {"right": {"arm": "pose"}},
        {"left": {"gesture": "named"}},
        {"lean": False},
    ],
)
def test_pose_requires_bounded_numbers(raw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Pose.model_validate(raw)


def _joint_angle(j: dict[str, list[float]], keys: list[str]) -> float:
    a, b, c = [np.array(j[k]) for k in keys]
    return float(
        np.degrees(
            np.arccos(
                np.clip((b - a) @ (c - b) / (np.linalg.norm(b - a) * np.linalg.norm(c - b)), -1, 1)
            )
        )
    )


def test_pose_neutral_arms_down_bilateral_mirror(rig: _Bundle) -> None:
    original = rig["vertices"]
    posed, j = pose_body(original, rig, Pose())
    assert posed.shape == original.shape and np.isfinite(posed).all()
    assert not np.shares_memory(posed, original)
    for key in ("shoulder", "elbow", "wrist", "hand", "hip", "knee", "ankle", "eye"):
        assert np.array(j[key + ".R"]) == pytest.approx(
            np.array(j[key + ".L"]) * [-1, 1, 1], abs=1e-5
        )
    assert j["shoulder.L"][1] > j["elbow.L"][1] > j["wrist.L"][1] > j["hand.L"][1]
    assert j["crown"][1] > j["eye.L"][1] > j["chin"][1] > j["shoulder.L"][1]
    assert j["hip.L"][1] > j["knee.L"][1] > j["ankle.L"][1]
    assert max(abs(posed[:, 0])) < max(abs(original[:, 0]))
    assert np.allclose(posed, pose_body(original, rig, Pose())[0])


def test_rotation_bend_and_hand_clearance(rig: _Bundle) -> None:
    _, j = pose_body(
        rig["vertices"], rig, Pose(left=SidePose(raiseSide=65, elbow=100, swivel=-90, palm=20))
    )
    assert j["hand.L"][1] > j["eye.L"][1] and j["hand.L"][0] > j["shoulder.L"][0]
    assert j["hand.R"][1] < j["elbow.R"][1]
    assert _joint_angle(j, ["shoulder.L", "elbow.L", "wrist.L"]) == pytest.approx(100, abs=0.01)
    _, legs = pose_body(rig["vertices"], rig, Pose(right=SidePose(hip=70, knee=90, ankle=20)))
    assert legs["knee.R"][2] > legs["hip.R"][2]
    assert _joint_angle(legs, ["hip.R", "knee.R", "ankle.R"]) == pytest.approx(90, abs=0.01)


def test_neck_follows_chest_and_feet_stay_fixed(rig: _Bundle) -> None:
    _, a = pose_body(rig["vertices"], rig, Pose())
    _, b = pose_body(rig["vertices"], rig, Pose(bend=60, lean=10, look=20))
    assert b["head"][2] > a["head"][2] and b["head"][1] < a["head"][1]
    for key in ("foot.L", "foot.R", "knee.L", "root"):
        assert a[key] == pytest.approx(b[key])
    _, c = pose_body(rig["vertices"], rig, Pose(look=40))
    assert c["eye.L"][0] > a["eye.L"][0]


def test_world_frames_hold_bone_lengths_and_shared_joints(rig: _Bundle) -> None:
    pose = Pose(
        left=SidePose(raiseSide=88, palm=-62, wrist=25),
        right=SidePose(hip=60, knee=65),
        turn=45,
        look=45,
    )
    frames = pose_frames(rig, pose)
    _, j = pose_body(rig["vertices"], rig, pose)
    for i, name in enumerate(rig["names"]):
        matrix = frames[name]
        rotation = matrix[:3, :3]
        assert np.linalg.det(rotation) == pytest.approx(1, abs=1e-9)
        assert rotation.T @ rotation == pytest.approx(np.eye(3), abs=1e-9)
        head = rig["bone_heads"][i]
        assert (matrix @ np.r_[head, 1.0])[:3] == pytest.approx(j[name], abs=1e-7)
        if i:
            parent = frames[rig["names"][rig["parents"][i]]]
            assert (parent @ np.r_[head, 1.0])[:3] == pytest.approx(j[name], abs=1e-7)


def _edge_length(v: _Array, edges: NDArray[np.int32]) -> _Array:
    return np.linalg.norm(v[edges[:, 0]] - v[edges[:, 1]], axis=1)


def test_skin_respects_rigid_points_and_limits_stretch(rig: _Bundle) -> None:
    pose = Pose(left=SidePose(raiseSide=65, elbow=100, swivel=-90))
    vertices = rig["vertices"]
    raw, j = pose_body(vertices, {k: v for k, v in rig.items() if k != "faces"}, pose)
    limited, other = pose_body(vertices, rig, pose)
    edges = rig["faces"][:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    rest = _edge_length(vertices, edges)
    assert (_edge_length(limited, edges) / rest).max() < (_edge_length(raw, edges) / rest).max()
    assert j == other
    rigid = rig["weights"].max(axis=1) == 1
    assert np.any(rigid)
    assert np.array_equal(limited[rigid], raw[rigid])
    frames = np.stack(list(pose_frames(rig, pose).values()))
    dominant = rig["ids"][rigid, rig["weights"][rigid].argmax(axis=1)]
    explicit = (
        np.einsum("nij,nj->ni", frames[dominant, :3, :3], vertices[rigid]) + frames[dominant, :3, 3]
    )
    assert np.allclose(raw[rigid], explicit, atol=1e-7)
    tri = rig["faces"]

    def normal(v: _Array) -> _Array:
        return np.cross(v[tri[:, 1]] - v[tri[:, 0]], v[tri[:, 2]] - v[tri[:, 0]])

    assert np.all((normal(raw) * normal(limited)).sum(axis=1) >= 0)


@pytest.mark.parametrize("bad", ["parents", "names", "ids", "weights", "bone_heads", "faces"])
def test_invalid_skeleton_or_weight_data_is_rejected(
    rig: _Bundle, bad: Literal["parents", "names", "ids", "weights", "bone_heads", "faces"]
) -> None:
    corrupt = rig[bad].copy()
    if bad == "parents":
        corrupt[1] = 1
    elif bad == "names":
        corrupt[0] = corrupt[1]
    elif bad in ("ids", "faces"):
        corrupt[0, 0] = 100000
    elif bad == "weights":
        corrupt[0] = 0
    else:
        corrupt[0] = float("nan")
    with pytest.raises(ValueError):
        pose_body(rig["vertices"], {**rig, bad: corrupt}, Pose())
