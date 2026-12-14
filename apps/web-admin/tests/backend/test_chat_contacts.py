"""仅用合成几何验证间隙上界、连接方向、遮挡嵌套与失败原子性。"""

from copy import deepcopy
from math import sqrt

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import contact_report, joint_gaps, snap_parts


def _scene(shape: str = "box") -> Record:
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]},
        "materials": [{"id": "all", "color": "#eac789"}],
        "meshes": [{"id": "reused", "type": shape}],
        "objects": [
            {"id": key, "mesh": "reused", "position": [x, 0, 0], "material": "all"}
            for key, x in (("base", 0), ("tab", 1.1), ("rod", 2.3))
        ],
    }


def test_report_and_requested_distances_are_ordered_and_scoped() -> None:
    spec = _scene()
    assert contact_report(spec, set()) == {"parts": []}
    single = contact_report(spec, {"tab"})["parts"]
    assert single[0]["nearest"] == "" and single[0]["gap"] == 0
    rows = contact_report(spec, {"base", "tab", "rod"})["parts"]
    assert [p["nearest"] for p in rows] == ["tab", "base", "tab"]
    assert [p["gap"] for p in rows] == pytest.approx([0.1, 0.1, 0.2], abs=1e-6)
    assert rows[1]["size"] == pytest.approx(sqrt(3))
    assert joint_gaps(spec, []) == []
    assert joint_gaps(spec, [("tab", "rod"), ("base", "rod"), ("rod", "tab")]) == pytest.approx(
        [0.2, 1.3, 0.2], abs=1e-6
    )
    assert len(joint_gaps(spec, [("base", "rod")] * 32)) == 32
    with pytest.raises(ValueError):
        joint_gaps(spec, [("base", "rod")] * 33)
    with pytest.raises(ValueError):
        joint_gaps(spec, [("missing", "rod")])
    with pytest.raises(ValueError):
        contact_report(spec, {"missing"})


@pytest.mark.parametrize("shape", ["box", "sphere", "cylinder"])
def test_snap_preserves_mesh_and_topologically_applies_children(shape: str) -> None:
    spec = _scene(shape)
    original = deepcopy(spec)
    pairs = [("rod", "tab"), ("tab", "base")]
    changed = snap_parts(spec, pairs)
    assert original == spec and spec != changed
    assert changed == snap_parts(spec, pairs[::-1]) == snap_parts(changed, pairs)
    assert changed["meshes"] == spec["meshes"] and changed["objects"][0] == spec["objects"][0]
    assert changed["objects"][1]["position"][0] == pytest.approx(1, abs=0.005)
    assert changed["objects"][2]["position"][0] == pytest.approx(2, abs=0.01)
    assert max(joint_gaps(changed, pairs)) < 1e-6


def test_rotation_edge_face_and_crossings_are_not_box_approximations() -> None:
    spec = _scene()
    a, b = spec["objects"][:2]
    a.update(scale=[2, 0.1, 0.2], rotation=[0, 0, 45])
    b.update(scale=[2, 0.1, 0.2], rotation=[0, 0, 45], position=[0, 0.2, 0])
    pair = [("tab", "base")]
    assert joint_gaps(spec, pair)[0] == pytest.approx(0.2 / sqrt(2) - 0.1, abs=1e-6)
    assert joint_gaps(snap_parts(spec, pair), pair)[0] < 1e-6
    b.update(rotation=[0, 0, -45], position=[0, 0, 0], scale=[2, 0.2, 0.1])
    assert joint_gaps(spec, pair) == [0]
    assert snap_parts(spec, pair) == spec


def test_enclosed_shell_surface_gap_uses_actual_projection() -> None:
    spec = _scene()
    spec["objects"][1].update(position=[0.09, 0.03, 0], scale=[0.1, 0.1, 0.1])
    # 完全包裹并不等于表面相交。最近的一对面在子件右侧和外壳内壁。
    assert joint_gaps(spec, [("base", "tab")])[0] == pytest.approx(0.36)


def test_torus_hole_is_open_even_if_box_contains_child() -> None:
    spec = _scene("sphere")
    spec["meshes"].append({"id": "ring", "type": "torus", "tube": 0.12, "segments": 36})
    spec["objects"][0].update(mesh="ring")
    spec["objects"][1].update(position=[0.19, 0, 0], scale=[0.25, 0.25, 0.25])
    pair = [("tab", "base")]
    assert 0.06 < joint_gaps(spec, pair)[0] < 0.07
    assert joint_gaps(snap_parts(spec, pair), pair)[0] < 1e-6


def test_dense_curved_assembly_search_avoids_false_joint_gaps() -> None:
    # 质心排序的粗分组可能跨越薄片；在成组曲面上复核近邻距离。
    spec = _scene("sphere")
    centers = np.random.default_rng(123).uniform(-2, 2, (24, 3))
    spec["objects"] = [
        {**spec["objects"][0], "id": str(i), "position": point}
        for i, point in enumerate(centers.tolist())
    ]
    rows = contact_report(spec, {entry["id"] for entry in spec["objects"]})["parts"]
    pairs = [(row["id"], row["nearest"]) for row in rows]
    assert joint_gaps(spec, pairs) == pytest.approx([row["gap"] for row in rows], abs=0.01)


def test_out_of_world_translation_is_rejected_without_mutation() -> None:
    spec = _scene()
    spec["objects"][0]["position"] = [10000, 0, 0]
    # 局部网格原点与几何中心分离，贴合需要超过坐标上界。
    spec["meshes"].append(
        {
            "id": "offset",
            "type": "mesh",
            "vertices": [[-0.65, 0, 0], [-0.65, 1, 0], [-0.65, 0, 1]],
            "faces": [[0, 1, 2]],
        }
    )
    spec["objects"][1].update(mesh="offset", position=[10000, 0, 0])
    original = deepcopy(spec)
    with pytest.raises(ValueError):
        snap_parts(spec, [("tab", "base")])
    assert spec == original


@pytest.mark.parametrize(
    "pairs",
    [
        [],
        [("rod", "base")] * 13,
        [("rod", "base")],
        [("rod", "tab"), ("rod", "base")],
        [("rod", "tab"), ("tab", "rod")],
        [("tab", "tab")],
        [("unknown", "base")],
        [("tab", "base"), ("rod", "base")],
    ],
)
def test_invalid_plans_never_change_other_objects(pairs: list[tuple[str, str]]) -> None:
    spec = _scene()
    original = deepcopy(spec)
    with pytest.raises(ValueError):
        snap_parts(spec, pairs)
    assert spec == original


def test_expanded_and_radial_array_endpoints_are_not_repositioned() -> None:
    spec = _scene()
    spec["arrays"] = [{**spec["objects"][1], "id": "arr", "count": 2, "step": [0, 1, 0]}]
    spec["objects"].append({**spec["objects"][1], "id": "tab.radial.1"})
    for key in ("arr.0.1", "tab.radial.1", "tab"):
        assert joint_gaps(spec, [(key, "base")])[0] > 0
        with pytest.raises(ValueError, match="阵列"):
            snap_parts(spec, [(key, "base")])
        with pytest.raises(ValueError, match="阵列"):
            snap_parts(spec, [("base", key)])
