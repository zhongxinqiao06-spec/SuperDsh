"""小画幅合成投影与曲面阵列。压低预算触发分带，避免分配大幅图像。"""

import numpy as np
import pytest

from toolkits.studio_chat import scene_raster as scan
from toolkits.studio_chat.craft_sculpt import _component
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import _rotation


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "mask", [None, [False, True, True, False, True], [True, False, True, True, False], [False] * 5]
)
def test_scanline_matches_unbounded_depth_and_original_ids(
    monkeypatch: pytest.MonkeyPatch, reverse: bool, mask: list[bool] | None
) -> None:
    # 首面完全离屏，第二张沿像素中心的亚像素薄片，第三张穿过条带交界，第四张与第二张重叠。
    t = np.asarray(
        [
            [[-9, 0, 5], [-1, 35, 5], [-2, 49, 5]],
            [[-2, -2, 1], [69, 69, 2], [70, 70.001, 2]],
            [[64.5, 0.4999, 2], [64.5, 0.5, 2], [0.5, 64.5, 3]],
            [[0.5, 0.5, 4], [66, 65, 3], [65, 66, 3]],
            [[15, 8.5, 1], [30, 8.5, 1], [17, 19, 1]],
        ],
        dtype=np.float32,
    )
    if reverse:
        t = t[:, ::-1]
    solid = np.array(mask) if mask is not None else None
    depth, face = scan._raster(t, 65, 65, solid)
    low, dims = scan._boxes(t, 65, 65)
    old = dims.copy()
    limit = int((dims[:, 0] * dims[:, 1]).sum() * 0.6)
    monkeypatch.setattr(scan, "_MAX_CANDIDATES", limit)
    monkeypatch.setattr(scan, "_BATCH", 97)
    ids, start, size = scan._strips(t, low, dims)
    assert 0 not in ids and size[:, 1].max() == 8
    assert (size[:, 0] * size[:, 1]).sum() < limit
    assert np.all(start >= low[ids]) and np.all(start + size <= low[ids] + dims[ids])
    assert np.array_equal(old, dims)
    d, f = scan._raster(t, 65, 65, solid)
    np.testing.assert_array_equal(depth, d)
    np.testing.assert_array_equal(face, f)
    if mask is None:
        assert {2, 3, 4}.issubset(set(f.tolist()))
    elif any(mask):
        assert set(f[f >= 0].tolist()) <= set(np.flatnonzero(mask))
    else:
        assert np.all(f == -1)


def test_dense_diagonals_coalesce_without_changing_pixel_ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    triangles = np.array(
        [
            [[0, 0, 1], [62, 63, 1], [60, 64, 1]],
            [[0, 0, 2], [64, 62, 2], [61, 64, 2]],
        ],
        np.float32,
    )
    expected = scan._raster(triangles, 64, 64)
    low, dims = scan._boxes(triangles, 64, 64)
    monkeypatch.setattr(scan, "_MAX_CANDIDATES", 4800)
    monkeypatch.setattr(scan, "_BATCH", 10)
    indices, _, sizes = scan._strips(triangles, low, dims)
    assert len(indices) <= 10 and sizes[:, 1].max() == 16
    for source, result in zip(expected, scan._raster(triangles, 64, 64), strict=True):
        np.testing.assert_array_equal(result, source)


@pytest.mark.parametrize("budget,batch", [(1900, 100), (3300, 5), (2120, 100)])
def test_excessive_coverage_or_strips_rejected_even_when_masked(
    monkeypatch: pytest.MonkeyPatch, budget: int, batch: int
) -> None:
    monkeypatch.setattr(scan, "_MAX_CANDIDATES", budget)
    monkeypatch.setattr(scan, "_BATCH", batch)
    with pytest.raises(ValueError, match="过度重叠"):
        scan._raster(
            np.array([[[0, 0, 1], [64, 0, 1], [0, 64, 1]]], np.float32), 64, 64, np.array([False])
        )


def _patch(**options: object) -> Record:
    base = {"camera": dict(eye=[0, 0, 20], target=[0, 0, 0], fov=90)}
    part: Record = dict(
        id="leaf",
        material="m",
        kind="patch",
        grid=[[[600 + x, 340 + y, 0] for x in (0, 10, 20)] for y in (0, 10, 20)],
    )
    return _component(base, {**part, **options})


_ORBIT = dict(axis="z", center=[600, 350, 0], count=4)


def test_patch_rotates_about_centroid_then_repeats() -> None:
    part = _patch(rotation=[30, 0, 0], count=4, orbit=_ORBIT)
    assert part == _patch(rotation=[30, 0, 0], orbit=_ORBIT)
    assert len(part["objects"]) == 4
    assert len(part["meshes"]) == 1
    np.testing.assert_allclose(np.mean(part["meshes"][0]["grid"], axis=(0, 1)), 0, atol=1e-6)
    second = part["objects"][1]
    np.testing.assert_allclose(second["position"], [0, 20 / 35, 0], atol=1e-6)
    np.testing.assert_allclose(
        _rotation(second["rotation"]), _rotation([0, 0, 90]) @ _rotation([30, 0, 0]), atol=1e-6
    )
    line = _patch(rotation=[0, 10, 0], count=3, step=[35, 70, 105])["arrays"][0]
    assert line["rotation"] == [0, 10, 0] and line["count"] == 3
    np.testing.assert_allclose(line["step"], [2, -4, 6], atol=1e-6)


@pytest.mark.parametrize(
    "options",
    [
        dict(orbit=_ORBIT, count=5),
        dict(
            orbit=_ORBIT,
            count=4.0,
        ),
        dict(orbit=_ORBIT, step=[2, 0, 0]),
        dict(count=1, step=[1, 2, 3]),
        dict(count=4),
        dict(count=3, step=[0, 0, 0]),
        dict(count=3, step=[True, 0, 0]),
        dict(rotation=[0, 3601, 0]),
        dict(rotation=[True, 0, 0]),
        dict(rotation=[0, 0]),
    ],
)
def test_conflicting_or_invalid_transforms_rejected(options: Record) -> None:
    with pytest.raises(ValueError):
        _patch(**options)
