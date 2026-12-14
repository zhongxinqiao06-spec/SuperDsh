"""用合成主件验证自然和室内布景；不读取创作样本、模型配置或网络。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_habitat import build_habitat
from toolkits.studio_chat.craft_layout import Layout
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.scene_raster import ShadowMap


def test_grazing_light_does_not_cast_bands_on_a_continuous_plane() -> None:
    axes = np.eye(3, dtype=np.float32)
    shift = np.zeros(2, np.float32)
    depths = np.tile(-6 * (np.arange(16, dtype=np.float32) + 0.5), (16, 1))
    shadow = ShadowMap(axes, 1, shift, depths)
    x = np.linspace(4.0, 11.0, 95, dtype=np.float32)
    samples = np.stack([x, np.full_like(x, 7), -6 * x], axis=-1)
    normal = np.tile(np.array([6, 0, 1], np.float32) / np.sqrt(np.float32(37)), (len(x), 1))
    assert np.allclose(shadow.visibility(samples, normal), 1)
    depths += 1
    assert np.allclose(shadow.visibility(samples, normal), 0)


def _studio(kind: str, **options: object) -> tuple[Record, Lens, Layout]:
    lens = Lens.model_validate(
        {
            "title": "合成模型",
            "concept": "檐下玻璃花瓶与反射",
            "rect": [450, 225, 750, 475],
            "silhouette": "平底",
            "form": "assembly",
            "motion": "rigid",
            "horizonY": 356,
            "groundY": 520,
            "fov": 42,
            "sky": "#315262",
            "horizon": "#b9caba",
            "fog": "#cedfe6",
            "extinction": 0.16,
            "ambient": 0.33,
            "sun": {"direction": [-0.2, 0.8, -0.3], "color": "#ffe4cb", "intensity": 1.3},
            "bloom": 0.22,
            "ground": "water" if kind in {"marsh", "coast"} else "solid",
            "floorColor": "#45432d",
            "wave": 0.28,
            "reflection": 0.59,
        }
    )
    row = {
        "kind": "facade",
        "side": "back",
        "near": 1.8,
        "far": 3.6,
        "gap": 0.34,
        "height": 0.82,
        "count": 6,
        "base": "#394a5b",
        "accent": "#cacebd",
        "irregularity": 0.49,
    }
    plan = Layout.model_validate(
        {
            "seed": 548,
            "setting": kind,
            "courses": [row, {**row, "kind": "ridge"}],
            "palette": ["#cbc989", "#845377"],
            "lettering": ["不应引入"],
            "dust": [],
            "solarDisc": True,
            "lampPower": 0.55,
            "greenery": "#2d6751",
            **options,
        }
    )
    scene = lens.world()
    scene.update(
        width=176,
        height=104,
        materials=[{"id": "solar.disc", "color": "#aa8877"}],
        meshes=[{"id": "solar.orb", "type": "box"}],
        objects=[
            {
                "id": name,
                "mesh": "solar.orb",
                "material": "solar.disc",
                "position": [i * 0.9, 1.2, -20],
            }
            for i, name in enumerate(["solar", "set0.built0"])
        ],
    )
    return scene, lens, plan


@pytest.mark.parametrize("kind", ["forest", "meadow", "alpine", "desert", "coast", "marsh", "open"])
def test_landscape_uses_space_type_instead_of_default_buildings(kind: str) -> None:
    hero, lens, plan = _studio(kind, density=1)
    original = deepcopy(hero)
    result = build_habitat(hero, lens, plan)
    assert original == hero and result["objects"][:2] == hero["objects"]
    assert result == build_habitat(hero, lens, plan)
    scene, geometry = prepare_rest(result)
    assert 500 < len(geometry.triangles) <= 40000 and len(scene.objects) <= 512
    assert len({o.id for o in scene.objects}) == len(scene.objects)
    names = {o.mesh for o in scene.objects}
    assert "set1.solar.orb" in names
    assert sum("ridge" in n for n in names) == (0 if kind == "coast" else 3)
    if kind == "coast":
        assert any("reef" in n for n in names) and "set1.reef0" not in names
        assert result["effects"]["water"] == hero["effects"]["water"]
    assert ("set1.unit.course" in names) == (lens.ground == "solid")
    assert ("water" in result["effects"]) == (lens.ground == "water")
    assert not any(
        m.get("surface", {}).get("kind") in ("label", "grid") for m in result["materials"]
    )
    assert any("fronds" in n for n in names) == (kind in {"marsh", "meadow", "forest"})
    if kind == "marsh":
        assert not any("spruce" in n for n in names)
        assert render_scene(result).startswith(b"\x89PNG")


@pytest.mark.parametrize("style", ["studio", "workshop", "gallery"])
def test_interior_has_enclosure_window_and_lights_without_solar_globe(style: str) -> None:
    hero, lens, plan = _studio("interior", style=style)
    result = build_habitat(hero, lens, plan)
    assert plan.solarDisc
    assert all(obj["mesh"] == "set1.unit.course" for obj in result["objects"][2:])
    room = result["objects"][3:8]
    assert len(room) == 5 and room[0]["position"][2] < -20 and room[1]["position"][2] > 0
    assert room[2]["position"][1] > hero["camera"]["eye"][1]
    assert len(result["effects"]["pointLights"]) == 4
    assert render_scene(result).startswith(b"\x89PNG")
    assert not any(m.get("surface", {}).get("kind") == "label" for m in result["materials"])


def test_dry_land_at_coast_supports_subject_above_continuous_sea() -> None:
    hero, lens, plan = _studio("open", density=1)
    plan = plan.model_copy(update={"setting": "coast"})
    lens = lens.model_copy(update={"wave": 0, "reflection": 0})
    result = build_habitat(hero, lens, plan)
    assert "water" not in hero["effects"]
    sea = result["effects"]["water"]
    assert sea["level"] < 0 and min(sea["wave"], sea["reflectivity"]) > 0
    scene, mesh = prepare_rest(result)
    foot = next(i for i, item in enumerate(scene.objects) if item.mesh == "set1.reef0")
    surface = mesh.triangles[mesh.owner == foot]
    assert surface[:, :, 1].max() == pytest.approx(0, abs=1e-6)
    assert surface[:, :, 1].min() < sea["level"]
    assert not any(item.mesh == "set1.unit.course" for item in scene.objects)
    assert render_scene(result).startswith(b"\x89PNG")


@pytest.mark.parametrize("kind", ["interior", "forest", "marsh", "coast"])
def test_budget_reserves_instances_materials_and_meshes(kind: str) -> None:
    hero, lens, plan = _studio(kind, density=1)
    result = build_habitat(hero, lens, plan, reserve=320, pigments=52)
    scene, geometry = prepare_rest(result)
    assert len(scene.objects) + 320 <= 512
    assert len(scene.materials) + 52 <= 64
    assert len(scene.meshes) + 4 <= 48
    assert len(geometry.triangles) + 320 * 48 <= 40000


def test_bad_environment_or_negative_reservation_does_not_modify_input() -> None:
    hero, lens, plan = _studio("open")
    snapshot = deepcopy(hero)
    for options in ({"pigments": 64}, {"reserve": 509}, {"reserve": -1}, {"pigments": -1}):
        with pytest.raises(ValueError):
            build_habitat(hero, lens, plan, **options)
    with pytest.raises(ValueError):
        build_habitat(hero, lens, plan.model_copy(update={"setting": "urban"}))
    assert snapshot == hero


def test_habitat_seed_and_lens_geometry_are_independent() -> None:
    hero, lens, plan = _studio("forest")
    first = build_habitat(hero, lens, plan)
    second = build_habitat(hero, lens, plan.model_copy(update={"seed": plan.seed + 1}))
    assert first["camera"] == second["camera"] == hero["camera"]
    assert first["meshes"] != second["meshes"]
    assert first["objects"][:2] == second["objects"][:2]
