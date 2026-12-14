"""跨设计、验收与实测的节段身份和接点回归。合成投票不计入真实模型效果。"""

import json

import pytest

from toolkits.studio_chat.craft_articulation import chain_evidence
from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_insert import axis_tilt, project_tilts
from toolkits.studio_chat.craft_measures import verify_measures
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import branch_issues, project_lengths
from toolkits.studio_chat.craft_plan_repair import apply_design_edit, local_edit
from toolkits.studio_chat.craft_preflight import preflight
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_role_graph import expand_details, role_graph
from toolkits.studio_chat.craft_sculpt import check_fork_meshes
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _brief() -> Record:
    return dict(
        roles=[
            dict(id=k, feature="活动机构", count=1, core=True) for k in ["anchor", "arm", "tip"]
        ],
        relations=[
            dict(kind="touch", base="anchor", members=["arm"]),
            dict(kind="touch", base="arm", members=["tip"]),
        ],
        ratios=[dict(left="arm", dim="length", right="anchor", ref="x", low=2.2, high=2.3)],
    )


def _requirements() -> Record:
    raw = _brief()
    raw["roles"][1]["parts"] = ["a", "b"]
    return raw


def _details() -> Record:
    return dict(
        proportions="等厚的折叠机构",
        details={
            k: dict(shape="等厚圆杆", faces=1000, **({"length": v} if v else {}))
            for k, v in (("anchor", 0), ("a", 2), ("b", 2.5), ("tip", 0))
        },
    )


def _form(key: str, size: list[float], vertical: bool = False) -> Record:
    return dict(
        id=key,
        axis=[0, 1, 0] if vertical else [1, 0, 0],
        size=size,
        kind="free" if key == "tip" else "long",
        sections="constant",
        cavity="none",
    )


def _chain() -> tuple[Expectations, Record, Structure, Record]:
    needs = Expectations.model_validate(_requirements())
    plan = validated_plan(
        expand_details(_details(), role_graph(needs.model_dump(exclude_none=True)))
    )
    targets = Structure.model_validate(
        dict(
            forms=[
                _form("anchor", [2, 1, 1]),
                _form("a", [2, 0.2, 0.2]),
                _form("b", [0.2, 2.5, 0.2], True),
                _form("tip", [1, 1, 1]),
            ],
            branches=[],
            supports=[],
        )
    )
    return needs, plan, targets, {"anchor": ["anchor"], "arm": ["a", "b"], "tip": ["tip"]}


def test_distal_binding_and_measured_length() -> None:
    needs, plan, targets, bindings = _chain()
    assert [(m["id"], m["parent"]) for m in plan["members"]] == [
        ("anchor", None),
        ("a", "anchor"),
        ("b", "a"),
        ("tip", "b"),
    ]
    assert needs.roles[1].segments == 2 and needs.roles[1].count == 1
    assert not requirement_issues(plan, targets, needs, bindings)
    assert "chain_binding" in {
        i["code"] for i in requirement_issues(plan, targets, needs, {**bindings, "arm": ["b", "a"]})
    }
    vote = dict(
        checks=dict.fromkeys(
            ["anatomy", "proportions", "branches", "support", "openings"], "已核对"
        ),
        passed=True,
        bindings=bindings,
        defects=[],
    )

    def send(request: Record) -> Record:
        return {
            "model": "deepseek-flash",
            "choices": [{"message": {"content": json.dumps(vote)}, "finish_reason": "stop"}],
        }

    task = CreativeSession("折叠雕塑", send, None, lambda *_: None, budget=14)
    approved = preflight(task, plan, targets, independent=needs)
    assert task.calls == 1 and approved.contract()["plan"] == plan
    book = approved.decision["measures"]
    assert book["chains"] == {"arm": ["a", "b"]}
    forms = [dict(instance=f.id, id=f.id, size=f.size) for f in targets.forms]
    assert verify_measures(book, forms)["issues"]
    measured = {"chains": [dict(parts=["a", "b"], totalLength=4.5, reach=3.2)]}
    assert verify_measures(book, forms, measured)["checks"][0]["minimum"] == 2.25
    measured["chains"][0]["totalLength"] = 3
    assert verify_measures(book, forms, measured)["issues"]
    approved.decision["lineage"].append({"source": "ghost"})
    with pytest.raises(ValueError, match="修改"):
        approved.contract()
    plan["members"][-1]["parent"] = "a"
    assert "relation_touch" in {
        i["code"] for i in requirement_issues(plan, targets, needs, bindings)
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("segments", 3),
        ("parts", ["b", "b"]),
        ("parts", ["tip", "a"]),
        ("count", 2),
        ("core", False),
    ],
)
def test_no_reuse_or_aggregate_chain(key: str, value: object) -> None:
    raw = _requirements()
    raw["roles"][1][key] = value
    with pytest.raises(ValueError):
        Expectations.model_validate(raw)


def test_length_not_interchangeable_with_world_axis() -> None:
    raw = _requirements()
    raw["ratios"][0]["dim"] = "max"
    with pytest.raises(ValueError, match="量纲"):
        Expectations.model_validate(raw)
    with pytest.raises(ValueError, match="量纲"):
        Expectations.model_validate(_brief())
    raw = _requirements()
    raw["relations"][0]["sharedRoot"] = True
    with pytest.raises(ValueError, match="共根"):
        Expectations.model_validate(raw)


def test_conflicting_tree_or_details() -> None:
    raw = _requirements()
    raw["relations"].append(dict(base="tip", members=["anchor"], kind="touch"))
    assert role_graph(raw) is None
    graph = role_graph(_requirements())
    data = _details()
    data["details"]["a"]["parent"] = "tip"
    with pytest.raises(ValueError, match="冲突"):
        expand_details(data, graph)
    del data["details"]["a"]
    with pytest.raises(ValueError, match="缺"):
        expand_details(data, graph)
    with pytest.raises(ValueError, match="精简"):
        expand_details({**_details(), "members": []}, graph)


def test_pose_indexed_by_exclusive_identity() -> None:
    raw = _brief()
    raw["relations"][0]["kind"] = "insert"
    raw["roles"][0]["cavity"] = "open"
    graph = role_graph(raw)
    pose = {"depth": [0.2, 0.7], "offset": [0.2, 0.3]}
    data: Record = dict(
        proportions={"宽度": 20},
        details={r["id"]: dict(shape="逐件设计", faces=500) for r in raw["roles"]},
        insertPose={"arm": pose},
    )
    plan = validated_plan(expand_details(data, graph))
    assert plan["members"][1]["insertPose"]["depth"] == [0.2, 0.7]
    assert json.loads(plan["proportions"]) == {"宽度": 20}
    data["details"]["arm"]["insertPose"] = pose
    with pytest.raises(ValueError, match="重复"):
        expand_details(data, graph)
    data["insertPose"] = {"tip": pose}
    with pytest.raises(ValueError, match="已声明"):
        expand_details(data, graph)


def test_only_project_insufficient_extent_without_mutation() -> None:
    _, plan, t, _ = _chain()
    a = t.forms[1]
    a.axis = [3, 4, 0]
    a.size = [1.3, 1.4, 0.2]
    corrected, edits = project_lengths(plan, t, [])
    assert a.size == [1.3, 1.4, 0.2] and corrected.forms[1].axis == a.axis
    assert corrected.forms[1].size == pytest.approx([1.3, 1.6, 0.2])
    assert len(edits) == 1 and not project_lengths(plan, corrected, [])[1]
    evidence = chain_evidence(plan, corrected)["chains"][0]
    assert evidence["axisSpan"][0] == pytest.approx([1.2, 1.6, 0])
    assert evidence["slack"][0] == pytest.approx([0.1, 0, 0.2])


@pytest.mark.parametrize("fused", [False, True])
def test_spherical_ends_are_not_branch_arms(fused: bool) -> None:
    _, plan, t, _ = _chain()
    plan["members"][2]["parent"] = "anchor"
    t = Structure.model_validate(
        dict(
            forms=[
                dict(
                    f.model_dump(),
                    kind="free" if fused else "normal",
                    size=[1, 1, 1],
                    sections="ellipsoid",
                )
                if f.id in ["a", "b"]
                else f.model_dump()
                for f in t.forms
            ],
            branches=[dict(root="anchor", arms=["a", "b"], count=2, sharedRoot=True, fused=fused)],
            supports=[],
        )
    )
    assert [i["code"] for i in branch_issues(plan, t)] == ["branch_terminal"] * 2
    scene: Record = dict(
        meshes=[dict(id="sweep", type="loft")],
        objects=[dict(id=k, mesh="sweep") for k in ("anchor", "a", "b")],
    )
    check_fork_meshes(scene, t)
    scene["objects"][0]["mesh"] = "lathe"
    if fused:
        with pytest.raises(ValueError, match="anchor"):
            check_fork_meshes(scene, t)
    else:
        check_fork_meshes(scene, t)
    plan["members"][2]["parent"] = "a"
    assert "branch_contact" in {i["code"] for i in branch_issues(plan, t)}


def test_flat_path_and_aggregate_have_same_topology() -> None:
    raw = _requirements()
    raw["relations"] = [
        dict(kind="touch", base="anchor", members=["a"]),
        dict(kind="chain", base="a", members=["b", "tip"]),
    ]
    assert Expectations.model_validate(raw) == Expectations.model_validate(_requirements())
    raw["relations"][0]["members"] = ["b"]
    with pytest.raises(ValueError, match="内部节段"):
        Expectations.model_validate(raw)
    raw = _requirements()
    raw["roles"][1]["parts"] = ["a", "b", "c"]
    raw["relations"].append(dict(kind="chain", base="a", members=["b", "c"]))
    assert len(Expectations.model_validate(raw).relations) == 2


@pytest.mark.parametrize(
    "key", ["parent", "joint", "tier", "features", "insertPose", "parts", "id"]
)
def test_local_design_edit_cannot_rewrite_topology(key: str) -> None:
    _, plan, t, _ = _chain()
    with pytest.raises(ValueError, match="adjust"):
        local_edit(plan, t, dict(adjust={"b": {key: "anchor"}}))


def test_local_edit_keeps_chain_pose_and_identity() -> None:
    _, plan, t, _ = _chain()
    raw = dict(adjust={"b": dict(shape="加宽", size=[0.35, 2.5, 0.35])})
    updated, targets = apply_design_edit(plan, t, local_edit(plan, t, raw))
    assert updated["chains"] == plan["chains"]
    assert updated["members"][2] == {**plan["members"][2], "shape": "加宽"}
    assert targets.forms[2].size == [0.35, 2.5, 0.35] and t.forms[2].size[0] == 0.2
    mixed: list[Record] = [dict(joints=[]), dict(retire=["tip"])]
    for extra in mixed:
        with pytest.raises(ValueError):
            local_edit(plan, t, {**raw, **extra})


def test_tilt_projection_preserves_direction_and_never_invents_azimuth() -> None:
    _, plan, t, _ = _chain()
    member = plan["members"][1]
    member.update(joint="insert", insertPose=dict(depth=[0.3, 0.6], tilt=[10, 20]))
    t.forms[1].axis = [-3, -2, 4]
    assert not project_tilts(plan, t)[1]
    del plan["chains"]
    new, changes = project_tilts(plan, t)
    x, y, z = new.forms[1].axis
    assert len(changes) == 1 and y < 0 and x / z == pytest.approx(-0.75)
    assert axis_tilt(new.forms[1].axis) == pytest.approx(20) and t.forms[1].axis == [-3, -2, 4]
    assert not project_tilts(plan, new)[1]
    for axis in ([0.0, 1.0, 0.0], [0.0, 0.0, -1.0]):
        t.forms[1].axis = axis
        assert not project_tilts(plan, t)[1]


def test_resize_named_segments_requires_explicit_length() -> None:
    _, plan, t, _ = _chain()
    with pytest.raises(ValueError, match="新上界"):
        local_edit(plan, t, dict(adjust=dict(a=dict(size=[1.5, 0.2, 0.2]))))
    consistent = local_edit(plan, t, dict(adjust=dict(a=dict(size=[1.5, 0.2, 0.2], length=1.5))))
    assert consistent.chains and consistent.chains[0].lengths == [1.5, 2.5]
    edit = local_edit(plan, t, dict(adjust={"a": {"length": 1.8}, "b": {"size": [0.2, 3, 0.2]}}))
    revised, shape = apply_design_edit(plan, t, edit)
    assert chain_evidence(revised, shape)["chains"][0]["totalLength"] == pytest.approx(4.3)
    assert revised["chains"][0]["lengths"] == [1.8, 2.5] and plan["chains"][0]["lengths"] == [
        2,
        2.5,
    ]
    for key in ["arm", "tip"]:
        with pytest.raises(ValueError):
            local_edit(plan, t, dict(adjust={key: dict(length=3)}))
    with pytest.raises(ValueError):
        local_edit(plan, t, dict(adjust=dict(a=dict(length=-2))))
