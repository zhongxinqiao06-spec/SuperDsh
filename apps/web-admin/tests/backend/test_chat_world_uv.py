"""静止材质空间在 CPU 采样、漫游顶点、独立实例与焊接域之间保持一致。"""

from base64 import b64decode

import numpy as np
import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.scene_geometry import prepare_rest
from toolkits.studio_chat.surfaces import prepare_surfaces, shade_surfaces


def _spec(kind: str, pattern: str = "stripes") -> Record:
    meshes: Record = {
        "lathe": dict(profile=[[0.2, 1], [5.5, 4], [3.6, 9.7], [0.12, 10.6]]),
        "loft": dict(sections=[[0, y, 0, 1.2, 0.9] for y in (1, 4, 8, 10.6)], axis=[1, 0, 0]),
        "tube": dict(path=[[0, y, 0] for y in (1, 4, 8, 10.6)], radius=1.5),
    }
    return dict(
        width=192,
        height=112,
        camera=dict(eye=[0, 0, 32], target=[0, 0, 0]),
        materials=[
            dict(
                id="paint",
                color="#000000",
                surface=dict(kind=pattern, color="#ffffff", fill=0.5, density=1, repeat=[1, 9]),
            )
        ],
        meshes=[
            dict(id="curve", type=kind, segments=16, **meshes[kind]),
            dict(id="block", type="box"),
        ],
        objects=[
            dict(
                id="first",
                mesh="curve",
                material="paint",
                position=[6, 1, 0],
                rotation=[0, 0, 90],
                scale=[1.2, 1.5, 0.7],
            ),
            dict(id="flat", mesh="block", material="paint", position=[10, 0, 0]),
        ],
    )


def _vertices(spec: Record) -> np.ndarray:
    compiled = compile_scene(spec, (192, 112))
    return np.frombuffer(b64decode(str(compiled["vertices"])), "<f4").reshape(-1, 9)


@pytest.mark.parametrize("kind", ["lathe", "loft", "tube"])
def test_nine_cycles_follow_true_height_even_where_normal_turns(kind: str) -> None:
    spec = _spec(kind)
    scene, geo = prepare_rest(spec)
    vertices = _vertices(spec)
    shell = vertices[vertices[:, 8] == 0]
    # 局部 +Y 绕 Z 转 90 度后指向世界 -X。所有曲面采样点都要按这一高度插值。
    np.testing.assert_allclose(shell[:, 7], ((6 - shell[:, 0]) / 1.5 - 1) / 9.6, atol=2e-6)
    top = vertices[(vertices[:, 8] == 1) & (vertices[:, 4] > 0.99)]
    assert len(top) > 0
    np.testing.assert_allclose(top[:, 7], 0.5 - top[:, 2])
    t = np.arange(18, dtype=np.float32) / 18
    points = np.zeros((19, 3), np.float32)
    points[:-1, 0] = 6 - (1 + 9.6 * t) * 1.5
    points[:-1, 1] = 1
    points[-1] = [10, 0.5, 0]
    normals = np.zeros_like(points)
    normals[:9, 0] = -1
    normals[9:-1, 2] = 1
    normals[-1, 1] = 1
    owners = np.zeros(len(points), np.int32)
    owners[-1] = 1
    for rest in (None, geo):
        colors, _ = shade_surfaces(
            prepare_surfaces(scene, rest),
            points,
            normals,
            owners,
            np.zeros_like(points),
            np.zeros((len(points), 1), np.float32),
            footprint=np.full(len(points), 0.105, np.float32),
            view=normals,
        )
        # 曲面平顶和侧面都交替取背景与墨色。盒顶仍沿 Z 采样，像素足迹跨 0.945 周期。
        np.testing.assert_allclose(colors[:-1, 0], [0, 1] * 9, atol=1e-5)
        assert colors[-1, 0] == pytest.approx(0.5 / (0.105 * 9))


@pytest.mark.parametrize("pattern", ["grain", "dots", "grid"])
def test_cropped_pattern_uses_the_same_local_units_on_both_backends(pattern: str) -> None:
    spec = _spec("lathe", pattern)
    scene, geo = prepare_rest(spec)
    paint = prepare_surfaces(scene, geo)[0]
    np.testing.assert_allclose(paint.scale[0], [11 * 1.2, 9.6 * 1.5, 11 * 0.7], atol=1e-5)
    np.testing.assert_allclose(paint.scale[1], [1, 1, 1])
    vertices = _vertices(spec)
    assert vertices[:, 6:8].min() >= -1e-5 and vertices[:, 6:8].max() <= 1 + 1e-5


def test_stitched_sections_keep_one_normalized_phase() -> None:
    spec = _spec("loft")
    spec["meshes"][0].update(sections=[[0, y, 0, 0.6, 0.4] for y in range(4)])
    spec["objects"] = [
        dict(id=k, mesh="curve", material="paint", position=[0, 3 * i, 0])
        for i, k in enumerate(("lower", "upper"))
    ]
    spec["seams"] = [dict(left="lower", leftEnd="end", right="upper", rightEnd="start")]
    scene, geo = prepare_rest(spec)
    vertices = _vertices(spec)
    join = vertices[np.isclose(vertices[:, 1], 3)]
    assert set(join[:, 8]) == {0, 1}
    np.testing.assert_allclose(vertices[:, 7], vertices[:, 1] / 6, atol=1e-6)
    layer = prepare_surfaces(scene, geo)[0]
    assert layer.objects[0] == layer.objects[1]
    assert layer.scale[layer.objects[0], 1] == pytest.approx(6)
