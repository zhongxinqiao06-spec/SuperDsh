"""合成几何的端面接合测试，覆盖控制点方向、精度、预算和共享网格。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_bridge import bridge_end
from toolkits.studio_chat.scene_contacts import joint_gaps


def _source(kind: str = "tube", reverse: bool = False, caps: bool = True) -> Record:
    step = -1 if reverse else 1
    mesh: Record = {"id": "route", "type": "tube" if kind == "tube" else "loft", "caps": caps}
    if kind == "tube":
        mesh.update(path=[[0, 0, 0], [0.9, 0.08, 0], [2, 0, 0]][::step], radius=0.08)
    else:
        r = 0 if kind == "tip" else 0.08
        mesh.update(
            sections=[[0, 0, 0, r, r], [0.9, 0.08, 0, 0.08, 0.12], [2, 0, 0, 0.1, 0.1]][::step],
            roundStart=kind == "round" and not reverse,
            roundEnd=kind == "round" and reverse,
        )
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]},
        "materials": [{"id": "all", "color": "#795511"}],
        "meshes": [{"id": "cube", "type": "box"}, mesh],
        "objects": [
            {"id": "seat", "mesh": "cube", "material": "all", "position": [0, 0, 0]},
            {
                "id": "lead",
                "mesh": "route",
                "material": "all",
                "position": [0, 1.2, 0],
                "rotation": [0, 0, 90],
                "scale": [1.3, 0.8, 0.9],
            },
        ],
    }


@pytest.mark.parametrize("caps", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["tube", "loft", "round", "tip"])
def test_bridge_holds_far_end_in_nonuniform_rotated_frame(
    kind: str, reverse: bool, caps: bool
) -> None:
    spec = _source(kind, reverse, caps)
    original = deepcopy(spec)
    pair = [("lead", "seat")]
    assert joint_gaps(spec, pair)[0] > 0.5
    result = bridge_end(spec, "lead", "seat")
    assert spec == original and result["objects"] == spec["objects"]
    assert result["meshes"][0] == spec["meshes"][0]
    assert joint_gaps(result, pair)[0] < 1e-6
    field = "path" if kind == "tube" else "sections"
    stride = -1 if reverse else 1
    before = spec["meshes"][1][field][::stride]
    after = result["meshes"][1][field][::stride]
    assert before[1:] == after[1:] and before[0][3:] == after[0][3:]
    assert after[0][0] < before[0][0]
    with pytest.raises(ValueError):
        bridge_end(result, "lead", "seat")


def test_mesh_is_isolated_from_repeated_instances_and_arrays() -> None:
    spec = _source()
    spec["objects"].append({**spec["objects"][1], "id": "other", "position": [0, 5, 0]})
    spec["arrays"] = [{**spec["objects"][1], "id": "array", "count": 3, "step": [1, 0, 0]}]
    spec["meshes"].append({"id": "bridge.0", "type": "box"})
    original = deepcopy(spec)
    result = bridge_end(spec, "lead", "seat")
    assert spec == original and result["meshes"][:-1] == spec["meshes"]
    assert result["objects"][1]["mesh"] == "bridge.1"
    assert result["objects"][2] == spec["objects"][2] and result["arrays"] == spec["arrays"]
    with pytest.raises(ValueError):
        bridge_end(spec, "array.0.1", "seat")
    spec["meshes"].extend({"id": f"item{i}", "type": "box"} for i in range(45))
    with pytest.raises(ValueError, match="预算"):
        bridge_end(spec, "lead", "seat")


@pytest.mark.parametrize(
    "child,parent", [("seat", "lead"), ("lead", "lead"), ("bad", "seat"), ("lead", "bad")]
)
def test_invalid_endpoint_does_not_modify_original(child: str, parent: str) -> None:
    spec = _source()
    original = deepcopy(spec)
    with pytest.raises(ValueError):
        bridge_end(spec, child, parent)
    assert original == spec


def test_radial_array_and_far_gap_are_rejected() -> None:
    spec = _source()
    spec["objects"].append({**spec["objects"][1], "id": "lead.radial.1"})
    for child in ["lead", "lead.radial.1"]:
        with pytest.raises(ValueError, match="环形"):
            bridge_end(spec, child, "seat")
    spec["objects"].pop()
    spec["objects"][1]["position"] = [0, 8, 0]
    with pytest.raises(ValueError, match="间隙"):
        bridge_end(spec, "lead", "seat")


def test_side_gap_never_pulls_an_end_across_the_middle() -> None:
    spec = _source()
    spec["objects"][1].update(rotation=[0, 0, 0], position=[-1.3, 0.95, 0])
    with pytest.raises(ValueError, match="中段"):
        bridge_end(spec, "lead", "seat")
    spec["meshes"][1]["path"] = [[0, 0, 0], [0, 0, 0]]
    with pytest.raises(ValueError):
        bridge_end(spec, "lead", "seat")
