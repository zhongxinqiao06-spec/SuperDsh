"""合成街景、室内与微表面检验。所有位置使用实际生成的几何和机位。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_district import District, neighborhoods
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.craft_stage import construct
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_effect_water import filter_reflection
from toolkits.studio_chat.scene_geometry import prepare_rest


def _test_space(setting: str = "urban") -> tuple[Lens, Layout]:
    lens = Lens.model_validate(
        dict(
            title="陈列架",
            concept="有层次的光",
            silhouette="盒",
            rect=[385, 240, 825, 490],
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=525,
            fov=50,
            sky="#203355",
            horizon="#887799",
            fog="#565680",
            extinction=0.16,
            ambient=0.34,
            sun={"direction": [-0.5, 0.65, 0.3]},
            bloom=0.46,
            ground="solid" if setting == "interior" else "water",
            floorColor="#352918",
            wave=0.23,
            reflection=0.51,
        )
    )
    row = dict(
        kind="facade",
        side="both",
        near=0.15,
        far=5.5,
        gap=0.35,
        height=1.1,
        count=8,
        base="#383754",
        accent="#41adda",
        irregularity=0.37,
    )
    layout = Layout.model_validate(
        dict(
            setting=setting,
            seed=34,
            courses=[row, {**row, "kind": "span", "side": "cross", "height": 0.3, "near": 1.7}],
            palette=["#db9b39", "#8996ac"],
            lampPower=1.2,
            lettering=["文字", "SHOP", "题字", "T"],
            dust=[],
            solarDisc=False,
        )
    )
    return lens, layout


def _overlap(a: Record, b: Record) -> bool:
    return bool(
        np.all(
            abs(np.asarray(a["position"]) - np.asarray(b["position"]))
            <= (np.asarray(a["scale"]) + np.asarray(b["scale"])) * 0.5 + 1e-4
        )
    )


def test_district_stays_clear_of_subject_and_mounts_each_sign() -> None:
    lens, layout = _test_space()
    expanded = neighborhoods(lens, layout)
    assert {r.side for r in expanded.courses if r.kind == "terrace"} == {"left", "right"}
    assert len(layout.courses) == 2
    b = District(lens, expanded, 490, 62)
    items = b.build()
    assert len(b.lights) <= 8 and any(light["position"][1] < 1 for light in b.lights)
    labels = {p["id"] for p in items["materials"] if p.get("surface", {}).get("kind") == "label"}
    assert len(labels) >= 2
    for i, box in enumerate(b.objects):
        if box["material"] not in labels:
            continue
        # 灯箱贴合背板，两根独立支撑杆均需接触墙身。
        back, upper, lower = b.objects[i + 1 : i + 4]
        assert _overlap(box, back)
        for arm in (upper, lower):
            assert _overlap(arm, back)
            assert any(
                _overlap(arm, part) and part["scale"][1] > box["scale"][1] for part in b.objects[:i]
            )
        x, _, z = box["position"]
        inward = (abs(x) - box["scale"][0] / 2) / (b.pixel * (-z) / 20)
        assert inward >= (lens.rect[2] - 600 if x > 0 else 600 - lens.rect[0])


@pytest.mark.parametrize("capacity", [0, 3, 26, 117, 309, 470])
def test_detail_budget_and_lighting_can_be_restricted(capacity: int) -> None:
    lens, layout = _test_space()
    dark = layout.model_copy(update={"lampPower": 0.0})
    builder = District(lens, neighborhoods(lens, dark), capacity, 10)
    result = builder.build()
    assert len(result["objects"]) <= capacity and len(result["materials"]) <= 10
    assert not builder.lights
    assert all(min(o["scale"]) > 0 for o in result["objects"])


def test_enclosed_floor_respects_zero_plane_and_remaining_budget() -> None:
    lens, layout = _test_space("interior")
    source: Record = {
        **lens.world(),
        "materials": [{"id": "blue", "color": "#001133"}],
        "meshes": [{"id": "box", "type": "box"}],
        "objects": [{"id": "center", "mesh": "box", "material": "blue", "position": [0, 0.5, -20]}],
    }
    backup = deepcopy(source)
    updated = construct(source, lens, layout)
    _, geometry = prepare_rest(updated)
    assert source == backup
    assert 0 < updated["effects"]["fog"]["density"] < source["effects"]["fog"]["density"]
    planks = [o for o in updated["objects"][1:] if o["position"][1] < 0 and o["scale"][1] < 0.05]
    assert len(planks) > 20
    for plank in planks:
        assert plank["position"][1] + plank["scale"][1] / 2 == pytest.approx(0)
    assert len(geometry.triangles) <= 40000


def test_reflection_filter_preserves_constant_radiance_and_anisotropy() -> None:
    surface = np.ones((256, 256, 3), np.float32)
    filter_reflection(surface, 1)
    np.testing.assert_allclose(surface, 1)
    pulse = np.zeros_like(surface)
    pulse[128, 128, 0] = 2
    filter_reflection(pulse, 0)
    assert pulse[128, 128, 0] == 2 and np.count_nonzero(pulse) == 1
    filter_reflection(pulse, 0.75)
    assert np.count_nonzero(pulse[:, 128, 0]) > np.count_nonzero(pulse[128, :, 0])
    assert not pulse[:, :, 1:].any()
