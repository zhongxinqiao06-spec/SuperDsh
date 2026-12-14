"""开放骨架必须在原坐标改善视线，保护相邻物件与阵列，并严格遵守展开面数上限。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_cage import open_frame
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_occlusion import occlusion_report


def _shell(kind: str = "box") -> Record:
    mesh: Record = {"id": "body", "type": kind}
    if kind == "lathe":
        mesh["profile"] = [
            [0, -0.5],
            [0.42, -0.5],
            [0.5, -0.15],
            [0.43, 0.32],
            [0.3, 0.5],
            [0, 0.5],
        ]
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 0, 6], "target": [0, 0, 0]},
        "materials": [{"id": "metal", "color": "#777766"}],
        "meshes": [mesh, {"id": "orb", "type": "sphere", "segments": 8}],
        "objects": [
            {
                "id": "shell",
                "mesh": "body",
                "material": "metal",
                "rotation": [0, 20, 0],
                "scale": [3, 2, 2],
                "position": [0, 0, 0],
            },
            {"id": "inside", "mesh": "orb", "material": "metal", "position": [0, 0, 0]},
        ],
    }


@pytest.mark.parametrize("kind", ["box", "cylinder", "lathe"])
def test_opening_improves_transmission_without_transform_edits(kind: str) -> None:
    spec = _shell(kind)
    before = deepcopy(spec)
    changed = open_frame(spec, "shell")
    assert (
        spec == before
        and spec["objects"] == changed["objects"]
        and spec["materials"] == changed["materials"]
    )
    assert changed["meshes"][0]["type"] == "mesh" and changed["meshes"][1:] == spec["meshes"][1:]
    assert occlusion_report(spec, {"inside"})["objects"][0]["transmission"] == 0
    assert occlusion_report(changed, {"inside"})["objects"][0]["transmission"] > 0.35
    geo = prepare_rest(changed)[1]
    y = geo.triangles[geo.owner == 0, :, 1]
    assert y.min() == pytest.approx(-1.0) and y.max() == pytest.approx(1.0)
    assert open_frame(spec, "shell") == changed


def test_shared_shell_mesh_copied_only_for_selected_instance() -> None:
    spec = _shell()
    spec["objects"].append({**spec["objects"][0], "id": "peer", "position": [4, 0, 1]})
    spec["meshes"].append({"id": "cage.0", "type": "box"})
    changed = open_frame(spec, "shell")
    assert (
        changed["meshes"][:-1] == spec["meshes"] and changed["objects"][1:] == spec["objects"][1:]
    )
    assert changed["objects"][0]["mesh"] == changed["meshes"][-1]["id"] == "cage.1"
    assert changed["objects"][0] == {**spec["objects"][0], "mesh": "cage.1"}


@pytest.mark.parametrize("ribs", [1, 3, 33, False, 4.1])
def test_invalid_rib_count_is_rejected(ribs: int) -> None:
    with pytest.raises(ValueError, match="竖筋"):
        open_frame(_shell(), "shell", ribs)


def test_arrays_and_incompatible_meshes_are_immutable() -> None:
    spec = _shell()
    spec["arrays"] = [{**spec["objects"][0], "id": "line", "step": [3, 0, 0], "count": 3}]
    with pytest.raises(ValueError, match="阵列"):
        open_frame(spec, "line.0.1")
    expanded = prepare_rest(spec)[0].model_dump()
    with pytest.raises(ValueError, match="阵列"):
        open_frame(expanded, "line.0.1")
    spec["objects"].append({**spec["objects"][0], "id": "shell.radial.1"})
    for key in ("shell", "shell.radial.1", "inside", "missing"):
        with pytest.raises(ValueError):
            open_frame(spec, key)


def test_budget_includes_replicas_and_adapts_then_fails_closed() -> None:
    spec = _shell()
    spec["arrays"] = [{**spec["objects"].pop(), "id": "row", "count": 382, "step": [1, 0, 0]}]
    changed = open_frame(spec, "shell", 32)
    assert len(prepare_rest(changed)[1].triangles) <= 18500
    assert len(changed["meshes"][0]["faces"]) == 4 * 3 * 12
    spec["arrays"][0]["count"] = 383
    with pytest.raises(ValueError, match="预算"):
        open_frame(spec, "shell")


def test_dense_profile_uses_bounded_custom_mesh_and_preserves_tip_height() -> None:
    spec = _shell("lathe")
    spec["meshes"][0]["profile"] = [
        [0, -0.5],
        *[[0.45, (i - 31) / 64] for i in range(1, 63)],
        [0, 0.5],
    ]
    changed = open_frame(spec, "shell", 32)
    mesh = changed["meshes"][0]
    assert len(mesh["vertices"]) <= 2048 and len(mesh["faces"]) <= 4096
    y = np.array(mesh["vertices"])[:, 1]
    np.testing.assert_allclose([y.min(), y.max()], [-0.5, 0.5])
