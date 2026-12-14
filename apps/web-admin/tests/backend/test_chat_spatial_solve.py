"""局部平移在斜向、多端、闭环、单件多支座上的复验，以及无解和受保护合同。"""

import json
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_joint_probe import Probe
from toolkits.studio_chat.craft_spatial_solve import fit_spatial
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _rotation


def _task(files: dict[str, bytes]) -> CreativeSession:
    def deny(_: Record) -> Record:
        raise AssertionError("数值求解不得调用模型")

    return CreativeSession("多件空间约束", deny, journal=files.__setitem__)


def _scene(
    objects: list[tuple[str, list[float], list[float]]], angles: list[float]
) -> tuple[Record, Record, Structure]:
    rotation = _rotation(angles)
    spec = dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 8], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#5577AA")],
        meshes=[dict(id="solid", type="box")],
        objects=[
            dict(
                id=name,
                position=(rotation @ p).tolist(),
                rotation=angles,
                mesh="solid",
                material="ink",
                scale=size,
            )
            for name, p, size in objects
        ],
    )
    root, _, size = objects[0]
    plan = dict(
        members=[
            dict(id=name, joint="free", tier="core" if name == root else "detail")
            for name, _, _ in objects
        ],
        joints=[],
    )
    target = (np.abs(rotation) @ size).tolist()
    targets = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=root,
                    axis=[1, 0, 0],
                    size=target,
                    kind="long" if max(target) > 2 * min(target) else "free",
                    sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
                    cavity="none",
                )
            ],
            branches=[],
            supports=[],
        )
    )
    return spec, plan, targets


def _elbow(size: float = 1) -> tuple[Record, Record, Structure]:
    spec, plan, targets = _scene(
        [
            ("hub", [0, 0, 0], [size] * 3),
            ("a", [-1.08 * size, 0, 0], [size] * 3),
            ("b", [0, -1.06 * size, 0], [size] * 3),
            ("cap", [0.6 * size, 0, 0], [0.2 * size] * 3),
        ],
        [25, -18, 34],
    )
    plan["members"][3].update(joint="touch", parent="hub")
    plan["joints"] = [dict(child="hub", parent=key, end="body") for key in ("a", "b")]
    return spec, plan, targets


_PINS = frozenset({"a", "b"})


@pytest.mark.parametrize("size", [0.1, 1.0, 10.0])
def test_two_slanted_contacts_keep_pins_and_attached_parts(size: float) -> None:
    s, p, t = _elbow(size)
    original = deepcopy((s, p, t))
    files: dict[str, bytes] = {}
    task = _task(files)
    result = fit_spatial(task, s, p, t, locked=_PINS)
    report = json.loads(files["spatial-fit.json"])
    assert report["adopted"], report
    assert result is not s and original == (s, p, t)
    assert result["objects"][1:3] == s["objects"][1:3] and task.calls == 0
    assert result["meshes"] == s["meshes"]
    step = _rotation([25, -18, 34]) @ [-0.08 * size, -0.06 * size, 0]
    for i in (0, 3):
        obj, prior = result["objects"][i], s["objects"][i]
        assert obj["position"] == pytest.approx(prior["position"] + step, abs=1e-5 * size)
        assert {**obj, "position": prior["position"]} == prior
    assert all(r["satisfied"] for r in measure_core(result, p, t)["joints"]["contacts"])
    assert fit_spatial(task, result, p, t, locked=_PINS) is result


def test_closed_loop_solved_simultaneously_with_redundant_row() -> None:
    s, p, t = _scene(
        [
            ("base", [0, -1.23, 0], [1.5, 0.3, 0.5]),
            ("x", [-0.8, 0, 0], [0.3, 2, 0.5]),
            ("y", [0.8, 0, 0], [0.3, 2, 0.5]),
            ("top", [0, 1.23, 0], [1.5, 0.3, 0.5]),
        ],
        [13, -19, 32],
    )
    p["joints"] = [
        dict(child=member, parent=parent, end=end)
        for member in ("x", "y")
        for parent, end in (("base", "start"), ("top", "end"))
    ]
    files: dict[str, bytes] = {}
    result = fit_spatial(_task(files), s, p, t)
    report = json.loads(files["spatial-fit.json"])
    assert report["adopted"] and report["fixed"] == ["base"], report
    assert not report["partial"] and len(report["verified"]) == 4
    assert result["objects"][0] == s["objects"][0]
    check = measure_core(result, p, t)
    assert len(check["joints"]["contacts"]) == 4
    assert max(row["relative"] for row in check["joints"]["contacts"]) < 1e-5
    p["joints"].reverse()
    assert fit_spatial(_task({}), s, p, t) == result


def test_curved_contact_relinearizes_after_sliding() -> None:
    s, p, t = _elbow()
    s["objects"].pop()
    p["members"].pop()
    s["meshes"][0].update(type="sphere", segments=12)
    files: dict[str, bytes] = {}
    result = fit_spatial(_task(files), s, p, t, locked=_PINS)
    report = json.loads(files["spatial-fit.json"])
    assert report["adopted"], report
    residuals = report["groups"][0]["residuals"]
    assert len(residuals) >= 3 and residuals[-1] < 1e-5
    assert all(new < old for old, new in zip(residuals[:-1], residuals[1:], strict=True))
    measured = measure_core(result, p, t)
    assert max(r["relative"] for r in measured["joints"]["contacts"]) < 1e-5


def test_unreachable_component_remains_in_report_without_blocking_another() -> None:
    s, p, t = _elbow()
    for name, x in (("outer", -5), ("far", -8)):
        s["objects"].append({**s["objects"][0], "id": name, "position": [x, 0, 0]})
        p["members"].append(dict(id=name, joint="free", tier="detail"))
    p["joints"].append(dict(child="outer", parent="far", end="body"))
    files: dict[str, bytes] = {}
    result = fit_spatial(_task(files), s, p, t, locked=_PINS)
    report = json.loads(files["spatial-fit.json"])
    assert report["adopted"], report
    assert result["objects"][-2:] == s["objects"][-2:]
    assert report["partial"] and any(g.get("reason") for g in report["groups"])
    contacts = measure_core(result, p, t)["joints"]["contacts"]
    assert [r["child"] for r in contacts if not r["satisfied"]] == ["outer"]


def test_declared_multiple_bearings_require_real_lower_faces() -> None:
    s, p, t = _scene(
        [
            ("top", [0, 1, 0], [2, 0.4, 0.5]),
            ("l", [-0.7, 0, 0], [0.3, 1.5, 0.4]),
            ("r", [0.7, 0, 0], [0.3, 1.4, 0.4]),
        ],
        [0, 0, 0],
    )
    t = Structure.model_validate(
        {**t.model_dump(), "supports": [dict(load="top", bases=["l", "r"])]}
    )
    files: dict[str, bytes] = {}
    assert measure_core(s, p, t)["load"]["issues"]
    trial = fit_spatial(_task(files), s, p, t)
    assert not measure_core(trial, p, t)["load"]["issues"], json.loads(files["spatial-fit.json"])
    assert trial["objects"][0] == s["objects"][0]


def test_side_attachment_cannot_be_adopted_as_gravity_support() -> None:
    s, p, t = _scene(
        [
            ("top", [0, 0, 0], [1, 1, 1]),
            ("l", [-1.1, 0, 0], [1, 1, 1]),
            ("r", [1.1, 0, 0], [1, 1, 1]),
        ],
        [0, 0, 0],
    )
    t = Structure.model_validate(
        {**t.model_dump(), "supports": [dict(load="top", bases=["l", "r"])]}
    )
    files: dict[str, bytes] = {}
    assert fit_spatial(_task(files), s, p, t) is s
    assert not json.loads(files["spatial-fit.json"])["adopted"]


@pytest.mark.parametrize(
    "mode",
    ["inconsistent", "far", "blocked", "wrong_end", "motion", "seam", "insert", "fused", "pins"],
)
def test_no_spurious_solution_or_unintended_collision(mode: str) -> None:
    s, p, t = _elbow()
    rot = _rotation([25, -18, 34])
    if mode == "inconsistent":
        s["objects"].pop()
        p["members"].pop()
        s["objects"][2]["position"] = (rot @ [1.1, 0, 0]).tolist()
    elif mode == "far":
        s["objects"][2]["position"] = (rot @ [0, -2, 0]).tolist()
    elif mode == "blocked":
        # 小障碍在未声明的接触路径内。不得穿透后再用两端距离通过验收。
        s["objects"].append(
            {
                **s["objects"][0],
                "id": "stop",
                "scale": [0.01] * 3,
                "position": (rot @ [-0.54, 0, 0]).tolist(),
            }
        )
    elif mode == "wrong_end":
        p["joints"][0]["end"] = "end"
    elif mode == "motion":
        s["motions"] = [{}]
    elif mode == "seam":
        s["seams"] = [{}]
    elif mode == "insert":
        p["members"][-1].update(joint="insert", parent="hub")
    elif mode == "fused":
        t = Structure.model_validate(
            {
                **t.model_dump(),
                "branches": [
                    dict(root="hub", arms=["a", "b"], count=2, sharedRoot=True, fused=True)
                ],
            }
        )
    original = deepcopy((s, p, t))
    files: dict[str, bytes] = {}
    pins = _PINS | {"hub"} if mode == "pins" else _PINS
    trial = fit_spatial(_task(files), s, p, t, locked=pins)
    assert trial is s and original == (s, p, t)
    if mode == "blocked":
        assert "stop" in json.loads(files["spatial-fit.json"])["reason"]


def test_plain_touch_tree_alias_uses_frozen_instance_not_design_name() -> None:
    s, p, t = _scene(
        [
            ("root", [0, 0, 0], [1, 1, 1]),
            ("tip", [1.1, 0, 0], [1, 1, 1]),
            ("tip2", [2.17, 0, 0], [1, 1, 1]),
        ],
        [0, 0, 0],
    )
    p["members"][1].update(id="body", joint="touch", parent="root")
    p["members"][2].update(joint="touch", parent="body")
    p["identity"] = [
        dict(id="root", status="direct", instances=["root"]),
        dict(id="body", status="alias", instances=["tip"]),
        dict(id="tip2", status="direct", instances=["tip2"]),
    ]
    probe = Probe(fit_spatial(_task({}), s, p, t))
    assert probe.items["tip"].position == pytest.approx([1, 0, 0])
    assert probe.items["tip2"].position == pytest.approx([2, 0, 0])
