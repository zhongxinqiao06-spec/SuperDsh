"""合成曲面回归：逐面定位、边界方向、局部反折与双构图选择。"""

from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_rail import loft_rail
from toolkits.studio_chat.craft_sculpt import _component, _measured_frame, sculpture
from toolkits.studio_chat.craft_shell import _defects, fair_panel, fair_shell, surface_anchor
from toolkits.studio_chat.craft_trace import trace
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene_geometry import _Loft, prepare_rest
from toolkits.studio_chat.scene_patch import patch_mesh
from toolkits.studio_chat.scene_raster import project


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="合成定位",
            concept="横向弯曲壳面",
            rect=[240, 125, 960, 460],
            silhouette="长轴",
            form="organic",
            motion="wave",
            horizonY=330,
            groundY=550,
            fov=45,
            sky="#112233",
            horizon="#223344",
            fog="#334455",
            extinction=0.05,
            ambient=0.3,
            sun={"direction": [1, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#112233",
            wave=0,
            reflection=0,
        )
    )


def test_anchor_crosses_triangle_diagonal_without_vertex_snap() -> None:
    vertices = np.array(
        [[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[1, 1, 0], [0, 1, 0], [1, 0, 0]]],
        float,
    )
    normal = np.array([0.0, 0.0, 1.0])
    normals = np.broadcast_to(normal, vertices.shape)
    for x in (-0.2, 0.49, 0.5, 0.51, 1.2):
        point, direction = surface_anchor(vertices, normals, np.array([x, 0.5, 1.0]), normal, 0.2)
        np.testing.assert_allclose(point, [np.clip(x, 0, 1), 0.5, 0])
        np.testing.assert_allclose(direction, normal)


def test_sweep_repairs_inner_fold_preserving_ends_and_twist() -> None:
    coords = [[0, 0], [3, 0], [5, 0], [4, 2], [3, 4]]
    mesh: Record = dict(
        id="shell",
        type="loft",
        axis=[0, 1, 0],
        sections=[[*point, 0, 0.6, 0.6] for point in coords],
        twist=0,
        steps=4,
        segments=16,
    )
    original = deepcopy(mesh)
    assert _defects(_Loft.model_validate(mesh))[0] > 0
    fair_shell(mesh)
    assert _defects(_Loft.model_validate(mesh))[0] == 0
    for endpoint in (0, -1):
        assert mesh["sections"][endpoint][:3] == original["sections"][endpoint][:3]
    assert mesh["twist"] == original["twist"]
    fixed = deepcopy(mesh)
    fair_shell(mesh)
    assert fixed == mesh


@pytest.mark.parametrize("axis", [0, 1])
def test_reorder_folded_panel_without_losing_control_points(axis: int) -> None:
    source = np.array([[[x, y, 0] for x in (1, 2, 3)] for y in (1, 2, 3)], float)
    bad = np.take(source, [1, 2, 0], axis=axis).tolist()
    with pytest.raises(ValueError):
        patch_mesh(bad, 10, 0)
    result = fair_panel(bad, 10)
    patch_mesh(result, 10, 0.1)
    assert sorted(v for row in result for v in row) == sorted(v for row in bad for v in row)
    assert fair_panel(result, 10) == result


def test_compiler_reorders_one_rail_row_but_keeps_strict_validation() -> None:
    part: Record = dict(
        id="sheet",
        material="albedo",
        kind="rail",
        edges=[[[120, y, 0], [165, y, 0]] for y in (130, 170, 225)],
        camber=4,
        thickness=2,
    )
    base = _lens().world()
    aligned = _component(base, part)
    part["edges"][1].reverse()
    raw = deepcopy(part)
    with pytest.raises(ValueError, match="边界翻转"):
        loft_rail(part)
    assert _component(base, part) == aligned and part == raw
    part["edges"][1][0] = part["edges"][1][1]
    with pytest.raises(ValueError, match="重合"):
        _component(base, part)


def test_reproject_without_second_framing_when_reference_is_reliable() -> None:
    lens = _lens()
    data: Record = dict(
        materials=[{"id": "ink", "color": "#5588aa"}],
        pieces=[
            dict(
                kind="loft",
                id="trunk",
                material="ink",
                points=[
                    [390 + 52 * i, 270, 0, r, r]
                    for i, r in enumerate([0, 45, 55, 60, 62, 61, 58, 49, 39, 0])
                ],
            )
        ],
    )
    raw = sculpture(lens, data, framed=False)
    pixels = project(*prepare_rest({**raw, "width": 600, "height": 350, "samples": 1}))
    buf = BytesIO()
    Image.fromarray((pixels.face.reshape(350, 600) >= 0).astype(np.uint8) * 255).save(buf, "PNG")
    task = CreativeSession("合成测量", lambda _: {}, buf.getvalue())
    track = trace(task.reference, lens)
    assert track
    chosen = _measured_frame(task, lens, data, track)
    assert chosen["objects"][0]["position"] == raw["objects"][0]["position"]
    assert chosen["objects"][0]["scale"] == [1, 1, 1]
    assert _measured_frame(task, lens, data, {}) == sculpture(lens, data)
