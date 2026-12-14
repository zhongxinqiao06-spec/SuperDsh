"""共根返修只改善有明确声明且近端贴根的分枝，保留已满足的其他接点。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_junction_fit import fit_junctions
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _session(files: dict[str, bytes]) -> CreativeSession:
    def deny(_: Record) -> Record:
        raise AssertionError("几何试算不得调用模型")

    return CreativeSession("合成同根示例", deny, journal=files.__setitem__)


def _fixture() -> tuple[Record, Record, Structure]:
    def obj(name: str, p: list[float], scale: list[float]) -> Record:
        return dict(id=name, position=p, mesh="solid", material="ink", scale=scale)

    spec = dict(
        width=240,
        height=140,
        camera=dict(eye=[0, 1, 8], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#5577AA")],
        meshes=[dict(id="solid", type="box")],
        objects=[
            obj("root", [0, 0, 0], [0.5, 0.5, 0.5]),
            obj("left", [-1.08, 0.25, 0], [2, 0.12, 0.12]),
            obj("right", [1.08, 0.25, 0], [2, 0.12, 0.12]),
        ],
    )
    plan = dict(
        members=[
            dict(id="root", joint="free", tier="core"),
            *(
                dict(id=name, parent="root", joint="touch", tier="detail")
                for name in ("left", "right")
            ),
        ],
        joints=[],
    )
    targets = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id="root",
                    axis=[1, 0, 0],
                    size=[0.5] * 3,
                    kind="free",
                    sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
                    cavity="none",
                )
            ],
            branches=[dict(root="root", arms=["left", "right"], count=2, sharedRoot=True)],
            supports=[],
        )
    )
    return spec, plan, targets


def test_projection_preserves_original_geometry_and_requires_real_remeasurement() -> None:
    s, p, t = _fixture()
    prior = deepcopy((s, p, t))
    files: dict[str, bytes] = {}
    task = _session(files)
    trial = fit_junctions(task, s, p, t)
    assert trial is not s and prior == (s, p, t)
    assert trial["meshes"] == s["meshes"] and trial["objects"][0] == s["objects"][0]
    assert not task.calls
    row = json.loads(files["junction-fit.json"])
    assert row["adopted"] and row["changes"][0]["point"] == pytest.approx([0, 0.25, 0])
    witness = measure_core(trial, p, t)["load"]["branches"][0]["junction"]
    assert witness["verified"] and witness["rootSurfaceGap"] < 1e-5
    assert fit_junctions(task, trial, p, t) is trial


@pytest.mark.parametrize("mode", ["legacy", "missing", "far", "seam", "motion", "wrong_axis"])
def test_unsafe_or_ambiguous_assembly_is_unchanged(mode: str) -> None:
    s, p, t = _fixture()
    if mode == "legacy":
        t.branches[0].sharedRoot = False
    elif mode == "missing":
        s["objects"].pop()
    elif mode == "far":
        s["objects"][0]["scale"] = [2, 0.5, 0.5]
        s["objects"][1]["position"][0] = -1.9
        s["objects"][2]["position"][0] = 1.9
    elif mode == "motion":
        s["motions"] = [{}]
    elif mode == "seam":
        s["seams"] = [{}]
    else:
        t.branches[0].opposedAxis = "z"
    prior = deepcopy(s)
    assert fit_junctions(_session({}), s, p, t) is s and s == prior


@pytest.mark.parametrize("explicit", [False, True])
def test_existing_outer_connection_cannot_be_lost(explicit: bool) -> None:
    s, p, t = _fixture()
    s["objects"].append(
        dict(id="cap", position=[2.18, 0.25, 0], mesh="solid", material="ink", scale=[0.2] * 3)
    )
    if explicit:
        p["members"].append(dict(id="cap", joint="free", tier="detail"))
        p["joints"].append(dict(child="right", parent="cap", end="end"))
    else:
        p["members"].append(dict(id="cap", parent="right", joint="touch", tier="detail"))
    files: dict[str, bytes] = {}
    assert fit_junctions(_session(files), s, p, t) is s
    assert not json.loads(files["junction-fit.json"])["adopted"]
