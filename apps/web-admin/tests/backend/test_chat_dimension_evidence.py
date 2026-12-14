"""按冻结三轴尺寸独立检验有向数值证据、实例覆盖与浮点边界。无需模型或数据库。"""

from copy import deepcopy
from math import inf, nan, nextafter
from types import MappingProxyType

import pytest

from toolkits.studio_chat.craft_dimension_evidence import dimension_evidence
from toolkits.studio_chat.craft_expectations import Expectations
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_requirements import requirement_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.workspace import encode


def _role(key: str, count: int = 1) -> Record:
    return {"id": key, "feature": "需确认的承力件", "count": count, "core": True}


def _ratio(
    dim: str = "x",
    ref: str = "x",
    low: float = 0.15,
    high: float = 0.6,
    left: str = "cover",
    right: str = "shaft",
) -> Record:
    return dict(left=left, right=right, dim=dim, ref=ref, low=low, high=high)


def _design(
    sizes: dict[str, list[float]] | None = None,
    *,
    counts: dict[str, int] | None = None,
    roles: list[Record] | None = None,
    ratios: list[Record] | None = None,
) -> tuple[Record, Structure, Expectations]:
    sizes = sizes or {"cap": [3, 3, 3], "rod": [5, 0.8, 0.8]}
    counts = counts or {}
    plan = validated_plan(
        {
            "proportions": "两个独立部件",
            "members": [
                dict(id=k, shape="零件", tier="core", faces=520, count=counts.get(k, 1))
                for k in sizes
            ],
        }
    )
    targets = Structure.model_validate(
        {
            "forms": [
                dict(
                    id=k,
                    size=size,
                    axis=[1, 0, 0],
                    kind="long",
                    cavity="none",
                    sections=[[0.1, 0.5], [0.5, 1], [0.9, 0.5]],
                )
                for k, size in sizes.items()
            ],
            "branches": [],
            "supports": [],
        }
    )
    targets.bind(plan)
    needs = Expectations.model_validate(
        {
            "roles": roles or [_role("cover"), _role("shaft")],
            "relations": [],
            "ratios": ratios or [_ratio()],
        }
    )
    return plan, targets, needs


def _bind() -> dict[str, list[str]]:
    return {"cover": ["cap"], "shaft": ["rod"]}


def test_unbound_review_gets_formula_only_and_does_not_borrow_ids() -> None:
    p, t, n = _design({"cover": [3, 3, 3], "shaft": [5, 0.8, 0.8]})
    out = dimension_evidence(p, t, n, {})
    assert not out["complete"] and out["invalidRoles"] == {"cover": "待绑定", "shaft": "待绑定"}
    assert out["rows"][0]["ok"] is None and "minimum" not in out["rows"][0]
    assert "cover.x ÷ shaft.x" in out["prompt"] and "符合" not in out["prompt"]


def test_explicit_denominator_and_boundary_never_reversed_or_rounded_before_decision() -> None:
    p, t, n = _design()
    bindings = _bind()
    before = deepcopy((p, t, n, bindings))
    evidence = dimension_evidence(p, t, n, MappingProxyType(bindings))
    assert (p, t, n, bindings) == before
    assert evidence["complete"] and not evidence["invalidRoles"]
    assert "cap(3) ÷ rod(5) = 0.6" in evidence["prompt"]
    (row,) = evidence["rows"]
    assert row["ok"] is True
    assert (row["numerator"], row["denominator"]) == ("cover.x", "shaft.x")
    assert (
        row["minimum"]
        == row["maximum"]
        == dict(leftId="cap", rightId="rod", leftValue=3, rightValue=5, value=0.6)
    )
    assert row["upperMargin"] == 0 and row["lowerMargin"] == pytest.approx(0.45)
    t.forms[1].size[0] = 4
    changed = dimension_evidence(p, t, n, bindings)["rows"][0]
    assert row["maximum"]["value"] == 0.6 and changed["maximum"]["value"] == 0.75
    assert changed["upperMargin"] < 0 and changed["ok"] is False


@pytest.mark.parametrize(
    "value",
    [
        0.6,
        nextafter(0.6, -inf),
        nextafter(0.6, inf),
        0.6 + 1e-8,
        nextafter(0.6 + 1e-8, inf),
        0.15,
        nextafter(0.15, inf),
        nextafter(0.15, -inf),
        0.15 - 1e-8,
        nextafter(0.15 - 1e-8, -inf),
    ],
)
def test_epsilon_matches_requirement_issues(value: float) -> None:
    p, t, n = _design({"cap": [value, 1, 1], "rod": [1, 1, 1]})
    expected = not requirement_issues(p, t, n, _bind())
    row = dimension_evidence(p, t, n, _bind())["rows"][0]
    assert row["ok"] is expected
    assert row["minimum"]["value"] == value


def test_own_role_pairs_only_with_self_and_arrays_use_single_prototype_dimensions() -> None:
    p, t, n = _design(
        {"A": [4, 2, 1], "B": [40, 20, 1]},
        roles=[_role("body", 5)],
        counts={"A": 3, "B": 2},
        ratios=[_ratio("max", "y", 2, 2, left="body", right="body")],
    )
    row = dimension_evidence(p, t, n, {"body": ["A", "B"]})["rows"][0]
    assert row["prototypePairs"] == 2 and row["ok"] is True
    for key in ("minimum", "maximum"):
        assert row[key]["leftId"] == row[key]["rightId"]
        assert row[key]["value"] == 2


def test_between_groups_uses_all_cross_pairs_and_reports_both_failing_margins() -> None:
    p, t, n = _design(
        {"A": [4, 2, 1], "B": [12, 5, 3], "C": [5, 4, 5], "D": [12, 6, 3]},
        roles=[_role("cover", 2), _role("shaft", 2)],
        ratios=[_ratio("min", "z", 0.25, 0.9)],
    )
    report = dimension_evidence(p, t, n, {"cover": ["A", "B"], "shaft": ["C", "D"]})
    row = report["rows"][0]
    assert row["prototypePairs"] == 4 and row["ok"] is False
    assert row["minimum"] == dict(leftId="A", leftValue=1, rightId="C", rightValue=5, value=0.2)
    assert row["maximum"] == dict(leftId="B", leftValue=3, rightId="D", rightValue=3, value=1.0)
    assert row["lowerMargin"] == pytest.approx(-0.05) and row["upperMargin"] == pytest.approx(-0.1)
    assert "最小" in report["prompt"] and "最大" in report["prompt"]
    assert dimension_evidence(p, t, n, {"cover": ["B", "A"], "shaft": ["D", "C"]}) == report


@pytest.mark.parametrize(
    "bindings",
    [
        {"cover": [], "shaft": ["rod"]},
        {"cover": ["cap"]},
        {"cover": ["cap"], "shaft": ["cap"]},
        {"cover": ["cap", "cap"], "shaft": ["rod"]},
        {"cover": ["cap"], "shaft": ["unknown"]},
        {"cover": ["cap"], "shaft": ["rod"], "extra": []},
        {"cover": ["cap"], "shaft": ["rod"] * 27},
    ],
)
def test_untrusted_bindings_cannot_produce_a_success(bindings: dict[str, list[str]]) -> None:
    out = dimension_evidence(*_design(), bindings)
    assert not out["complete"] and all(row["ok"] is None for row in out["rows"])


def test_reused_entity_invalidates_both_roles_but_not_other_pairs() -> None:
    p, t, n = _design(
        {"cap": [3, 3, 3], "rod": [5, 0.8, 0.8], "b": [4, 2, 1]},
        roles=[_role("cover"), _role("shaft"), _role("other")],
        ratios=[_ratio(), _ratio("x", "y", 2, 2, "other", "other")],
    )
    out = dimension_evidence(p, t, n, {"cover": ["cap"], "shaft": ["cap"], "other": ["b"]})
    assert out["invalidRoles"] == {"cover": "重复占用", "shaft": "重复占用"}
    assert [r["ok"] for r in out["rows"]] == [None, True] and not out["complete"]


@pytest.mark.parametrize(
    "field", ["count", "core", "cavity", "nan", "negative", "extra", "duplicate", "ratio", "order"]
)
def test_no_false_evidence_after_revision(field: str) -> None:
    p, t, n = _design()
    if field == "count":
        p["members"][0]["count"] = 2
    elif field == "core":
        p["members"][0]["tier"] = "detail"
        t.forms.pop(0)
    elif field == "cavity":
        n.roles[0].cavity = "through"
    elif field == "nan":
        t.forms[0].size[0] = nan
    elif field == "negative":
        t.forms[0].size[0] = -1.0
    elif field == "extra":
        p["invalid"] = True
    elif field == "duplicate":
        p["members"].append(p["members"][0])
    elif field == "ratio":
        n.ratios[0].high = inf
    else:
        n.ratios[0].low = 3
    out = dimension_evidence(p, t, n, _bind())
    assert not out["complete"] and all(row["ok"] is None for row in out["rows"])
    assert encode(out)


def test_worst_case_prompt_bounded_without_dropping_any_rule() -> None:
    a, b = "a" * 36, "b" * 36
    p, t, n = _design(
        {a: [1, 2, 3], b: [3, 2, 1]},
        roles=[_role(a), _role(b)],
        ratios=[_ratio("x", "x", 0.15, 0.6, left=a, right=b)] * 24,
    )
    for bindings in ({a: [a], b: [b]}, {}):
        out = dimension_evidence(p, t, n, bindings)
        assert len(out["rows"]) == 24
        assert len(out["prompt"].encode()) <= 4096
        assert out["prompt"].count("#") == 24 or out["prompt"].count("÷") == 24
