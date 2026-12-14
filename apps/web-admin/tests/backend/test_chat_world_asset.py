"""局部原型应保留真实包络、材料细节与连通性，在分支并发时可确定性重放。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.workspace import encode
from toolkits.studio_chat.world_asset import compile_asset
from toolkits.studio_chat.world_asset_shapes import face_count


def _compile(parts: list[Record], **overrides: object) -> Record:
    params: Record = {
        "origin": [1, 2, 3],
        "prefix": "kit",
        "size": [7, 5, 1],
        "triangles": 12000,
        "objects": 30,
        "meshes": 16,
        "materials": 12,
    }
    params.update(overrides)
    return compile_asset(
        {
            "materials": [
                {
                    "id": "m",
                    "color": "#754442",
                    "surface": {"kind": "grid", "color": "#ffee99", "emission": 2},
                }
            ],
            "parts": parts,
        },
        **params,
    )


def _verify(asset: Record) -> np.ndarray:
    _, geo = prepare_rest(
        {**asset, "width": 96, "height": 96, "camera": {"eye": [0, 0, 10], "target": [0, 0, 0]}}
    )
    np.testing.assert_allclose(geo.triangles.min(axis=(0, 1)), [-2.5, -0.5, 2.5], atol=1e-5)
    np.testing.assert_allclose(geo.triangles.max(axis=(0, 1)), [4.5, 4.5, 3.5], atol=1e-5)
    assert all(
        row["id"].startswith("kit.") for k in ["materials", "meshes", "objects"] for row in asset[k]
    )
    library = {row["id"]: face_count(row) for row in asset["meshes"]}
    assert sum(library[o["mesh"]] for o in asset["objects"]) == len(geo.triangles)
    return geo.triangles


@pytest.mark.parametrize(
    "kind", ["box", "roof", "cone", "sphere", "cylinder", "torus", "lathe", "loft", "tube"]
)
def test_asset_transform_count(kind: str) -> None:
    p: Record = {"kind": kind, "id": "p", "mat": "m", "center": [2, 3, -1]}
    if kind == "loft":
        p.update(
            axis="z", sections=[[0, 0, 0, 0, 0], [1, 0.3, 0.4, 0.7, 0.4], [1.8, 0.6, 0.6, 0.2, 0.1]]
        )
    elif kind == "tube":
        p.update(path=[[0, 0, 0], [1, 1, 1]], radius=0.24)
    elif kind == "lathe":
        p.update(profile=[[0, 0], [1, 0], [0.5, 1], [0, 1]])
    else:
        p.update(size=[1, 2, 3])
    plain = _verify(_compile([p]))
    tipped = _verify(_compile([{**p, "rotation": [7, 22, 41]}]))
    assert len(plain) == len(tipped)


def test_repeated_modular_assets_and_limits() -> None:
    parts: list[Record] = [
        {"id": "beam", "mat": "m", "kind": "box", "size": [2, 1, 2], "count": 6, "step": [0, 0, 3]}
    ]
    frozen = deepcopy(parts)
    asset = _compile(parts, meshes=1, objects=6, triangles=72)
    assert len(_verify(asset)) == 72 and len(asset["meshes"]) == 1
    assert asset["materials"][0]["surface"]["emission"] == 2
    with ThreadPoolExecutor(max_workers=2) as pool:
        copies = list(pool.map(lambda _: encode(_compile(parts)), range(4)))
    assert all(encode(asset) == b for b in copies)
    assert parts == frozen
    with pytest.raises(ValueError, match="限 71"):
        _compile(parts, triangles=71)
    with pytest.raises(ValueError, match="展开后"):
        _compile(parts, objects=5)
    with pytest.raises(ValueError, match="非零"):
        _compile([{**parts[0], "step": [0, 0, 0]}])


def test_mirrored_fork_stays_closed_after_fit() -> None:
    parts: list[Record] = [
        {
            "kind": "loft",
            "axis": "z",
            "id": "stem",
            "mat": "m",
            "sections": [[0, -2, 0, 0.23, 0.23], [0, -1, 0, 0.25, 0.25], [0, 0, 0, 0.25, 0.25]],
        },
        {
            "kind": "loft",
            "axis": "z",
            "id": "arm",
            "mat": "m",
            "mirror": "x",
            "sections": [[0, 0, 0, 0.18, 0.18], [1, 1, 0, 0.14, 0.14], [1.3, 1.8, 0.15, 0, 0]],
        },
    ]
    asset = _compile(parts)
    assert len(asset["objects"]) == 3
    triangles = _verify(asset)
    # 边界不能漏面或重叠。对闭合的单一零亏格网格还要核验欧拉特征数。
    vertices, indices = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    faces = indices.reshape(-1, 3)
    edges = np.sort(np.stack((faces, np.roll(faces, -1, axis=1)), axis=2).reshape(-1, 2), axis=1)
    distinct, counts = np.unique(edges, axis=0, return_counts=True)
    assert (counts == 2).all()
    assert len(vertices) - len(distinct) + len(faces) == 2


def test_limits_preserve_control_points_and_identity() -> None:
    profile = [[0, 0, 0, 0.2, 0.2], [1, 1, 0, 0.4, 0.4], [2, 2, 0, 0, 0]]
    p: Record = {
        "kind": "loft",
        "mat": "m",
        "id": "stem",
        "sections": profile,
        "segments": 48,
        "steps": 8,
    }
    asset = _compile([p], triangles=128)
    assert len(_verify(asset)) <= 128 and asset["meshes"][0]["sections"] == profile
    with pytest.raises(ValueError, match="重复"):
        _compile([p, p])
    with pytest.raises(ValueError, match="材质"):
        _compile([{**p, "mat": "other.m"}])
    with pytest.raises(ValueError, match="网格"):
        _compile([p, {**p, "id": "root", "kind": "box", "size": [1, 1, 1]}], meshes=1)
    with pytest.raises(ValueError, match="有限数"):
        _compile([p], origin=[0, 0, float("nan")])
    with pytest.raises(ValueError):
        _compile([p], prefix="../private")
