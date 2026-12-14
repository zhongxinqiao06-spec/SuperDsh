"""冻结设计、闭包反证、实测回投和布景后保护的离线回归。"""

import json
from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_core_check import measure_core
from toolkits.studio_chat.craft_expectations import Expectations, Relation
from toolkits.studio_chat.craft_measures import fit_measures, verify_measures, verify_rest_shape
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import CreativeSession, Record


def _rule(low: float = 1.9, high: float = 2.1) -> Record:
    return dict(left="unit", dim="x", right="unit", ref="y", low=low, high=high)


def _book() -> Record:
    return dict(counts={"solid": 1}, bindings={"unit": ["solid"]}, ratios=[_rule()])


def _form() -> Record:
    return dict(
        id="solid", kind="long", axis=[1, 0, 0], size=[2, 1, 1], cavity="none", sections="constant"
    )


def _scene() -> Record:
    return dict(
        width=240,
        height=180,
        camera=dict(eye=[0.0, 2.0, 8.0], target=[0.0, 0.0, 0.0]),
        materials=[dict(id="ink", color="#223344")],
        meshes=[dict(id="cube", type="box")],
        objects=[
            dict(
                id="solid",
                mesh="cube",
                material="ink",
                position=[1.0, 2.0, 0.0],
                scale=[2.35, 1.0, 1.0],
            )
        ],
    )


def _task() -> tuple[CreativeSession, dict[str, bytes]]:
    files: dict[str, bytes] = {}

    def deny(_: Record) -> Record:
        raise AssertionError("工程复算不可调用模型")

    return CreativeSession("解析体", deny, journal=files.__setitem__), files


@pytest.mark.parametrize(
    ("x", "state"),
    [
        (2.0, "satisfied"),
        (2.1001, "boundary"),
        (2.101, "outside"),
        (0, "unverified"),
        (float("nan"), "unverified"),
    ],
)
def test_explicit_rounding_and_missing_geometry(x: float, state: str) -> None:
    rows = [dict(id="solid", instance="p", size=[x, 1.0, 1.0])]
    out = verify_measures(_book(), rows)
    assert out["checks"][0]["state"] == state
    assert bool(out["issues"]) == (state in ("outside", "unverified"))
    json.dumps(out, allow_nan=False)


def test_group_extremes_require_matching_unique_instances() -> None:
    book = _book()
    book["counts"]["solid"] = 2
    a = dict(id="solid", instance="a", size=[2.0, 1.0, 1.0])
    b = dict(id="solid", instance="b", size=[6.0, 3.0, 1.0])
    assert not verify_measures(book, [a, b])["issues"]
    assert verify_measures(book, [a, a])["issues"]
    assert verify_measures(book, [a])["issues"]
    book["counts"]["pin"] = 1
    book["bindings"]["pin"] = ["pin"]
    book["ratios"][0]["right"] = "pin"
    result = verify_measures(book, [a, b, dict(id="pin", instance="s", size=[1.0, 1.0, 1.0])])
    assert result["issues"] and result["checks"][0]["maximum"] == 6.0


@pytest.mark.parametrize("locked", [False, True])
def test_real_mesh_fit_preserves_center_equal_axes_and_prior_spec(locked: bool) -> None:
    task, files = _task()
    source = _scene()
    if locked:
        source["objects"][0]["rotation"] = [1.0, 0.0, 0.0]
    initial = deepcopy(source)
    plan = dict(
        proportions="直方体",
        members=[dict(id="solid", shape="长条体", tier="core", joint="free")],
        joints=[],
    )
    targets = Structure.model_validate(dict(forms=[_form()], branches=[], supports=[]))
    result = fit_measures(task, source, plan, targets, _book())
    assert source == initial and not task.calls
    assert json.loads(files["measure-fit.json"])["adopted"] is (not locked)
    if locked:
        assert result is source
    else:
        part = result["objects"][0]
        assert part["position"] == pytest.approx([1, 2, 0], abs=1e-6)
        assert part["scale"][1] == part["scale"][2]
        assert not verify_measures(_book(), measure_core(result, plan, targets)["forms"])["issues"]


def test_after_layout_uniform_scale_ok_but_distortion_and_removal_fail() -> None:
    a = _scene()
    b = deepcopy(a)
    item = b["objects"][0]
    item.update(position=[0.0, 0.0, 1.0], scale=[4.7, 2.0, 2.0])
    b["objects"].insert(0, {**item, "id": "wall"})
    assert verify_rest_shape(a, b)["scale"] == pytest.approx(2.0)
    item["scale"] = [4.7, 2.1, 2.0]
    with pytest.raises(ValueError, match="接合"):
        verify_rest_shape(a, b)
    b["objects"].pop()
    with pytest.raises(ValueError, match="丢失"):
        verify_rest_shape(a, b)


def test_analytic_sections_are_selected_by_designer_only() -> None:
    f = FormTarget.model_validate({**_form(), "sections": "ellipsoid"})
    assert [s[1] for s in f.sections] == pytest.approx([0.6, 0.91651514, 1, 0.91651514, 0.6])
    samples = [[0.1, 0.4], [0.5, 1], [0.9, 0.34]]
    assert FormTarget.model_validate({**_form(), "sections": samples}).sections == samples
    assert FormTarget.model_validate(f.model_dump()) == f


def test_negative_cycle_contains_a_computable_conflict() -> None:
    with pytest.raises(ValueError, match="其余比例推出"):
        Expectations.model_validate(
            dict(
                roles=[dict(id="unit", feature="实体", core=True, count=1)],
                relations=[],
                ratios=[
                    _rule(2.4, 3.2),
                    {**_rule(1.3, 1.8), "ref": "z"},
                    {**_rule(0.6, 1.1), "dim": "z"},
                ],
            )
        )


def test_support_is_directional_and_cannot_replace_contact() -> None:
    support = dict(kind="support", load="unit", bases=["stand"])
    assert Relation.model_validate(support).base == "unit"
    with pytest.raises(ValueError, match="不可混用"):
        Relation.model_validate({**support, "base": "stand"})
    terms = dict(
        roles=[
            dict(id=k, feature="主体承力点", count=1, core=k == "unit") for k in ("unit", "stand")
        ],
        ratios=[_rule()],
    )
    touch = dict(kind="touch", base="unit", members=["stand"])
    plan = dict(
        members=[dict(id="solid", joint="touch", parent="plate"), dict(id="plate", joint="free")]
    )
    t = Structure.model_validate(
        dict(forms=[_form()], supports=[dict(load="solid", bases=["plate"])], branches=[])
    )

    def check(rows: list[Record]) -> list[Record]:
        return requirement_issues(
            plan,
            t,
            Expectations.model_validate({**terms, "relations": rows}),
            {"unit": ["solid"], "stand": ["plate"]},
        )

    assert [e["code"] for e in check([touch])] == ["support_conflict"]
    assert not check([touch, support])
