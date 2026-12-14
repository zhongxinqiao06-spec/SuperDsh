"""用可复算的相机和支点验证参考图辅助补建，不需要调用外部模型。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_infill import Infill, fill, infill
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _world() -> Record:
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [0, 4, 0], "target": [0, 4, -10], "fov": 60},
        "meshes": [{"id": "detail.box", "type": "box"}],
        "materials": [{"id": "accent0", "color": "#dddddd"}],
        "objects": [
            {"id": "extra0", "mesh": "detail.box", "material": "accent0", "position": [1, 4, -10]}
        ],
    }


def _part(**changes: object) -> Record:
    return {
        "grounded": True,
        "x": 600,
        "y": 550,
        "depth": 1,
        "count": 1,
        "step": [0, 0, 0],
        "parts": [{"type": "box", "at": [0, 10, 0], "size": [20, 20, 20], "color": "#ff0000"}],
        **changes,
    }


def _patch(*groups: Record, **options: object) -> Infill:
    return Infill.model_validate({"reason": "按投影补件", "groups": list(groups), **options})


def test_ground_intersection_and_material_isolation() -> None:
    base = _world()
    source = deepcopy(base)
    fixed = fill(base, _patch(_part()))
    obj = fixed["objects"][-1]
    assert base == source
    assert fixed["objects"][:-1] == source["objects"]
    assert obj["mesh"] == "infill.detail.box" and obj["material"] == "infill.accent0"
    assert obj["position"][0] == pytest.approx(0)
    assert obj["position"][1] == pytest.approx(obj["scale"][1] / 2, abs=1e-6)
    assert obj["scale"][1] == pytest.approx(4 * 20 / 200, abs=1e-5)
    assert fixed["camera"] == source["camera"]


def test_fixed_projection_scales_with_depth() -> None:
    patch = _patch(_part(grounded=False, depth=0.7), _part(grounded=False, depth=1.4))
    a, b = fill(_world(), patch)["objects"][-2:]
    assert b["position"][2] == pytest.approx(2 * a["position"][2])
    assert b["scale"][0] == pytest.approx(2 * a["scale"][0])


def test_grouped_medium_metadata_is_strict_and_ground_is_shared() -> None:
    grouped = _patch(_part(), water={"reflectivity": 0.5, "wave": 0.2}, haze={"density": 0.1})
    assert grouped.reflectivity == 0.5 and grouped.density == 0.1 and grouped.wave == 0.2
    with pytest.raises(ValueError):
        _patch(_part(), water={"level": 20})
    with pytest.raises(ValueError):
        _patch(_part(), water={"wave": 0.3}, wave=0.5)
    objects = fill(_world(), _patch(_part(count=2, step=[8, -12, -5])))["objects"]
    assert objects[-1]["position"][1] == objects[-2]["position"][1]


@pytest.mark.parametrize(
    "patch",
    [
        _patch(_part(y=350)),
        _patch(_part(y=290)),
        _patch(_part(count=2)),
        _patch(_part(), _part()),
        _patch(_part(), wave=0.2),
        _patch(_part(), density=0.03),
    ],
)
def test_unverified_infill_leaves_source_untouched(patch: Infill) -> None:
    base = _world()
    with pytest.raises(ValueError):
        fill(base, patch)
    assert base == _world()


def test_no_reference_keeps_the_existing_trajectory() -> None:
    def never(_: Record) -> Record:
        raise AssertionError

    base = _world()
    assert infill(CreativeSession("无参考场景", never), base, {"extra0"}, []) is base
