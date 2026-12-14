"""有机分枝与开口凹面合成工程，不使用业务配置或参考图片。"""

from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.art_projection import Projection
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.craft_trace import compile_trace
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_cage import open_frame
from toolkits.studio_chat.scene_contacts import joint_gaps
from toolkits.studio_chat.scene_geometry import _build, prepare_rest


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="剖面实验",
            concept="厚度和端点",
            rect=[260, 200, 940, 500],
            silhouette="长轴",
            form="organic",
            motion="wave",
            horizonY=325,
            groundY=540,
            fov=42,
            sky="#112233",
            horizon="#223344",
            fog="#334455",
            extinction=0.05,
            ambient=0.25,
            sun={"direction": [1, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#332211",
            wave=0,
            reflection=0,
        )
    )


def _design() -> Record:
    main = dict(id="spine", kind="trace", material="ink", depthRatio=0.8)
    sides = [
        dict(
            id=key,
            material="skin",
            kind="blade",
            parent="spine",
            points=[[550, 340, 68 * side], [663, 420, 145 * side], [710, 465, 158 * side]],
            width=48,
            thickness=8,
            twist=12,
        )
        for side, key in [(1, "near"), (-1, "far")]
    ]
    return compile_trace(
        dict(
            materials=[
                dict(id="ink", color="#99aaff"),
                dict(id="skin", color="#22ccaa", opacity=0.6),
            ],
            hologram=["ink", "skin"],
            pieces=[*sides, main],
        ),
        dict(
            sections=[
                [350 + i * 50, 330, 0, r]
                for i, r in enumerate([0, 53, 71, 88, 98, 102, 96, 88, 71, 52, 0])
            ]
        ),
    )


def test_anchor_uses_requested_side_preserves_tip_and_twist() -> None:
    raw = _design()
    original = deepcopy(raw)
    spec = sculpture(_lens(), raw, framed=False)
    assert raw == original
    scene, geometry = prepare_rest(spec)
    assert len(geometry.triangles) < 18500
    assert max(joint_gaps(spec, [("near", "spine"), ("far", "spine")])) < 0.001
    plane = Projection(scene.camera)
    for key, side in [("near", 1), ("far", -1)]:
        part = next(o for o in scene.objects if o.id == key)
        mesh = next(m for m in scene.meshes if m.id == part.mesh)
        assert mesh.type == "loft" and mesh.twist == 12
        points = np.array(mesh.sections)
        assert (points[[0, -1], 3:] == 0).all() and (points[1:-1, 3:] > 0).all()
        assert points[:, 3].max() > 4 * points[:, 4].max()
        end = plane.world([710, 465, 20 - 158 * side * 20 / plane.focal])
        np.testing.assert_allclose(points[-1, :3] + part.position, end, atol=1e-5)
        assert (part.position[2] - scene.objects[-1].position[2]) * side > 0
        faces, normals = _build(mesh)
        cross = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        assert ((cross * normals.mean(axis=1)).sum(axis=1) > 0).all()


@pytest.mark.parametrize(
    "patch",
    [
        dict(parent="unknown"),
        dict(parent="near"),
        dict(points=[[0, 0, 0]] * 3),
        dict(width=-1),
        dict(thickness=True),
        dict(twist=181),
        dict(unknown="ignored"),
        dict(points=[[100, 100, 0], [120, 120, 0], [140, 140, 0]]),
    ],
)
def test_ambiguous_or_bad_attachments_rejected(patch: Record) -> None:
    raw = _design()
    raw["pieces"][0].update(patch)
    with pytest.raises(ValueError):
        sculpture(_lens(), raw)


def test_open_parabola_preserves_rim_and_cannot_become_cage() -> None:
    raw = _design()
    raw["pieces"] = [
        dict(
            id="cup",
            material="skin",
            kind="basin",
            at=[600, 330, 0],
            radius=140,
            depth=60,
            rotation=[45, 0, 0],
        )
    ]
    spec = sculpture(_lens(), raw, framed=False)
    scene, _ = prepare_rest(spec)
    plane = Projection(scene.camera)
    mesh = scene.meshes[0]
    assert mesh.type == "lathe"
    r, h = np.array(mesh.profile).T * plane.focal / 20
    np.testing.assert_allclose([r[0], h[0], r[-1], h[-1]], [0, -60, 140, 0], atol=1e-6)
    np.testing.assert_allclose(scene.objects[0].position, plane.world([600, 330, 20]))
    np.testing.assert_allclose(h, 60 * ((r / 140) ** 2 - 1), atol=1e-6)
    with pytest.raises(ValueError, match="凹面"):
        open_frame(spec, "cup")
