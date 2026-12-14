"""遮挡分析只用可解析的小场景，核对真实投影、水面和多层透明边界。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_occlusion import occlusion_report


def _spec() -> Record:
    return {
        "width": 128,
        "height": 128,
        "camera": {"eye": [0, 0, 5], "target": [0, 0, 0]},
        "meshes": [
            {
                "id": "sheet",
                "type": "mesh",
                "vertices": [[-4, -4, 0], [4, -4, 0], [4, 4, 0], [-4, 4, 0]],
                "faces": [[0, 1, 2], [2, 3, 0]],
            },
            {"id": "cell", "type": "box"},
        ],
        "materials": [
            {"id": "solid", "color": "#334455"},
            {"id": "glass", "color": "#668899", "opacity": 0.3},
        ],
        "objects": [{"id": "target", "mesh": "sheet", "material": "solid", "position": [0, 0, 0]}],
    }


def _sheet(name: str, z: float, material: str = "solid") -> Record:
    return {"id": name, "mesh": "sheet", "material": material, "position": [0, 0, z]}


def _result(scene: Record, name: str = "target") -> Record:
    rows: list[Record] = occlusion_report(scene, {name}, width=128, height=128)["objects"]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize("material", ["solid", "glass"])
def test_visible_first_surface_and_exact_occluder(material: str) -> None:
    scene = _spec()
    scene["objects"][0]["material"] = material
    scene["objects"].extend(
        [
            {**_sheet("left", 1), "position": [-4, 0, 1]},
            {**_sheet("right", 1, "glass"), "position": [4, 0, 1]},
            _sheet("behind", -1),
        ]
    )
    original = deepcopy(scene)
    report = _result(scene)
    assert scene == original
    assert report["projected"] == 128**2 and report["visible"] == 128 * 64
    assert report["transmission"] == pytest.approx(0.35)
    assert report["blockers"] == [
        {"id": "left", "pixels": 8192, "opacity": 1.0},
        {"id": "right", "pixels": 8192, "opacity": 0.3},
    ]
    scene["objects"].reverse()
    assert _result(scene) == report


def test_transparent_shell_does_not_block_itself_or_double_count_shared_edges() -> None:
    scene = _spec()
    scene["objects"].extend(
        [
            {**_sheet("shell", 1, "glass"), "mesh": "cell", "scale": [8, 8, 0.8]},
            _sheet("face", 2, "glass"),
        ]
    )
    assert _result(scene, "face")["transmission"] == 1
    assert _result(scene, "shell")["transmission"] == pytest.approx(0.7)
    target = _result(scene)
    assert target["transmission"] == pytest.approx(0.7**3)
    assert target["visible"] == target["projected"] == 128**2
    assert target["blockers"] == [{"id": "face", "opacity": 0.3, "pixels": 128**2}]
    stats = scene_report(scene)["objects"]
    assert isinstance(stats, list)
    assert stats[0]["coverage"] == pytest.approx(target["transmission"])


def test_nearest_opaque_precedes_transparent_cover_and_partial_motion() -> None:
    scene = _spec()
    scene["objects"].extend([_sheet("back", 1), _sheet("front", 2), _sheet("cover", 3, "glass")])
    assert _result(scene)["blockers"] == [{"id": "front", "pixels": 128**2, "opacity": 1.0}]
    assert _result(scene)["visible"] == 0
    scene["motions"] = [{"type": "rigid", "period": 4, "objects": ["front"], "travel": [4, 0, 0]}]
    shifted = _result({**scene, "time": 1.0})
    assert shifted["transmission"] == 0
    assert [item["pixels"] for item in shifted["blockers"]] == [8192, 8192]
    assert [item["id"] for item in shifted["blockers"]] == ["back", "front"]


def test_below_water_and_clipped_are_not_equivalent() -> None:
    scene = _spec()
    scene["camera"] = {"eye": [0, 5, 0], "target": [0, 0, 0]}
    scene["objects"][0].update(mesh="cell", position=[0, -1, 0])
    scene["effects"] = {"water": {"level": 0}}
    row = _result(scene)
    assert row["visible"] == row["transmission"] == 0 and row["projected"] > 0
    assert row["blockers"] == [{"id": "@water", "pixels": row["projected"], "opacity": 1.0}]
    scene["objects"][0]["position"] = [0, 9, 0]
    row = _result(scene)
    assert row["projected"] == row["visible"] == 0 and row["blockers"] == []


def test_expanded_ids_and_bounded_query() -> None:
    spec = _spec()
    spec["arrays"] = [{**_sheet("row", 1), "count": 2, "step": [12, 0, 0]}]
    assert _result(spec, "row.0.0")["projected"] == 128**2
    assert _result(spec, "row.0.1")["projected"] == 0
    assert occlusion_report(spec, set()) == {"objects": []}
    with pytest.raises(ValueError, match="展开"):
        occlusion_report(spec, {"row"})
    with pytest.raises(ValueError):
        occlusion_report(spec, {"target"}, width=4000, height=4000)


def test_stacked_tiles_keep_unoccluded_pixels_separate() -> None:
    scene = _spec()
    scene["objects"].extend(_sheet(f"sheet{i}", 0.1 * i, "glass") for i in range(1, 13))
    ids = {obj["id"] for obj in scene["objects"]}
    rows = occlusion_report(scene, ids, width=192, height=192)["objects"]
    assert all(item["visible"] == item["projected"] == 192**2 for item in rows)
    assert rows[0]["transmission"] == pytest.approx(0.7**12, abs=1e-6)


def test_crossing_planes_require_a_per_pixel_depth_test() -> None:
    scene = _spec()
    scene["materials"].pop()
    scene["objects"].append({**_sheet("diagonal", 0), "rotation": [0, 30, 0]})
    left = _result(scene)
    assert left["projected"] == 128**2 and left["visible"] == 128 * 64
    assert left["transmission"] == 0.5
    assert left["blockers"] == [{"id": "diagonal", "pixels": 8192, "opacity": 1.0}]
