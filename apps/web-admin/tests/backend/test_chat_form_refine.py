"""使用合成装配复核轮廓控制、几何恢复及细节返修的输入边界。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_condition import regularize_panels
from toolkits.studio_chat.craft_detail import Retouch, apply_details
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_rail import loft_rail
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest


def _rail() -> Record:
    return {
        "id": "leaf",
        "kind": "rail",
        "material": "ink",
        "camber": 6,
        "edges": [[[0, 0, 0], [20, 0, 0]], [[0, 30, 0], [20, 30, 0]], [[5, 60, 0], [15, 60, 0]]],
    }


def _hero() -> Record:
    return {
        "width": 192,
        "height": 112,
        "camera": {"eye": [0, 0, 0], "target": [0, 0, -20], "fov": 45},
        "materials": [{"id": "ink", "color": "#5588df"}],
        "meshes": [{"id": "bar", "type": "box"}],
        "objects": [
            {"id": name, "mesh": "bar", "position": [i, 0, -20], "material": "ink"}
            for i, name in enumerate(("frame", "detail"))
        ],
    }


def test_ruled_surface_preserves_boundaries_and_tapers_camber() -> None:
    piece = _rail()
    original = deepcopy(piece)
    result = loft_rail(piece)
    assert piece == original and result["kind"] == "patch"
    for row, edges in zip(result["grid"], piece["edges"], strict=True):
        assert [row[0], row[-1]] == edges
    assert result["grid"][0][1][-1] == 12
    assert result["grid"][-1][1][-1] == 6


@pytest.mark.parametrize("fold", [True, False])
def test_ruled_surface_rejects_flipped_or_zero_width(fold: bool) -> None:
    part = _rail()
    if fold:
        part["edges"][1].reverse()
    else:
        part["edges"][1][1] = part["edges"][1][0]
    with pytest.raises(ValueError):
        loft_rail(part)


def test_surface_regularization_does_not_touch_other_parts() -> None:
    surface = loft_rail(_rail())
    raw = {"pieces": [surface, {"id": "primary", "kind": "box"}]}
    original = deepcopy(raw)
    candidate = regularize_panels(raw, 0.5)
    assert (
        candidate["pieces"][0]["grid"] != surface["grid"]
        and candidate["pieces"][1] == raw["pieces"][1]
    )
    assert raw == original
    for gain in (-1, 0, 1.5):
        with pytest.raises(ValueError):
            regularize_panels(raw, gain)
    surface["grid"] = [[[0, 0, 0]] * 3] * 3
    with pytest.raises(ValueError):
        regularize_panels(raw, 0.25)


@pytest.mark.parametrize(
    "child",
    [
        {"id": "repeat", "joint": "touch", "parent": "repeat"},
        {"id": "extra", "joint": "touch", "parent": "never"},
        {"id": "child", "joint": "touch"},
        {"id": "../../bad"},
        {"id": "root"},
    ],
)
def test_plan_is_an_ordered_acyclic_graph(child: Record) -> None:
    with pytest.raises(ValueError):
        Blueprint.model_validate(
            {
                "proportions": "工艺品",
                "members": [{"id": "root", "shape": "底座"}, {"shape": "上盖", **child}],
            }
        )


def test_replace_independent_detail_keeps_shared_mesh_and_primary_unchanged() -> None:
    scene = _hero()
    original = deepcopy(scene)
    changes = Retouch(
        diagnosis="替换可见小件",
        pieces=[
            {
                "kind": "sphere",
                "id": "detail",
                "material": "ink",
                "at": [610, 345, 10],
                "size": [15, 15, 15],
            }
        ],
    )
    repaired = apply_details(scene, {"detail"}, changes)
    assert original == scene and repaired["objects"][0] == scene["objects"][0]
    assert (
        repaired["meshes"][0] == scene["meshes"][0] and len(prepare_rest(repaired)[0].objects) == 2
    )
    removed = apply_details(repaired, {"detail"}, Retouch(diagnosis="去除装饰", remove=["detail"]))
    assert removed["meshes"] == scene["meshes"] and len(removed["objects"]) == 1


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"remove": ["frame"]},
        {"remove": ["detail", "detail"]},
        {"remove": ["missing"]},
        {"pieces": [_rail() | {"count": 2}]},
    ],
)
def test_detail_refuses_unknown_protected_repeated_and_empty_edits(patch: Record) -> None:
    with pytest.raises(ValueError):
        apply_details(_hero(), {"detail"}, Retouch.model_validate({"diagnosis": "不合法", **patch}))
