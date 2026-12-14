"""在合成三角网上复核主体比例、阵列身份和核心验收的阻塞规则。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _instance(key: str, x: float = 0, **options: object) -> Record:
    return dict(id=key, mesh="cube", material="ink", position=[x, 0, 0], **options)


def _scene(*objects: Record) -> Record:
    return dict(
        width=160,
        height=120,
        camera=dict(eye=[0, 1, 10], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#ac6b30")],
        meshes=[dict(id="cube", type="box")],
        objects=list(objects),
    )


def _member(key: str, tier: str = "core", **options: object) -> Record:
    return dict(id=key, tier=tier, shape="合成件", **options)


def _plan(*members: Record, joints: list[Record] | None = None) -> Record:
    return Blueprint.model_validate(
        dict(proportions="测试比例", members=list(members), joints=joints or [])
    ).model_dump()


def _form(key: str, **values: object) -> Record:
    return {
        **dict(
            id=key,
            size=[1, 1, 1],
            axis=[1, 0, 0],
            kind="free",
            cavity="none",
            sections=[[0.1, 1], [0.5, 1], [0.9, 1]],
        ),
        **values,
    }


def _targets(*forms: Record, supports: list[Record] | None = None) -> Structure:
    return Structure.model_validate(dict(forms=list(forms), supports=supports or [], branches=[]))


def _check(scene: Record, plan: Record, targets: Structure) -> Record:
    saved = deepcopy((scene, plan, targets))
    measured = measure_core(scene, plan, targets)
    assert (scene, plan, targets) == saved
    json.dumps(measured, allow_nan=False)
    return measured


@pytest.mark.parametrize("scale", [0.25, 1.0, 4.5])
def test_global_scale_and_translation_preserve_all_shape_ratios(scale: float) -> None:
    scene = _scene(
        _instance("a", -24, scale=[scale] * 3), _instance("b", 32, scale=[3 * scale, scale, scale])
    )
    plan = _plan(_member("a"), _member("b"))
    target = _targets(_form("a"), _form("b", kind="long", size=[3, 1, 1]))
    result = _check(scene, plan, target)
    assert not result["issues"]
    assert result["scale"] == pytest.approx(scale)
    assert all(r["sizeRatio"] == [1, 1, 1] for r in result["forms"])


def test_aspect_ratio_can_fail_without_any_dimension_exceeding_absolute_bounds() -> None:
    scene = _scene(_instance("a", -4), _instance("b", 0), _instance("c", 4, scale=[1.4, 0.75, 1]))
    result = _check(
        scene, _plan(*[_member(k) for k in "abc"]), _targets(*[_form(k) for k in "abc"])
    )
    assert result["scale"] == 1
    assert result["forms"][-1]["sizeRatio"] == [1.4, 0.75, 1]
    assert any("c" in reason and "宽高深" in reason for reason in result["issues"])


def test_many_copies_get_one_scale_vote_but_each_copy_is_measured() -> None:
    scene = _scene(_instance("a", -6), _instance("b", -4))
    scene["arrays"] = [_instance("parts", count=7, step=[4, 0, 0], scale=[3, 3, 3])]
    result = _check(
        scene,
        _plan(_member("a"), _member("b"), _member("parts", count=7)),
        _targets(_form("a"), _form("b"), _form("parts")),
    )
    assert result["scale"] == 1
    assert len(result["forms"]) == 9
    assert len(result["core"]["parts"]) == 7
    for i in range(7):
        assert any(f"parts.0.{i}" in reason for reason in result["issues"])
    assert all(not s.startswith(("a ", "b ")) for s in result["issues"])


def test_radial_alignment_removes_orbit_but_does_not_hide_a_warped_copy() -> None:
    scene = _scene(
        _instance("arm", scale=[3, 1, 1]),
        _instance("arm.radial.1", 6, rotation=[0, 0, 90], scale=[3, 1, 1]),
    )
    plan = _plan(_member("arm", count=2))
    targets = _targets(_form("arm", kind="long", size=[3, 1, 1]))
    result = _check(scene, plan, targets)
    assert not result["issues"]
    assert result["forms"][1]["size"] == pytest.approx([3, 1, 1], abs=1e-5)
    assert result["forms"][1]["axis"]["angle"] == pytest.approx(0, abs=0.01)
    scene["objects"][1]["scale"] = [3, 0.25, 1]
    changed = _check(scene, plan, targets)
    assert any("arm.radial.1" in r and "宽高深" in r for r in changed["issues"])
    assert changed["forms"][0]["sizeRatio"] == [1, 1, 1]


def test_declared_count_and_deleted_frozen_alias_cannot_be_satisfied_by_namesakes() -> None:
    scene = _scene(_instance("core"))
    plan = _plan(_member("core", count=2))
    first = _check(scene, plan, _targets(_form("core")))
    assert any("core" in r and "数量" in r for r in first["issues"])
    plan["identity"] = [dict(id="core", status="alias", instances=["absent"])]
    missing = _check(scene, plan, _targets(_form("core")))
    assert not missing["core"]["core"] and not missing["forms"]
    assert missing["scale"] == 0
    assert any("core" in r and "缺少" in r for r in missing["issues"])
    assert missing["identity"]["members"][0]["status"] == "removed"


def test_frozen_alias_reuse_and_duplicate_geometry_are_independently_rejected() -> None:
    scene = _scene(_instance("a"), _instance("b"))
    plan = _plan(_member("a"), _member("b"))
    targets = _targets(_form("a"), _form("b"))
    overlap = _check(scene, plan, targets)
    assert any("b" in msg and "重合" in msg for msg in overlap["issues"])
    plan["identity"] = [dict(id=k, status="alias", instances=["a"]) for k in "ab"]
    claimed = _check(scene, plan, targets)
    assert len(claimed["forms"]) == 1
    assert any("b" in msg and "身份重复" in msg for msg in claimed["issues"])


def test_planar_geometry_reports_zero_thickness_without_infinite_ratios() -> None:
    scene = _scene(_instance("sheet"))
    scene["meshes"] = [
        dict(
            id="cube",
            type="mesh",
            vertices=[[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]],
            faces=[[0, 1, 2], [2, 3, 0]],
        )
    ]
    result = _check(
        scene,
        _plan(_member("sheet")),
        _targets(_form("sheet", kind="normal", axis=[0, 0, 1], size=[1, 1, 0.1])),
    )
    assert result["forms"][0]["length"] == 0
    assert result["forms"][0]["sizeRatio"] == [1, 1, 0]
    assert any("sheet" in r and "跨度不足" in r for r in result["issues"])


@pytest.mark.parametrize(
    ("tier", "profile", "blocking", "rejected"),
    [
        ("core", "rod", False, True),
        ("detail", "rod", False, False),
        ("support", "ring", True, True),
    ],
)
def test_noncritical_advice_only_blocks_core_geometry(
    tier: str, profile: str, blocking: bool, rejected: bool
) -> None:
    scene = _scene(_instance("main"), _instance("extra", 3))
    plan = _plan(_member("main"), _member("extra", tier, profile=profile))
    forms = [_form("main")]
    if tier == "core":
        forms.append(_form("extra"))
    result = _check(scene, plan, _targets(*forms))
    issue = next(item for item in result["semantic"]["issues"] if item["id"] == "extra")
    assert issue["blocking"] is blocking
    assert any(issue["reason"] in r for r in result["issues"]) is rejected


@pytest.mark.parametrize("parent", ["anchor", "part"])
def test_additional_explicit_contact_is_strict_if_it_involves_a_core_part(parent: str) -> None:
    scene = _scene(_instance("anchor"), _instance("part", 3), _instance("trim", 5))
    plan = _plan(
        _member("anchor"),
        _member("part", "support"),
        _member("trim", "detail"),
        joints=[dict(child="trim", parent=parent, end="start")],
    )
    result = _check(scene, plan, _targets(_form("anchor")))
    assert result["joints"]["issues"][0]["source"] == "plan"
    assert any("trim" in r and parent in r for r in result["issues"]) is (parent == "anchor")


def test_unsupported_load_blocks_core_even_when_its_shape_fits() -> None:
    scene = _scene(_instance("top"), _instance("base", 2))
    plan = _plan(_member("top"), _member("base", "support"))
    targets = _targets(_form("top"), supports=[dict(load="top", bases=["base"])])
    result = _check(scene, plan, targets)
    assert not result["forms"][0]["issues"]
    assert result["load"]["issues"] and set(result["load"]["issues"]) <= set(result["issues"])


def test_core_target_cannot_drop_an_entire_member() -> None:
    scene = _scene(_instance("a"), _instance("b", 2))
    with pytest.raises(ValueError, match="核心"):
        measure_core(scene, _plan(_member("a"), _member("b")), _targets(_form("a")))


def test_incomplete_frozen_identity_table_never_rebinds_by_same_name() -> None:
    scene = _scene(_instance("a"), _instance("b", 2))
    plan = _plan(_member("a"), _member("b", joint="touch", parent="a"))
    plan["identity"] = [dict(id="a", status="direct", instances=["a"])]
    result = _check(scene, plan, _targets(_form("a"), _form("b")))
    assert result["core"] == {"a": ["a"], "b": []}
    assert not result["identity"]["pairs"]
    assert any(r.startswith("b ") and "缺少" in r for r in result["issues"])
    assert [r["instance"] for r in result["forms"]] == ["a"]


def test_world_precision_collapse_is_reported_by_id_without_losing_other_measurements() -> None:
    scene = _scene(_instance("valid"), _instance("tiny", scale=[0.001] * 3))
    scene["meshes"].append(
        dict(
            id="triangle",
            type="mesh",
            vertices=[[0, 0, 0], [0.01, 0, 0], [0, 0.01, 0]],
            faces=[[0, 1, 2]],
        )
    )
    # 局部三角形有效，在大世界坐标变换为 float32 后三点因精度限制重合。
    scene["objects"][1].update(mesh="triangle", position=[9000] * 3)
    plan = _plan(_member("valid"), _member("tiny"))
    result = _check(scene, plan, _targets(_form("valid"), _form("tiny")))
    assert [r["instance"] for r in result["forms"]] == ["valid"]
    assert result["scale"] == pytest.approx(1)
    assert any("tiny" in reason and "无法测量" in reason for reason in result["issues"])
