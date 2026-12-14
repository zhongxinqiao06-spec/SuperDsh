"""环境细节按真实槽位装配，固定主演和轨迹，验证可见变化、预算和退回路径。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat import world_dressing
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_assembly import Prototype, revision
from toolkits.studio_chat.world_camera import Motion
from toolkits.studio_chat.world_direction import Stage, stage
from toolkits.studio_chat.world_dressing import dress_world
from toolkits.studio_chat.world_plan import WorldPlan


def _scene() -> Stage:
    part: Record = dict(design="形体", color="#946a53", size=[2, 3, 1], base=[0, 0, 0])
    plan = WorldPlan.model_validate(
        dict(
            title="组合",
            concept="近中远多层次",
            action="移动",
            seed=45,
            cameras=[dict(eye=[x, 3, 12], target=[0, 1, 0]) for x in (0, -3, 3, 1)],
            light=dict(direction=[1, 1, 0.5]),
            effects={},
            ambient=0.3,
            background="#254566",
            horizon="#88aacc",
            slots=[
                {**part, "id": "a", "detail": True},
                {
                    **part,
                    "id": "b",
                    "detail": True,
                    "base": [-3, 0, -3],
                    "count": 2,
                    "step": [6, 0, 0],
                },
                {
                    **part,
                    "id": "c",
                    "base": [-5, 0, -1],
                    "count": 2,
                    "step": [10, 0, 0],
                    "shape": "cone",
                },
                {**part, "id": "d", "base": [0, 2, -6], "size": [4, 3, 1]},
                {
                    **part,
                    "id": "e",
                    "base": [-4, 0, 0],
                    "size": [0.6, 1, 1],
                    "count": 3,
                    "step": [3, 0, 0],
                },
                {**part, "id": "f", "base": [0, 0, 25]},
            ],
        )
    )
    fragment: Record = dict(
        meshes=[dict(id="b.shape", type="box")],
        materials=[
            dict(id="b.wall", color="#264573"),
            dict(
                id="b.text",
                color="#ffbb88",
                surface=dict(kind="label", color="#aa9999", text="轻舟"),
            ),
        ],
        objects=[
            dict(
                id="b.body",
                position=[0, 0, 0],
                scale=[2, 3, 1],
                rotation=[0, 15, 0],
                mesh="b.shape",
                material="b.wall",
            ),
            dict(
                id="b.tag",
                position=[0, 0, 0.75],
                scale=[0.5, 1.2, 0.1],
                mesh="b.shape",
                material="b.text",
            ),
        ],
    )
    proto = Prototype(revision(plan), "b", sha(encode(fragment)), fragment)
    return stage(plan, [proto], Motion(type="rigid", travel=[0.1, 0, 0]))


def test_matching_geometry_survives_real_camera_probe_and_render() -> None:
    source = _scene()
    original = deepcopy(source)
    rules: list[Record] = [
        dict(id="b", style="facade", emission=1.2, color="#88bbff"),
        dict(id="c", style="foliage"),
        dict(id="d", style="lattice"),
        dict(id="e", style="trim"),
    ]
    candidate, info = dress_world(source, rules)
    assert source == original
    assert candidate.shots == source.shots and candidate.ids == source.ids
    assert info["mode"] == "geometry" and info["geometryPixels"] > 0
    assert info["before"]["triangles"] < info["after"]["triangles"] <= 40000
    assert info["visibility"]["maxLoss"] <= 0.005
    assert len(info["visibility"]["after"]) == 10
    assert all(row["geometry"] > 0 for row in info["rules"])
    for k in ("camera", "motions", "effects"):
        assert candidate.spec[k] == source.spec[k]
    for k in ("objects", "materials"):
        assert candidate.spec[k][0] == source.spec[k][0]
    assert (
        next(m for m in candidate.spec["materials"] if m["id"] == "b.text")
        == source.spec["materials"][2]
    )
    assert candidate.spec["materials"][1]["surface"]["kind"] == "grid"
    covered = {o["id"]: o for o in candidate.spec["objects"]}
    assert covered["c.proxy.0"]["mesh"] != "block.cone"
    trims = [o for o in covered.values() if o["id"].startswith("b.dress.")]
    assert len(trims) == 2 and trims[0]["mesh"] == trims[1]["mesh"]
    assert all(o["rotation"] == [0, 15, 0] for o in trims)
    frame = dict(width=192, height=112, samples=1)
    assert render_scene({**source.spec, **frame}) != render_scene({**candidate.spec, **frame})


def test_invalid_hidden_and_duplicate_selection_does_not_leak() -> None:
    scene = _scene()
    rules: list[Record] = [
        dict(id="a", style="trim"),
        dict(id="f", style="trim"),
        dict(id="extra", style="scatter"),
        dict(id="c", style="foliage", density=float("nan")),
        dict(id="e", style="custom"),
    ] * 5
    retained, info = dress_world(scene, rules)
    assert retained is scene and info["ignored"] == 2 and info["mode"] == "original"
    assert all(row.get("reason") for row in info["rules"])
    scatter = [dict(id="e", style="scatter"), dict(id="e", style="facade")]
    colored, note = dress_world(scene, scatter)
    assert note["mode"] == "surface" and note["rules"][1]["reason"]
    assert note["before"]["triangles"] == note["after"]["triangles"]
    assert len({o["material"] for o in colored.spec["objects"] if o["id"].startswith("e.")}) == 2
    assert dress_world(scene, scatter) == (colored, note)


def test_full_mesh_budget_still_allows_surface_treatment() -> None:
    scene = _scene()
    meshes = scene.spec["meshes"]
    meshes.extend(dict(type="box", id=f"reserve.{i}") for i in range(48 - len(meshes)))
    colored, note = dress_world(scene, [dict(id="b", style="facade")])
    assert note["mode"] == "surface" and note["rules"][0]["limited"] == 2
    assert note["before"] == note["after"] and colored.spec["materials"] != scene.spec["materials"]


@pytest.mark.parametrize(("shape", "style"), [("sphere", "foliage"), ("cylinder", "trim")])
def test_round_parts_use_local_surfaces(shape: str, style: str) -> None:
    scene = _scene()
    for mesh in scene.spec["meshes"]:
        if mesh["type"] == "cone":
            mesh["type"] = shape
    scene.evidence = world_dressing.inspect_world(scene.spec, scene.ids, scene.shots)
    candidate, note = dress_world(scene, [dict(id="c", style=style, density=1.0)])
    assert note["mode"] == "geometry" and note["rules"][0]["geometry"] == 2
    obj = next(o for o in candidate.spec["objects"] if o["id"].startswith("c."))
    before = next(o for o in scene.spec["objects"] if o["id"] == obj["id"])
    assert obj["position"] == before["position"] and obj["scale"] == before["scale"]


def test_one_worse_frame_rolls_back_geometry(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = _scene()
    evidence = deepcopy(scene.evidence)
    evidence["metrics"]["frames"][-1]["visibility"] -= 0.2
    monkeypatch.setattr(world_dressing, "inspect_world", lambda *args: evidence)
    result, info = dress_world(scene, [dict(id="b", style="facade")])
    assert info["mode"] == "surface" and "遮挡" in info["fallback"]
    assert info["rules"][0]["rolledBack"] == 2
    assert result.spec["objects"] == scene.spec["objects"]
    assert result.evidence == scene.evidence and result.spec["materials"] != scene.spec["materials"]
