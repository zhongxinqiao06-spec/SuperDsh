"""双边控制线兜底只恢复横轴，保留站位、宽度与装配引用，真实编译封边曲面。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_rail import loft_rail, recover_rails
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_patch import patch_mesh


def _rail(key: str = "panel") -> Record:
    return dict(
        id=key,
        kind="rail",
        material="ink",
        camber=0.2,
        thickness=0.08,
        steps=6,
        edges=[
            [[-w, 3 * i, 0.5 * i], [w, 3 * i, 0.5 * i]] for i, w in enumerate((2, 1.5, 0.9, 0.5))
        ],
    )


@pytest.mark.parametrize("fault", ["flipped", "parallel"])
def test_recovered_stations_preserve_width_and_center_and_compile_to_closed_shell(
    fault: str,
) -> None:
    raw: Record = {"pieces": [_rail()]}
    edges = raw["pieces"][0]["edges"]
    if fault == "flipped":
        edges[1].reverse()
    else:
        edges[1] = [[0, 1.5, 0.25], [0, 4.5, 0.75]]
    saved = deepcopy(raw)
    with pytest.raises(ValueError):
        loft_rail(raw["pieces"][0])
    fixed = recover_rails(raw)["pieces"][0]
    assert raw == saved
    old, new = np.asarray(edges), np.asarray(fixed["edges"])
    np.testing.assert_allclose(old.mean(axis=1), new.mean(axis=1))
    np.testing.assert_allclose(
        np.linalg.norm(old[:, 1] - old[:, 0], axis=1), np.linalg.norm(new[:, 1] - new[:, 0], axis=1)
    )
    patch = loft_rail(fixed)
    faces, normals = patch_mesh(patch["grid"], patch["steps"], patch["thickness"])
    assert np.isfinite(faces).all()
    np.testing.assert_allclose(np.linalg.norm(normals, axis=2), 1, atol=1e-6)
    # 真实网格中每条无向边必须被恰好两个三角面共享，包含双层薄壳的封边。
    ids = np.unique(faces.reshape(-1, 3), axis=0, return_inverse=True)[1].reshape(-1, 3)
    pairs = np.stack((ids, np.roll(ids, -1, axis=1)), axis=-1).reshape(-1, 2)
    assert np.all(np.unique(np.sort(pairs, axis=1), axis=0, return_counts=True)[1] == 2)


def test_valid_rails_other_parts_and_copy_metadata_remain_independent() -> None:
    good = {**_rail("good"), "count": 3, "step": [5, 0, 0]}
    bad = {**_rail("bad"), "orbit": {"axis": "z", "center": [0, 0, 0], "count": 4, "sweep": 360}}
    bad["edges"][2].reverse()
    other = {"kind": "box", "id": "block", "size": [1, 2, 3]}
    raw: Record = {"pieces": [good, bad, other], "materials": [{"id": "ink", "color": "#abc123"}]}
    saved = deepcopy(raw)
    result = recover_rails(raw)
    a, b, c = result["pieces"]
    assert a == good and c == other and b["edges"] != bad["edges"]
    assert {**b, "edges": bad["edges"]} == bad
    a["edges"][0][0][0] += 1
    b["orbit"]["center"][0] += 1
    c["size"][0] += 1
    result["materials"][0]["id"] = "edited"
    assert raw == saved


@pytest.mark.parametrize("fault", ["no-width", "no-direction", "all-parallel"])
def test_unrecoverable_stations_reject_whole_batch_without_mutating_source(fault: str) -> None:
    batch = [_rail(f"strip{i}") for i in range(12)]
    for part in batch:
        part["edges"][1].reverse()
    edges = batch[-1]["edges"]
    if fault == "no-width":
        edges[-1][1] = list(edges[-1][0])
    elif fault == "no-direction":
        edges[0] = deepcopy(edges[1])
    else:
        batch[-1]["edges"] = [[[0, i - 0.25, 0], [0, i + 0.25, 0]] for i in range(4)]
    raw = {"pieces": batch}
    saved = deepcopy(raw)
    with pytest.raises(ValueError, match="有效宽度|横向信息"):
        recover_rails(raw)
    assert raw == saved


def test_no_op_is_not_counted_as_a_repair() -> None:
    with pytest.raises(ValueError, match="没有可恢复"):
        recover_rails({"pieces": [_rail()]})
