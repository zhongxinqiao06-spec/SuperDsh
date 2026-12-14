"""仅使用合成场景，独立核验画板逆投影、装配等比变换、修订隔离与程序材质。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.art_framing import Subject, frame_subject, locked_parts
from toolkits.studio_chat.art_project import assemble, revise
from toolkits.studio_chat.art_projection import Projection, compile_layer
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.scene_geometry import Scene, prepare
from toolkits.studio_chat.scene_raster import project
from toolkits.studio_chat.surface_types import Surface
from toolkits.studio_chat.surfaces import prepare_surfaces, shade_surfaces


def _assembly() -> Record:
    return {
        "width": 240,
        "height": 140,
        "camera": {"eye": [1, 2, 8], "target": [0, 0, 0], "fov": 48},
        "materials": [{"id": "paint", "color": "#334466"}],
        "meshes": [{"id": "block", "type": "box"}],
        "objects": [
            {
                "id": "base",
                "mesh": "block",
                "material": "paint",
                "position": [0, -0.5, 0],
                "scale": [2, 1, 0.8],
                "rotation": [0, 20, 0],
            }
        ],
        "arrays": [
            {
                "id": "parts",
                "mesh": "block",
                "material": "paint",
                "position": [-0.6, 0.2, 0],
                "scale": [0.2, 0.4, 0.25],
                "step": [0.6, 0, 0],
                "count": 3,
                "rowStep": [0, 0.4, -0.1],
                "rows": 2,
            }
        ],
    }


@pytest.mark.parametrize("eye", [[0, 0, 10], [2, -3, 7], [0, 7, 0], [0, -7, 0]])
def test_inverse_projection_matches_renderer_rays_at_pixel_centres(eye: list[int]) -> None:
    spec = _assembly()
    spec["camera"]["eye"] = eye
    scene, geometry = prepare(spec)
    plane = Projection(scene.camera)
    frame = project(scene, geometry)
    np.testing.assert_allclose(
        plane.world([600, 350, float(np.linalg.norm(eye))]), [0, 0, 0], atol=2e-6
    )
    for x, y, depth in ((0, 0, 2.0), (174, 85, 9.5), (239, 139, 24.0)):
        # 240×140 渲染目标的像素中心与 1200×700 画板各轴相差五倍。
        ray = frame.rays(np.array([y * frame.width + x], np.int32))[0]
        world = plane.world([5 * x + 2.5, 5 * y + 2.5, depth])
        np.testing.assert_allclose(world, frame.eye + depth * ray, atol=4e-6)
    with pytest.raises(ValueError):
        plane.world([600, 350, 0])


def test_compile_reuses_primitives_and_scales_each_loft_section_at_its_depth() -> None:
    spec = _assembly()
    spec["camera"] = {"eye": [0, 0, 10], "target": [0, 0, 0], "fov": 90}
    common = {"material": "paint", "kind": "box", "size": [70, 35, 7]}
    payload = {
        "pieces": [
            {**common, "id": "first", "at": [600, 350, 10]},
            {**common, "id": "row", "at": [600, 350, 5], "step": [70, 35, 2], "count": 2},
            {
                "kind": "loft",
                "material": "paint",
                "id": "wide",
                "points": [[600, 350, 5, 35, 7], [670, 350, 10, 35, 7]],
            },
            {
                "kind": "tube",
                "material": "paint",
                "id": "line",
                "points": [[600, 350, 5], [530, 350, 5]],
                "radius": 7,
            },
            {
                "kind": "torus",
                "material": "paint",
                "id": "ring",
                "at": [600, 350, 10],
                "size": [70, 70, 14],
            },
        ]
    }
    before = deepcopy((spec, payload))
    parts = compile_layer(spec, payload)
    assert (spec, payload) == before
    assert parts["objects"][0]["mesh"] == parts["arrays"][0]["mesh"] == "block"
    assert parts["objects"][0]["position"] == [0, 0, 0]
    assert parts["objects"][0]["scale"] == [2, 1, 0.2]
    assert parts["arrays"][0]["step"] == [1, -0.5, -2]
    loft, tube, ring = parts["meshes"]
    assert loft["sections"] == [[0, 0, 0, 0.5, 0.1], [2, 0, -5, 1, 0.2]]
    assert tube["path"] == [[0, 0, 0], [-1, 0, 0]] and tube["radius"] == 0.1
    assert ring["tube"] == pytest.approx(0.1)
    assert parts["objects"][-1]["rotation"] == [90, 0, 0]
    assert prepare(assemble(spec, parts))[1].triangles.size > 0


@pytest.mark.parametrize(
    "invalid",
    [
        {"kind": "tube", "points": [[1, 2, 3], [2, 3, 4]]},
        {"kind": "tube", "points": [[1, 2, 3], [2, 3, 4]], "radius": 2, "rotation": [0, 0, 0]},
        {"kind": "loft", "points": [[1, 2, 3], [4, 5, 6]]},
        {"kind": "sphere", "at": [600, 350, 1], "size": [10, 10, 0]},
        {"kind": "box", "at": [0, 0, -1], "size": [1, 1, 1]},
        {"kind": "box", "at": [0, 0, 1], "size": [1, 1, 1], "count": 2},
        {"kind": "box", "at": [0, 0, 1], "size": [1, 1, 1], "step": [1, 0, 0]},
        {"kind": "box", "at": [0, 0, 1], "size": [1, 1, float("nan")]},
        {"kind": "cone", "at": [0, 0, 1], "size": [1, 1, 1], "segments": 6},
    ],
)
def test_reject_ambiguous_or_invalid_piece(invalid: Record) -> None:
    with pytest.raises(ValueError):
        compile_layer(_assembly(), {"pieces": [{"id": "part", "material": "paint", **invalid}]})


def test_frustum_fit_preserves_every_triangle_including_grid_increments() -> None:
    original = _assembly()
    snapshot = deepcopy(original)
    anchor = Subject(rect=[135, 80, 610, 399], depth=6.5, silhouette="整体")
    framed = frame_subject(original, anchor)
    assert original == snapshot and framed["camera"] == original["camera"]
    _, g0 = prepare(original)
    scene, g1 = prepare(framed)
    factor = framed["objects"][0]["scale"][0] / original["objects"][0]["scale"][0]
    assert factor != pytest.approx(1)
    assert framed["objects"][0]["rotation"] == original["objects"][0]["rotation"]
    # 所有顶点的放缩因子和位移都相同，涵盖普通零件及每一个二维阵列实例。
    delta = g1.triangles - g0.triangles * factor
    np.testing.assert_allclose(delta, np.broadcast_to(delta[0, 0], delta.shape), atol=4e-6)
    np.testing.assert_array_equal(g0.owner, g1.owner)
    pixels = project(scene, g1).projected.reshape(-1, 3)
    x, y = 5 * pixels[:, 0], 5 * pixels[:, 1]
    left, top, right, bottom = anchor.rect
    gaps = [x.min() - left, y.min() - top, right - x.max(), bottom - y.max()]
    assert min(gaps) == pytest.approx(0, abs=0.002)
    z = 1 / pixels[:, 2]
    assert (z.min() + z.max()) / 2 == pytest.approx(anchor.depth, abs=2e-6)


def _patch(target: str, **fields: object) -> Record:
    return {"critique": "修正构图", "changes": [{"target": target, "set": fields}]}


def test_locked_assembly_moves_together_without_modifying_other_geometry() -> None:
    base = _assembly()
    locks = tuple(locked_parts(base))
    assert set(locks) == {"object:base", "array:parts", "mesh:block"}
    decor = {"id": "other", "mesh": "block", "material": "paint", "position": [4, -1, 0]}
    scene = assemble(base, {"objects": [decor]})
    before = deepcopy(scene)
    patch = _patch("subject", rect=[200, 120, 900, 580], depth=8)
    moved = revise(scene, patch, locks)
    assert moved["objects"][0] != scene["objects"][0] and moved["arrays"] != scene["arrays"]
    assert moved["objects"][1] == decor
    assert moved["meshes"] == base["meshes"]
    recolored = revise(moved, _patch("material:paint", color="#abc123"), locks)
    assert recolored["materials"][0]["color"] == "#abc123"
    assert moved["materials"] == base["materials"]
    for target, fields in (
        ("object:base", {"position": [1, 2, 3]}),
        ("mesh:block", {"type": "sphere"}),
        ("array:parts", {"count": 1}),
    ):
        with pytest.raises(ValueError, match="装配体"):
            revise(scene, _patch(target, **fields), locks)
    assert scene == before


def test_revisions_and_additions_are_detached_and_transactional() -> None:
    base = _assembly()
    before = deepcopy(base)
    change = _patch("object:base", position=[1, 0, 0])
    extra: Record = {"id": "new", "mesh": "block", "material": "paint", "position": [1, 2, 3]}
    change["add"] = {"objects": [extra]}
    modified = revise(base, change)
    change["changes"][0]["set"]["position"][0] = 20
    extra["position"][2] = 100
    assert modified["objects"][0]["position"] == [1, 0, 0]
    assert modified["objects"][1]["position"] == [1, 2, 3]
    modified["arrays"][0]["step"][0] = 10
    for invalid in (
        _patch("object:base", id="new"),
        _patch("object:missing", scale=[1, 1, 1]),
        _patch("scene", width=64),
        _patch("camera", eye=[0, 0, 0]),
        _patch("object:base", material="paint"),
        _patch("../../../x", value=1),
        {**change, "critique": " "},
        {**change, "add": {"objects": [{"id": "invalid"}]}},
        {**change, "add": {"camera": {}}},
        {**change, "changes": []},
    ):
        with pytest.raises(ValueError):
            revise(base, invalid)
    assert base == before


@pytest.mark.parametrize(
    "rect,depth",
    [
        ([1, 1, 34, 200], 1),
        ([1, 100, 200, 99], 1),
        ([1, 0, 110, 710], 1),
        ([0, 0, 300, 300], 0),
    ],
)
def test_subject_bounds(rect: list[int], depth: int) -> None:
    with pytest.raises(ValueError):
        Subject.model_validate({"rect": rect, "depth": depth, "silhouette": "整体"})


def test_framing_refuses_back_facing_camera_without_moving_any_parts() -> None:
    spec = _assembly()
    spec["camera"] = {"eye": [0, 0, 5], "target": [0, 0, 10]}
    before = deepcopy(spec)
    with pytest.raises(ValueError):
        frame_subject(spec, Subject(rect=[100, 100, 1100, 600], depth=3, silhouette="整体"))
    assert spec == before


def _texture(kind: str, seed: int = 4) -> Record:
    spec = _assembly()
    del spec["arrays"]
    spec["objects"][0].update(position=[0, 0, 0], rotation=[0, 0, 0], scale=[1, 1, 1])
    spec["materials"][0]["surface"] = {
        "kind": kind,
        "color": "#ffffff",
        "repeat": [6, 5],
        "density": 0.8,
        "seed": seed,
        "emission": 2,
    }
    if kind == "label":
        spec["materials"][0]["surface"]["text"] = "AB"
    return spec


@pytest.mark.parametrize("kind", ["grid", "dots", "grain", "stripes", "label"])
def test_material_stable_across_frame_chunks_and_local_object_transform(kind: str) -> None:
    spec = _texture(kind)
    xy = (np.arange(64, dtype=np.float32) + 0.5) / 64 - 0.5
    x, y = np.meshgrid(xy, xy)
    points = np.stack((x, y, np.full_like(x, 0.5)), axis=-1).reshape(-1, 3).astype(np.float32)
    normal = np.broadcast_to(np.array([0, 0, 1], np.float32), points.shape)
    owner = np.zeros(len(points), np.int32)
    color = np.zeros_like(points)
    light = np.zeros((len(points), 1), np.float32)
    table = prepare_surfaces(Scene.model_validate(spec))
    albedo, emission = shade_surfaces(table, points, normal, owner, color, light)
    assert not color.any() and not light.any()
    assert np.ptp(albedo) > 0 and np.all(np.isfinite(albedo))
    np.testing.assert_allclose(emission, 2 * albedo[:, :1], atol=1e-6)
    for chunk in (slice(0, 143), slice(143, None)):
        sub = shade_surfaces(
            table, points[chunk], normal[chunk], owner[chunk], color[chunk], light[chunk]
        )
        np.testing.assert_array_equal(sub[0], albedo[chunk])
    # 非均匀缩放、绕 Y 轴转 90° 和平移后，原来朝 +Z 的同一平面现在朝 +X。
    spec["objects"][0].update(rotation=[0, 90, 0], position=[2, -3, 1], scale=[2, 4, 1])
    transformed = np.stack(
        (points[:, 2] + 2, points[:, 1] * 4 - 3, 1 - points[:, 0] * 2), axis=1
    ).astype(np.float32)
    rotated = prepare_surfaces(Scene.model_validate(spec))
    if kind != "label":
        other = shade_surfaces(rotated, transformed, normal[:, ::-1], owner, color, light)
        np.testing.assert_allclose(other[0], albedo, atol=1e-6)
    else:
        vertical = shade_surfaces(rotated, transformed, normal[:, ::-1], owner, color, light)[0]
        assert np.ptp(vertical) > 0 and not np.array_equal(vertical, albedo)


def test_seed_changes_only_procedural_appearance_and_empty_table_is_inert() -> None:
    assert prepare_surfaces(Scene.model_validate(_assembly())) == []
    spec = _texture("grain")
    image = render_scene(spec)
    assert image == render_scene(deepcopy(spec))
    assert image != render_scene(_texture("grain", seed=7))


def test_shading_skips_unused_surfaces_and_unrelated_owners() -> None:
    spec = _texture("grain")
    spec["materials"].extend(
        [
            {"id": "plain", "color": "#ffffff"},
            {"id": "unused", "color": "#ffffff", "surface": {"kind": "grid", "color": "#111111"}},
        ]
    )
    spec["objects"].append(
        {"id": "other", "mesh": "block", "material": "plain", "position": [1, 0, 0]}
    )
    layers = prepare_surfaces(Scene.model_validate(spec))
    assert len(layers) == 1
    points = np.array([[0, 0, 0.5], [1, 0, 0.5]], np.float32)
    normals = np.array([[0, 0, 1], [0, 0, 1]], np.float32)
    owners = np.arange(2, dtype=np.int32)
    color = np.full((2, 3), 0.2, np.float32)
    emission = np.zeros((2, 1), np.float32)
    result, light = shade_surfaces(layers, points, normals, owners, color, emission)
    assert np.all(result[0] > color[0]) and light[0, 0] > 0
    np.testing.assert_array_equal(result[1], color[1])
    np.testing.assert_array_equal(light[1], emission[1])


@pytest.mark.parametrize(
    "invalid",
    [
        {"kind": "label"},
        {"kind": "label", "text": "  "},
        {"kind": "label", "text": "a\nb"},
        {"kind": "image", "url": "untrusted"},
        {"repeat": [129, 1]},
        {"repeat": [True, 1]},
        {"seed": -1},
        {"density": float("inf")},
        {"emission": 9},
        {"fill": 0},
    ],
)
def test_surface_validation(invalid: Record) -> None:
    with pytest.raises(ValueError):
        Surface.model_validate({"kind": "grid", "color": "#abcdef", **invalid})
