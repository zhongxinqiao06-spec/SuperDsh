"""静态制网缓存的局部失效、输出独立性、重复预算与并发隔离。"""

import asyncio
from copy import deepcopy
from unittest.mock import patch

import numpy as np
import pytest

from toolkits.studio_chat import scene_geometry as geo
from toolkits.studio_chat import scene_mesh_cache
from toolkits.studio_chat.creative_session import Record


def _scene() -> Record:
    return {
        "width": 128,
        "height": 128,
        "camera": {"eye": [0, 0, 5], "target": [0, 0, 0]},
        "meshes": [
            {"id": "piece", "type": "sphere", "segments": 12},
            {"id": "block", "type": "box"},
        ],
        "materials": [{"id": "clay", "color": "#a3a3a3"}],
        "objects": [
            {"id": "a", "mesh": "piece", "material": "clay", "position": [1, 0, 0]},
            {
                "id": "b",
                "mesh": "block",
                "material": "clay",
                "position": [0, 0, 0],
                "scale": [1.5, 2.5, 3],
                "rotation": [24, 56, 78],
            },
        ],
    }


def _equal(left: geo.Geometry, right: geo.Geometry) -> None:
    for a, b in (
        (left.triangles, right.triangles),
        (left.normals, right.normals),
        (left.owner, right.owner),
    ):
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()
        assert not np.shares_memory(a, b)


def test_cache_ignores_ids_and_render_state_but_tracks_geometry() -> None:
    spec = _scene()
    baseline = geo.prepare_rest(spec)[1]
    with (
        geo.geometry_cache(),
        patch.object(geo, "_build", wraps=geo._build) as build,
        patch.object(geo, "_rotation", wraps=geo._rotation) as transform,
    ):
        scene, geo1 = geo.prepare_rest(spec)
        _equal(baseline, geo1)
        geo1.triangles.fill(-8)
        geo1.normals.fill(-4)
        geo1.owner.fill(50)
        scene.objects[0].position[0] = 999
        spec["meshes"][0]["id"] = "renamed"
        spec["objects"][0]["mesh"] = "renamed"
        spec["camera"]["eye"] = [1, 3, 7]
        spec["materials"][0]["color"] = "#ffeeee"
        with geo.geometry_cache():
            scene, geo2 = geo.prepare_rest(spec)
        assert scene.camera.eye == [1, 3, 7] and scene.materials[0].color == "#ffeeee"
        _equal(baseline, geo2)
        assert build.call_count == transform.call_count == 2
        for i, field in enumerate(("position", "scale", "rotation")):
            spec["objects"][1][field][1] += 0.125
            geo.prepare_rest(spec)
            assert build.call_count == 2 and transform.call_count == 3 + i
        spec["meshes"][0]["segments"] += 2
        geo.prepare_rest(spec)
        assert build.call_count == 3 and transform.call_count == 6
        spec["objects"].reverse()
        changed = geo.prepare_rest(spec)[1]
        assert transform.call_count == 6
    _equal(geo.prepare_rest(spec)[1], changed)


def test_animation_and_expanded_arrays_are_live_on_a_cache_hit() -> None:
    spec = _scene()
    spec["arrays"] = [{**spec["objects"].pop(), "count": 2, "step": [1, 0, 0]}]
    spec["motions"] = [{"type": "rigid", "period": 2, "objects": ["b"], "travel": [1, 2, 0]}]
    with geo.geometry_cache(), patch.object(geo, "_build", wraps=geo._build) as build:
        still = geo.prepare_rest(spec)[1]
        frame = geo.prepare(spec)[1]
        spec["time"] = 0.5
        moved = geo.prepare(spec)[1]
        assert not np.array_equal(frame.triangles, moved.triangles)
        _equal(still, geo.prepare_rest(spec)[1])
        spec["arrays"][0]["step"] = [1, 2, 0]
        shifted = geo.prepare(spec)[1]
        assert not np.array_equal(moved.triangles, shifted.triangles)
        assert build.call_count == 2
        spec["motions"][0]["objects"] = ["missing"]
        with pytest.raises(ValueError):
            geo.prepare(spec)
    spec["motions"][0]["objects"] = ["b"]
    _equal(geo.prepare(spec)[1], shifted)


def test_warm_geometry_never_bypasses_per_scene_limits() -> None:
    spec = _scene()
    spec["meshes"][0]["segments"] = 64
    with geo.geometry_cache():
        geo.prepare_rest(spec)
        with pytest.raises(ValueError, match="摄影机"):
            geo.prepare_rest({**spec, "camera": {"eye": [0, 0, 1], "target": [0, 0, 1]}})
        extra = [{**spec["meshes"][0], "id": f"alias{i}"} for i in range(12)]
        with pytest.raises(ValueError, match="网格面数"):
            geo.prepare_rest({**spec, "meshes": spec["meshes"] + extra})
        extra = [{**spec["objects"][0], "id": f"copy{i}"} for i in range(12)]
        with pytest.raises(ValueError, match="实例展开后面数"):
            geo.prepare_rest({**spec, "objects": spec["objects"] + extra})


def test_cache_limits_and_exception_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = _scene()
    monkeypatch.setattr(scene_mesh_cache, "_MAX_ENTRIES", 3)
    with geo.geometry_cache():
        live = scene_mesh_cache.current_cache()
        assert live is not None
        geo.prepare_rest(spec)
        assert len(live.entries) == 3
    monkeypatch.setattr(scene_mesh_cache, "_MAX_BYTES", 3000)
    with pytest.raises(RuntimeError, match="cancel"), geo.geometry_cache():
        live = scene_mesh_cache.current_cache()
        assert live is not None
        geo.prepare_rest(spec)
        assert 0 < live.size <= 3000
        raise RuntimeError("cancel")
    assert live is not None
    assert not live.entries and live.size == 0 and scene_mesh_cache.current_cache() is None
    with geo.geometry_cache():
        new = scene_mesh_cache.current_cache()
        assert new is not None and not new.entries and new is not live


async def test_inherited_tasks_do_not_share_cached_arrays() -> None:
    spec = _scene()
    with geo.geometry_cache():
        geo.prepare_rest(spec)
        outer = scene_mesh_cache.current_cache()
        assert outer is not None

        def check() -> None:
            assert scene_mesh_cache.current_cache() is None
            with geo.geometry_cache():
                nested = scene_mesh_cache.current_cache()
                assert nested is not None and nested is not outer and not nested.entries
                geo.prepare_rest(deepcopy(spec))
                assert nested.entries
            assert not nested.entries and scene_mesh_cache.current_cache() is None

        async def worker() -> None:
            check()

        await asyncio.gather(worker(), asyncio.to_thread(check))
        assert scene_mesh_cache.current_cache() is outer and outer.entries
