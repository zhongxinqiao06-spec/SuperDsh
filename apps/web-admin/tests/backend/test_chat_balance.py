"""离线检验参考窗口、材质隔离与复拍轮廓门槛，全部图片由合成几何得到。"""

import json
from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat import craft_balance, craft_reference
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene


def _spec() -> Record:
    return {
        "width": 384,
        "height": 224,
        "samples": 1,
        "effects": {},
        "camera": {"eye": [0, 0, 10], "target": [0, 0, 0], "fov": 50},
        "objects": [
            {
                "id": "block",
                "mesh": "cube",
                "material": "face",
                "position": [0, 0, 0],
                "scale": [6, 2, 0.5],
            }
        ],
        "materials": [{"id": "face", "color": "#C04433", "emission": 1.4}],
        "meshes": [{"id": "cube", "type": "box"}],
        "background": "#101010",
        "horizon": "#101010",
    }


def _task(log: dict[str, bytes], reference: bytes | None = None) -> CreativeSession:
    def reject(_: Record) -> Record:
        raise AssertionError("离线核色不得请求模型")

    return CreativeSession("合成色块", reject, reference, log.__setitem__)


_RECT = [300.0, 210.0, 900.0, 490.0]


def test_absent_or_uniform_reference_never_recolors() -> None:
    spec = _spec()
    output = BytesIO()
    Image.new("RGB", (384, 224), "gray").save(output, "PNG")
    for ref in (None, output.getvalue()):
        log: dict[str, bytes] = {}
        assert craft_reference.contour_window(ref, _RECT) == _RECT
        assert not craft_reference.profile(ref, _RECT, spec)
        assert craft_balance.reconcile(_task(log, ref), spec, spec, _RECT) is spec
        assert not log


@pytest.mark.parametrize(
    "scores,expected",
    [
        ([0.7, 0.71, 0.72, 0.73], 0),
        ([0.6, 0.72, 0.91, 0.7], 2),
        ([0.6, 0.61, 0.62, 0.99], 3),
    ],
)
def test_reference_windows_are_ranked_and_clipped(
    monkeypatch: pytest.MonkeyPatch, scores: list[float], expected: int
) -> None:
    seen = []

    def sample(_: bytes, box: list[float]) -> Record:
        seen.append(box)
        return {"bounds": [410, 150, 790, 530], "confidence": scores[len(seen) - 1]}

    monkeypatch.setattr(craft_reference, "silhouette", sample)
    result = craft_reference.contour_window(b"sample", [60, 20, 1120, 695])
    assert len(seen) == 4 and result == seen[expected] and seen[-1] == [0, 0, 1200, 700]


def test_high_confidence_off_subject_is_not_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    def sample(_: bytes, box: list[float]) -> Record:
        if box == _RECT:
            return {"bounds": _RECT, "confidence": 0.63}
        return {"bounds": [0, 0, 80, 40], "confidence": 1.0}

    monkeypatch.setattr(craft_reference, "silhouette", sample)
    assert craft_reference.contour_window(b"sample", _RECT) == _RECT


def test_low_confidence_profile_does_not_change_shot(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _spec()
    log: dict[str, bytes] = {}
    monkeypatch.setattr(craft_balance, "profile", lambda *_: {"confidence": 0.599, "error": 0.2})
    assert craft_balance.reconcile(_task(log, render_scene(spec)), spec, spec, _RECT) is spec
    assert not log


@pytest.mark.parametrize("delta,restore", [(0.034, False), (0.035, False), (0.036, True)])
def test_retake_restores_shape_only_past_tolerance(
    monkeypatch: pytest.MonkeyPatch, delta: float, restore: bool
) -> None:
    hero = _spec()
    world = deepcopy(hero)
    world["camera"]["fov"] = 53
    snapshot = deepcopy(world)

    def measured(_ref: bytes, _rect: list[float], candidate: Record) -> Record:
        return {
            "confidence": 0.8,
            "error": 0.2 if candidate["camera"] == hero["camera"] else 0.2 + delta,
        }

    monkeypatch.setattr(craft_balance, "profile", measured)
    log: dict[str, bytes] = {}
    final = craft_balance.reconcile(_task(log, render_scene(hero)), world, hero, _RECT)
    report = json.loads(log["balance.json"])
    assert final["camera"] == (hero if restore else world)["camera"]
    assert report.get("cameraRestored", False) == restore
    assert report["retake"] == pytest.approx(0.2 + delta)
    assert world == snapshot


def test_tiny_projection_skips_color_without_undoing_retake_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hero = _spec()
    world = deepcopy(hero)
    world["camera"]["fov"] = 65
    scores = iter([0.2, 0.4])
    monkeypatch.setattr(
        craft_balance, "profile", lambda *_: {"confidence": 0.9, "error": next(scores)}
    )
    monkeypatch.setattr(craft_balance, "_regions", lambda *_: (np.ones(47, dtype=bool), {}))
    log: dict[str, bytes] = {}
    result = craft_balance.reconcile(_task(log, render_scene(hero)), world, hero, _RECT)
    assert result["camera"] == hero["camera"] and world["camera"]["fov"] == 65
    assert result["materials"] == world["materials"]
    report = json.loads(log["balance.json"])
    assert report["cameraRestored"] and report["skipped"] and not report["steps"]


def test_reconcile_selects_lowest_real_error_without_geometry_edits() -> None:
    source = _spec()
    source["materials"][0]["opacity"] = 0.78
    target = deepcopy(source)
    target["materials"][0].update(color="#1AB8DD", gain=2.8)
    log: dict[str, bytes] = {}
    before = deepcopy(source)
    final = craft_balance.reconcile(_task(log, render_scene(target)), source, source, _RECT)
    review = json.loads(log["balance.json"])
    errors = [r["subject"] + r["distance"] for r in review["steps"]]
    assert 3 <= len(errors) <= 7 and errors[review["selected"]] == min(errors) < errors[0]
    assert source == before
    for field in ("meshes", "objects", "camera"):
        assert final[field] == source[field]
    assert final["materials"][0]["opacity"] == 0.78


@pytest.mark.parametrize("location", [[0, 3, 0], [0, 0, -2], [50, 0, 0]])
def test_shared_material_protected_even_behind_subject_or_offscreen(location: list[int]) -> None:
    hero = _spec()
    hero["materials"][0].update(gain=4.0, opacity=0.85)
    hero["effects"]["hologram"] = ["face"]
    full = deepcopy(hero)
    full["objects"].append({**full["objects"][0], "id": "other", "position": location})
    mask, groups = craft_balance._regions(full, {"block"})
    assert "face" not in groups and mask.sum() >= 64
    target = np.full((len(mask), 3), 20.0)
    original = deepcopy(full)
    assert craft_balance._refine(full, target * 4, target, mask, groups) == original
    assert craft_balance._layers(full, hero, target, mask, groups) == original
    assert full == original


def test_hidden_layer_loses_duplicate_gain_but_keeps_transmission() -> None:
    spec = _spec()
    spec["materials"][0].update(gain=4.0, opacity=0.72)
    spec["effects"]["hologram"] = ["face"]
    spec["materials"].append({"id": "back", "color": "#AABBCC", "opacity": 0.23, "gain": 5.0})
    spec["objects"].append(
        {**spec["objects"][0], "material": "back", "id": "hidden", "position": [0, 0, -1]}
    )
    before = deepcopy(spec)
    mask, groups = craft_balance._regions(spec, {"block", "hidden"})
    assert not groups["back"].any()
    target = np.zeros((len(mask), 3))
    target[: len(target) // 2] = [80, 30, 255]
    target[len(target) // 2 :] = [12, 218, 56]
    revised = craft_balance._layers(spec, spec, target, mask, groups)
    face, back = revised["materials"]
    assert face["color"] == "#501eff" and face["surface"]["color"] == "#0cda38"
    assert face["gain"] == 2.0 and face["opacity"] == 0.72
    assert back == {**spec["materials"][1], "gain": 1.0}
    assert spec == before


def test_occluded_hero_pixels_cannot_supply_color() -> None:
    hero = _spec()
    scene = deepcopy(hero)
    scene["materials"].append({"id": "solid", "color": "#00BBFF"})
    scene["objects"].append(
        {**hero["objects"][0], "id": "front", "position": [0, 0, 2], "material": "solid"}
    )
    mask, groups = craft_balance._regions(scene, {"block"})
    assert not mask.any() and not groups["face"].any() and groups["solid"].sum() > 48
    log: dict[str, bytes] = {}
    assert craft_balance.reconcile(_task(log, render_scene(hero)), scene, hero, _RECT) is scene
    assert not log


@pytest.mark.parametrize("protect", ["small", "label"])
def test_gain_does_not_change_tiny_or_labeled_surfaces(protect: str) -> None:
    spec = _spec()
    if protect == "label":
        spec["materials"][0]["surface"] = {"kind": "label", "color": "#11FF77"}
    size = 31 if protect == "small" else 170
    pixels = np.full((size, 3), 30.0)
    mask = np.ones(size, dtype=bool)
    before = deepcopy(spec)
    assert craft_balance._refine(spec, pixels, pixels * 3, mask, {"face": mask}) == before


@pytest.mark.parametrize("original,expected", [(31.0, 32.0), (0.063, 0.0625)])
def test_refine_caps_gain_and_updates_both_surface_colors(original: float, expected: float) -> None:
    spec = _spec()
    spec["materials"][0].update(gain=original, surface={"kind": "gradient", "color": "#AA8833"})
    mask = np.ones(180, dtype=bool)
    bright = np.tile(np.array([[200.0, 220.0, 90.0]]), (180, 1))
    dark = np.tile(np.array([[24.0, 44.0, 18.0]]), (180, 1))
    source, target = (dark, bright) if original > 1 else (bright, dark)
    changed = craft_balance._refine(spec, source, target, mask, {"face": mask})
    material = changed["materials"][0]
    assert material["gain"] == expected and material["color"] != "#C04433"
    assert material["surface"]["color"] != "#AA8833" and spec["materials"][0]["gain"] == original
