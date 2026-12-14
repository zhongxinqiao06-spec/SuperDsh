"""CPU 特效必须对真实世界几何、相机和时间作出响应，不能退化成贴图或全屏调色。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_effect_light import transmission
from toolkits.studio_chat.scene_effect_particles import _positions
from toolkits.studio_chat.scene_effects import Fog, ParticleField


def _pair(**effects: object) -> dict[str, object]:
    """左右两根独立色柱，在暗环境中便于检查直接、反射和晕光的真实像素位置。"""
    return {
        "width": 192,
        "height": 128,
        "ambient": 0,
        "background": "#000000",
        "horizon": "#000000",
        "light": {"direction": [0, 1, 1], "intensity": 0},
        "camera": {"eye": [0, 1, 6], "target": [0, 1, 0], "fov": 50},
        "meshes": [{"id": "block", "type": "box"}],
        "materials": [
            {"id": "red", "color": "#ff0000", "emission": 2},
            {"id": "blue", "color": "#0000ff", "emission": 2},
        ],
        "objects": [
            {
                "id": "a",
                "mesh": "block",
                "material": "red",
                "position": [-1, 1.05, 0],
                "scale": [0.48, 1.6, 0.5],
            },
            {
                "id": "b",
                "mesh": "block",
                "material": "blue",
                "position": [1, 1.05, 0],
                "scale": [0.48, 1.6, 0.5],
            },
        ],
        "effects": {"bloom": 0, **effects},
    }


def _pixels(spec: dict[str, object]) -> np.ndarray:
    with Image.open(BytesIO(render_scene(spec))) as img:
        assert img.size == (spec["width"], spec["height"])
        return np.asarray(img)


def test_reflection_matches_world_positions_and_bounded_water() -> None:
    dry = _pixels(_pair())
    water = {"level": 0, "wave": 0, "reflectivity": 1, "color": "#000000"}
    spec = _pair(water=water)
    still = _pixels(spec)
    assert np.array_equal(still[:84], dry[:84])
    assert not np.any(dry[93:])
    assert still[106:124, :96, 0].max() > 120
    assert still[106:124, 96:, 2].max() > 120
    assert still[106:124, :96, 2].max() == 0
    bounded = _pixels(_pair(water={**water, "bounds": [0, -5, 5, 5]}))
    assert not np.any(bounded[93:, :96])
    assert np.array_equal(still[93:, 96:], bounded[93:, 96:])
    assert render_scene(dict(spec, time=1)) == render_scene(spec)
    ripple = _pair(water={**water, "wave": 1})
    moved = _pixels(dict(ripple, time=0.8))
    assert np.count_nonzero(moved[93:] != _pixels(ripple)[93:]) > 80
    assert np.array_equal(moved[:84], dry[:84])


def test_water_occludes_submerged_geometry_and_respects_eye_height() -> None:
    spec = _pair(water={"level": 2.1, "wave": 0})
    spec["camera"] = {"eye": [0, 5, 4], "target": [0, 1, 0]}
    report = scene_report(spec)
    assert report["visibleObjects"] == []
    assert report["waterFraction"] == 1
    assert report["backgroundFraction"] == 0
    spec["camera"] = {"eye": [0.01, 5, 0.01], "target": [0, 1, 0]}
    assert scene_report(spec)["waterFraction"] == 1
    assert np.any(_pixels(spec))


def test_water_and_instance_counts_partition_all_samples() -> None:
    spec = _pair(water={"level": 0, "bounds": [-3, -2, 3, 1]})
    spec.update(
        width=256,
        height=192,
        samples=4,
        arrays=[
            {
                "id": "grid",
                "mesh": "block",
                "material": "blue",
                "position": [-2.3, -1, 0],
                "scale": [0.1, 0.15, 0.1],
                "step": [0.15, 0, 0],
                "rowStep": [0, 0.25, 0],
                "count": 30,
                "rows": 17,
            }
        ],
    )
    report = scene_report(spec)
    items = report["objects"]
    assert isinstance(items, list) and len(items) == 512
    water = report["waterFraction"]
    background = report["backgroundFraction"]
    assert isinstance(water, float) and water > 0
    assert isinstance(background, float) and background > 0
    total = sum(row["visiblePixels"] for row in items)
    assert total / (256 * 192) + water + background == pytest.approx(1)


def test_bloom_uses_source_colors_without_flattening_all_channels() -> None:
    dry = _pixels(_pair())
    lit = _pixels(_pair(bloom=1.2))
    assert not np.any(dry[:, 81:85])
    assert lit[60, 82, 0] > lit[60, 82, 2] + 10
    assert lit[60, 110, 2] > lit[60, 110, 0] + 10
    assert lit[:, :, 1].max() == 0
    assert lit[60, 71, 0] >= dry[60, 71, 0]


def test_fog_integrates_density_on_both_sides_of_height() -> None:
    fog = Fog(color="#ffffff", density=0.4, height=0, falloff=1.0)
    eye = np.array([0, -1, 0], np.float32)
    goals = np.array([[0, 1, 0], [0, -3, 0], [0, -1, 2]], np.float32)
    t = transmission(fog, eye, goals)[:, 0]
    assert t[0] == pytest.approx(np.exp(-0.4 * (2 - np.exp(-1))))
    assert t[1] == pytest.approx(np.exp(-0.8))
    assert t[2] == pytest.approx(t[1])
    assert t[0] == pytest.approx(transmission(fog, goals[0], eye[None, :])[0, 0])
    clear = _pixels(_pair())
    tinted = _pixels(_pair(fog={"color": "#00ff00", "density": 0.25}))
    assert tinted[60, 71, 0] < clear[60, 71, 0]
    assert tinted[60, 71, 1] > 100


def test_local_point_light_falloff_and_holographic_scan() -> None:
    light = {"position": [-1, 1, 0.8], "color": "#ff0000", "radius": 1.6, "intensity": 6}
    spec = _pair(pointLights=[light])
    spec["materials"] = [{"id": "red", "color": "#aaaaaa"}, {"id": "blue", "color": "#aaaaaa"}]
    lit = _pixels(spec)
    assert lit[62, 72, 0] > 120
    assert lit[:, :, 1:].max() == 0
    assert not np.any(lit[:, 100:])
    spec["effects"] = {"bloom": 0, "hologram": ["blue"]}
    scanned = _pixels(spec)
    assert not np.any(scanned[:, :96])
    assert np.any(scanned[:, 96:])
    assert np.any(scanned != _pixels(dict(spec, time=0.24)))


def test_hologram_preserves_dark_body_and_bright_edge_at_high_emission() -> None:
    spec = _pair(hologram=["blue"])
    spec.update(
        meshes=[{"id": "block", "type": "sphere", "segments": 40}],
        materials=[{"id": "blue", "color": "#90ffff", "emission": 3}],
        objects=[
            {
                "id": "hero",
                "mesh": "block",
                "position": [0, 1, 0],
                "scale": [3, 3, 3],
                "material": "blue",
            }
        ],
    )
    image = _pixels(spec)
    center = image[52:76, 84:108, 2]
    assert np.median(center) < 155
    assert image[:, :, 2].max() > 210
    assert image[37:49, 90:102, 2].mean() > image[79:91, 90:102, 2].mean()
    assert np.any(image != _pixels(dict(spec, time=0.61)))


def test_fog_scatters_light_only_in_visible_volume() -> None:
    fog = {"density": 0.1, "color": "#000000"}
    light = {"position": [0, 1, 1], "radius": 0.6, "intensity": 8, "color": "#00ff33"}
    active = _pixels(_pair(fog=fog, pointLights=[light]))
    assert active[64, 96, 1] > 45
    assert active[10, 96, 1] == 0
    assert _pixels(_pair(pointLights=[light]))[64, 96, 1] == 0
    hidden = {**light, "position": [-1.2, 1, -1.2], "radius": 0.13}
    assert _pixels(_pair(fog=fog, pointLights=[hidden]))[:, :, 1].max() == 0


@pytest.mark.parametrize("kind", ["ribbon", "halo"])
def test_particle_arcs_are_bounded_reversible_and_layered(kind: str) -> None:
    field = {
        "center": [0, 1, 0],
        "size": [4, 2, 2],
        "velocity": [1, 0, 0],
        "count": 500,
        "color": "#ffeedd",
    }
    assert render_scene(_pair(particles=[field])) == render_scene(
        _pair(particles=[{**field, "kind": "mist"}])
    )
    curved = ParticleField.model_validate({**field, "kind": kind})
    points, _, opacity = _positions(curved, 1.25)
    assert opacity is not None and np.all((opacity >= 0) & (opacity <= 1))
    assert np.all(abs(points - curved.center) <= np.asarray(curved.size) / 2)
    assert np.ptp(points[:, 2]) > 1
    assert not np.array_equal(points, _positions(curved, 0)[0])
    reverse = curved.model_copy(update={"velocity": [-1, 0, 0]})
    np.testing.assert_array_equal(points, _positions(reverse, -1.25)[0])
    spec = _pair(particles=[curved.model_dump()])
    assert render_scene(spec) != render_scene({**spec, "time": 0.5})


def test_seeded_particles_use_world_depth_and_velocity() -> None:
    field = {
        "center": [-1, 1, -0.8],
        "size": [0.001, 0.001, 0.001],
        "count": 1,
        "radius": 0.08,
        "color": "#00ff00",
        "seed": 123,
    }
    assert render_scene(_pair(particles=[field])) == render_scene(_pair())
    near = {**field, "center": [-1, 1, 0.8]}
    assert _pixels(_pair(particles=[near]))[:, :, 1].max() > 140
    stream = {
        **field,
        "center": [0, 1, 0],
        "size": [3, 3, 1],
        "count": 180,
        "velocity": [0.2, 0.5, 0],
    }
    spec = _pair(particles=[stream], water={"level": 0, "wave": 0})
    before = deepcopy(spec)
    assert render_scene(spec) == render_scene(validate_scene(spec))
    assert spec == before
    assert render_scene(spec) != render_scene(dict(spec, time=0.5))
    assert render_scene(spec) == render_scene(dict(spec, time=30))


def test_particle_fragment_budget_rejects_large_near_fields() -> None:
    field = {
        "center": [0, 1, 3],
        "size": [0.1, 0.1, 0.1],
        "count": 120,
        "radius": 30,
        "color": "#ffffff",
    }
    with pytest.raises(ValueError, match="投影面积超限"):
        render_scene(_pair(particles=[field]))


@pytest.mark.parametrize(
    "effects",
    [
        {"bloom": 4},
        {"bloom": float("nan")},
        {"bloom": True},
        {"water": {"level": 0, "reflectivity": 1.1}},
        {"water": {"level": 0, "bounds": [5, -2, 4, 1]}},
        {"fog": {"color": "#111111", "density": -1}},
        {
            "particles": [
                {"center": [0, 0, 0], "size": [1, 1, 1], "color": "#112233", "count": 3000}
            ]
            * 3
        },
        {"pointLights": [{"position": [0, 0, 1], "radius": 5, "color": "#ffffff"}] * 9},
        {"hologram": ["unknown"]},
        {"hologram": ["red", "red"]},
        {"texture": "remote"},
    ],
)
def test_unknown_or_unbounded_effects_fail_closed(effects: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_scene(_pair(**effects))
