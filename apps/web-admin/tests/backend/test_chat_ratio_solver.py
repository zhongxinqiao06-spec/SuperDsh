"""比例区间投影只产生可评审的设计副本，覆盖联立求解、等边、排序和不满足条件的回退。"""

from copy import deepcopy
from math import sqrt

import pytest

from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_ratio_solver import project_ratios
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _ratio(a: str, b: str, low: float, high: float, dim: str = "x", ref: str = "x") -> Record:
    return dict(left=a, right=b, dim=dim, ref=ref, low=low, high=high)


def _scene(
    sizes: dict[str, list[float]],
    ratios: list[Record],
    bindings: dict[str, list[str]] | None = None,
) -> tuple[Record, Structure, Expectations, dict[str, list[str]]]:
    members = [
        dict(id=key, profile="volume", tier="core", faces=400, shape="主体块") for key in sizes
    ]
    plan = validated_plan(dict(proportions="独立单件", members=members))
    targets = Structure.model_validate(
        {
            "forms": [
                dict(
                    id=key,
                    size=size,
                    axis=[1, 0, 0],
                    kind="long" if size[0] > 2 * min(size) else "free",
                    sections=[[0.12, 0.8], [0.5, 1.0], [0.88, 0.8]],
                    cavity="none",
                )
                for key, size in sizes.items()
            ],
            "branches": [],
            "supports": [],
        }
    )
    mapping = bindings or {key: [key] for key in sizes}
    needs = Expectations.model_validate(
        {
            "roles": [
                dict(id=k, feature="独立角色", count=len(v), core=True) for k, v in mapping.items()
            ],
            "relations": [],
            "ratios": ratios,
        }
    )
    return plan, targets, needs, mapping


def test_weighted_minimum_respects_locked_axes_and_unrelated_parts() -> None:
    inputs = _scene({"a": [2, 2, 2], "b": [4, 1, 1], "c": [9, 2, 3]}, [_ratio("b", "a", 4, 6)])
    original = deepcopy(inputs)
    candidate, log = project_ratios(*inputs)
    assert original == inputs and {r["id"] for r in log} == {"a", "b"}
    # 初始比为 2。最邻近的对数投影使三条等长边各缩 2^(1/4)，另一边增 2^(3/4)。
    scalar = 2**0.75
    assert candidate.forms[0].size == pytest.approx([scalar] * 3)
    assert candidate.forms[1].size == pytest.approx([4 * scalar, 1, 1])
    assert candidate.forms[2] == inputs[1].forms[2]
    assert not requirement_issues(inputs[0], candidate, inputs[2], inputs[3])
    assert project_ratios(inputs[0], candidate, *inputs[2:]) == (candidate, [])
    log[0]["after"][0] = 42
    assert candidate.forms[0].size[0] != 42
    candidate.forms[2].sections[0][1] = 0.1
    assert original == inputs


def test_same_terminal_profile_is_preserved_even_under_one_sided_pressure() -> None:
    plan, targets, needs, bindings = _scene(
        {"a": [4] * 3, "b": [4] * 3, "c": [6, 1, 1]},
        [_ratio("a", "b", 0.95, 1.05), _ratio("c", "a", 2, 3)],
    )
    plan["joints"] = [
        dict(child="c", parent="a", end="start"),
        dict(child="c", parent="b", end="end"),
    ]
    candidate, changes = project_ratios(plan, targets, needs, bindings)
    assert len(changes) == 3 and candidate.forms[0].size == candidate.forms[1].size
    assert not requirement_issues(plan, candidate, needs, bindings)


def test_two_roles_project_all_cross_pairs_and_protect_symmetry() -> None:
    inputs = _scene(
        {"a": [3, 3, 3], "b": [6, 6, 6], "c": [8, 8, 8], "d": [10, 10, 10]},
        [_ratio("group", "pair", 1, 1, dim="max", ref="min")],
        {"group": ["a", "b"], "pair": ["c", "d"]},
    )
    candidate, log = project_ratios(*inputs)
    assert len(log) == 4
    mean = (3 * 6 * 8 * 10) ** 0.25
    for form in candidate.forms:
        assert form.size == pytest.approx([mean] * 3)
        assert len(set(form.size)) == 1
    assert not requirement_issues(inputs[0], candidate, inputs[2], inputs[3])


def test_chain_constraints_solve_together_regardless_of_input_order() -> None:
    inputs = _scene(
        {"a": [4] * 3, "b": [4] * 3, "c": [4] * 3},
        [_ratio("a", "b", 2, 3), _ratio("b", "c", 2, 3), _ratio("a", "c", 1, 5)],
    )
    candidate, changes = project_ratios(*inputs)
    assert changes
    assert [f.size[0] for f in candidate.forms] == pytest.approx([8, 4, 2])
    inputs[2].ratios.reverse()
    assert project_ratios(*inputs)[0] == candidate


def test_one_role_with_multiple_prototypes_does_not_cross_mix_sizes() -> None:
    inputs = _scene(
        {"a": [6, 1, 1], "b": [60, 10, 10]},
        [_ratio("parts", "parts", 3, 4, dim="max", ref="min")],
        {"parts": ["a", "b"]},
    )
    candidate, changes = project_ratios(*inputs)
    assert len(changes) == 2
    for f in candidate.forms:
        assert max(f.size) / min(f.size) == pytest.approx(4)
        assert f.size[1] == f.size[2]
    assert candidate.forms[1].size == pytest.approx([v * 10 for v in candidate.forms[0].size])


def test_absolute_dimension_limits_participate_in_projection() -> None:
    inputs = _scene({"a": [5000] * 3, "b": [5000] * 3}, [_ratio("a", "b", 2, 3)])
    candidate, changes = project_ratios(*inputs)
    assert changes and candidate.forms[0].size == pytest.approx([5000] * 3)
    assert candidate.forms[1].size == pytest.approx([2500] * 3)


def test_projection_can_shrink_two_distinct_axes_without_swapping_them() -> None:
    inputs = _scene({"a": [9, 3, 1]}, [_ratio("a", "a", 3, 4, "x", "y")])
    assert project_ratios(*inputs) == (inputs[1], [])
    inputs = _scene({"a": [9, 3, 1]}, [_ratio("a", "a", 4, 5, "x", "y")])
    candidate, changes = project_ratios(*inputs)
    assert changes and candidate.forms[0].size == pytest.approx([sqrt(27 * 4), sqrt(27 / 4), 1])


@pytest.mark.parametrize(
    "ratio",
    [
        _ratio("a", "a", 1.3, 2, "z", "min"),
        _ratio("a", "a", 1.1, 2.3, "max", "x"),
        _ratio("a", "a", 1.3, 2, "y", "x"),
        _ratio("a", "a", 1, 1, "x", "y"),
        _ratio("a", "a", 1.3, 2, "y", "z"),
    ],
)
def test_no_hidden_axis_swaps_or_splitting_equal_dimensions(ratio: Record) -> None:
    inputs = _scene({"a": [8, 2, 2]}, [ratio])
    assert project_ratios(*inputs) == (inputs[1], [])


def test_keep_unresolved_shape_problems_and_non_numeric_requirements() -> None:
    plan, targets, needs, bindings = _scene(
        {"a": [8, 2, 2], "b": [2, 2, 2]}, [_ratio("a", "b", 2, 3)]
    )
    targets.forms[0].axis = [0, 1, 0]
    assert project_ratios(plan, targets, needs, bindings) == (targets, [])
    targets.forms[0].axis = [1, 0, 0]
    for bad in (
        {},
        {"a": ["a"], "b": []},
        {"a": ["a"], "b": ["a"]},
        {"a": ["a"], "b": ["missing"]},
    ):
        assert project_ratios(plan, targets, needs, bad) == (targets, [])
    assert project_ratios(plan, targets, needs, bindings)[1]
    needs.roles[0].count = 2
    assert project_ratios(plan, targets, needs, bindings) == (targets, [])


def test_candidate_failing_form_rules_is_never_returned() -> None:
    plan, targets, needs, bindings = _scene(
        {"a": [8, 2, 2]}, [_ratio("a", "a", 1.1, 1.15, "max", "min")]
    )
    plan["members"][0]["profile"] = "rod"
    assert project_ratios(plan, targets, needs, bindings) == (targets, [])


def test_impossible_upper_bound_has_no_partial_candidate() -> None:
    inputs = _scene({"a": [1, 1, 1], "b": [1, 1, 1]}, [_ratio("a", "b", 600000, 700000)])
    assert project_ratios(*inputs) == (inputs[1], [])
