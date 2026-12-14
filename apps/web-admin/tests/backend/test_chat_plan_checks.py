"""只用合成描述和冻结结构检查数量承诺、明确从属及有限的主轴修正。"""

from copy import deepcopy

import pytest

from toolkits.studio_chat.craft_plan import Blueprint
from toolkits.studio_chat.craft_plan_checks import align_principal_axes, commitments, plan_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _plan(**overrides: Record) -> Record:
    members = [
        {
            "id": key,
            "shape": "普通件",
            "tier": "core" if key == "hub" else "support",
            **overrides.get(key, {}),
        }
        for key in ("hub", "pair", "extra", "other")
    ]
    return Blueprint.model_validate(dict(proportions="合成描述", members=members)).model_dump()


def _targets(
    *, branches: list[Record] | None = None, supports: list[Record] | None = None, **values: object
) -> Structure:
    form = {
        "id": "hub",
        "kind": "long",
        "axis": [1, 0, 0],
        "size": [100, 10, 10],
        "sections": [[0.1, 0.8], [0.5, 1], [0.9, 0.8]],
        "cavity": "none",
        **values,
    }
    return Structure.model_validate(
        dict(forms=[form], branches=branches or [], supports=supports or [])
    )


def _check(plan: Record, target: Structure, brief: str = "") -> list[tuple[str, str]]:
    claims = commitments(brief, plan)
    previous = deepcopy((plan, target, claims))
    rows = plan_issues(plan, target, claims)
    assert (plan, target, claims) == previous
    return [(r["code"], r["id"]) for r in rows]


@pytest.mark.parametrize(
    ("text", "kind", "count"),
    [
        ("分出左右两条支臂", "fork", 2),
        ("分成对称双叶", "fork", 2),
        ("三叉腿", "fork", 3),
        ("末端分岔上下四枝", "fork", 4),
        ("分成12支臂", "fork", 12),
        ("分出32片叶", "fork", 32),
        ("非对称分成两枝", "fork", 2),
        ("采用非对称三叉结构", "fork", 3),
        ("由四根横杆共同支撑", "support", 4),
        ("由两根不锈钢管支撑", "support", 2),
        ("由两块非金属板共同支撑", "support", 2),
        ("由四根无缝立柱承托", "support", 4),
        ("由12只小脚直接承托", "support", 12),
        ("由两座支架托起", "support", 2),
        ("由九枚小块承重", "support", 9),
    ],
)
def test_explicit_words_keep_quantity_and_original_evidence(
    text: str, kind: str, count: int
) -> None:
    rows = commitments(text, _plan())
    assert len(rows) == 1
    assert (rows[0]["id"], rows[0]["kind"], rows[0]["count"]) == ("", kind, count)
    assert rows[0]["evidence"] and rows[0]["evidence"] in text


@pytest.mark.parametrize(
    "text",
    [
        "两侧对称，三段弯曲，表面八条细纹",
        "两份草图，圆环均有一个孔",
        "分叉造型，多点支撑",
        "分成1枝",
        "分成33枝",
        "由33根立柱承重",
        "132叉结构",
        "不要分成两枝",
        "不分成两枝",
        "不由三根脚架支撑",
        "不是分叉三枝，而是单根",
        "不必分成两叉",
        "不使用三叉腿",
        "不要在中间分为两瓣",
        "去掉三叉端",
        "由三根饰条组成但不承重",
        "由两片装饰物组成但不直接支撑",
        "由三只装饰脚组成但未共同承重",
        "由两根横杆组成，不能直接承托",
        "由三根饰条组成,均不承重",
        "由两条线表示。支撑另设",
    ],
)
def test_unquantified_negated_or_out_of_range_text_is_not_a_commitment(text: str) -> None:
    assert commitments(text, _plan()) == []


@pytest.mark.parametrize(("text", "count"), [("十二叉结构", 12), ("二十六叉臂", 26)])
def test_compound_number_is_never_misread_as_its_last_digit(text: str, count: int) -> None:
    # 尚未覆盖的数词可留给语义复核，禁止仅截最后一位并据此要求错误的数量。
    assert commitments(text, _plan()) in (
        [],
        [dict(kind="fork", id="", count=count, evidence=text)],
    )


@pytest.mark.parametrize(
    "text",
    ["无需上色，分成两片叶", "无缝主体分成两片叶", "无纹理,分成两片叶", "不分成三枝。分成两片叶"],
)
def test_negative_does_not_cross_a_clause_or_describe_an_unrelated_attribute(text: str) -> None:
    assert commitments(text, _plan()) == [dict(kind="fork", id="", count=2, evidence="分成两片叶")]


def test_repeated_synonyms_merge_across_sources_without_merging_distinct_design_ids() -> None:
    plan = _plan(hub=dict(shape="分成两枝，分叉2枝。由两根脚承托"), other=dict(shape="分成两枝"))
    plan["proportions"] = "分成二枝；由2根支柱承托"
    rows = commitments("分为两枝。分成3枝。", plan)
    assert sorted((r["kind"], r["id"], r["count"]) for r in rows) == [
        ("fork", "", 3),
        ("fork", "hub", 2),
        ("fork", "other", 2),
        ("support", "hub", 2),
    ]
    assert (
        next(r["evidence"] for r in rows if r["id"] == "hub" and r["kind"] == "fork") == "分成两枝"
    )


@pytest.mark.parametrize(("arms", "count"), [(["pair"], 2), (["pair", "extra"], 3)])
def test_branch_can_use_a_single_repeated_design_or_multiple_distinct_arms(
    arms: list[str], count: int
) -> None:
    plan = _plan(hub=dict(shape=f"分成{count}枝"), pair=dict(count=2))
    target = _targets(branches=[dict(root="hub", arms=arms, count=count)])
    assert not _check(plan, target)
    assert _check(plan, _targets()) == [("missing_fork", "hub")]


def test_branch_requires_one_independent_root_and_matching_design_evidence() -> None:
    target = _targets(branches=[dict(root="hub", arms=["pair", "extra"], count=2)])
    assert not _check(_plan(), target, "分出两枝")
    assert not _check(_plan(pair=dict(shape="两叉臂")), target)
    assert _check(_plan(hub=dict(count=2)), target, "分出两枝") == [("missing_fork", "subject")]
    assert _check(_plan(other=dict(shape="分出两枝")), target) == [("missing_fork", "other")]
    assert _check(_plan(), target, "分出三枝") == [("missing_fork", "subject")]
    assert _check(_plan(hub=dict(shape="分出两枝", count=2)), _targets()) == [
        ("missing_fork", "hub")
    ]


def test_support_counts_direct_instances_only_and_does_not_borrow_another_load() -> None:
    plan = _plan(hub=dict(shape="由三只脚共同支撑"), pair=dict(count=2))
    target = _targets(supports=[dict(load="hub", bases=["pair", "extra"])])
    assert not _check(plan, target)
    assert _check(plan, _targets(supports=[dict(load="other", bases=["pair", "extra"])])) == [
        ("missing_support", "hub")
    ]
    indirect = _targets(
        supports=[dict(load="hub", bases=["extra"]), dict(load="extra", bases=["pair"])]
    )
    assert _check(plan, indirect) == [("missing_support", "hub")]
    assert _check(plan, target, "由四座基台承重") == [("missing_support", "subject")]
    assert not _check(
        _plan(pair=dict(count=3)),
        _targets(supports=[dict(load="hub", bases=["pair"])]),
        "由三个支脚承托",
    )


def test_count_evidence_does_not_clear_geometry_or_relation_conflicts() -> None:
    plan = _plan(pair=dict(count=2, parent="hub", joint="clearance"))
    target = _targets(supports=[dict(load="hub", bases=["pair"])], axis=[0, 0, 1])
    assert set(_check(plan, target, "由两个支座承托")) == {
        ("long_axis", "hub"),
        ("clearance_touch", "pair"),
    }
    with pytest.raises(ValueError, match="分枝总数"):
        plan_issues(plan, _targets(branches=[dict(root="hub", arms=["pair"], count=3)]), [])


@pytest.mark.parametrize(
    ("kind", "axis", "size", "expected"),
    [
        ("long", [0, -2, 0], [100, 9, 12], [-1, 0, 0]),
        ("normal", [3, 0, 0], [100, 90, 5], [0, 0, 1]),
    ],
)
def test_fix_single_unambiguous_cardinal_axis_preserves_sign_and_original(
    kind: str, axis: list[float], size: list[float], expected: list[float]
) -> None:
    target = _targets(kind=kind, axis=axis, size=size)
    saved = target.model_dump()
    result, changes = align_principal_axes(_plan(), target)
    assert changes == [dict(id="hub", before=axis, after=expected)]
    assert result.forms[0].axis == expected and not _check(_plan(), result)
    assert target.model_dump() == saved
    assert not align_principal_axes(_plan(), result)[1]
    result.forms[0].sections[0][1] = 0.5
    assert target.model_dump() == saved


@pytest.mark.parametrize(
    ("kind", "axis", "size", "cavity"),
    [
        ("long", [0.02, 0, 1], [100, 10, 5], "none"),
        ("normal", [1, 0.01, 0], [100, 50, 5], "none"),
        ("long", [0, 0, 1], [100, 100, 10], "none"),
        ("long", [0, 0, 1], [90, 60, 5], "none"),
        ("normal", [1, 0, 0], [100, 4, 4], "none"),
        ("normal", [1, 0, 0], [100, 80, 5], "through"),
        ("normal", [1, 0, 0], [100, 80, 5], "bowl"),
    ],
)
def test_oblique_ambiguous_or_opening_axes_remain_for_review_even_on_conflict(
    kind: str, axis: list[float], size: list[float], cavity: str
) -> None:
    target = _targets(kind=kind, axis=axis, size=size, cavity=cavity)
    plan = _plan()
    assert (f"{kind}_axis", "hub") in _check(plan, target)
    proposed, changes = align_principal_axes(plan, target)
    assert not changes and proposed == target and proposed is not target


def test_fix_rolls_back_if_another_conflict_remains_on_the_same_form() -> None:
    plan = _plan(hub=dict(profile="volume"))
    target = _targets(kind="normal", size=[100, 60, 0.1], axis=[1, 0, 0])
    assert ("normal_axis", "hub") in _check(plan, target)
    assert ("flat_volume", "hub") in _check(
        plan, _targets(kind="normal", size=[100, 60, 0.1], axis=[0, 0, 1])
    )
    proposed, changes = align_principal_axes(plan, target)
    assert not changes and proposed == target


def test_alignment_is_per_part_and_preserves_other_open_issues_and_relations() -> None:
    plan = _plan(pair=dict(tier="core"))
    raw = _targets(axis=[0, 0, 1], supports=[dict(load="hub", bases=["pair"])]).model_dump()
    raw["forms"].append({**raw["forms"][0], "id": "pair", "axis": [0, 1, 0.01]})
    target = Structure.model_validate(raw)
    proposed, changes = align_principal_axes(plan, target)
    assert [item["id"] for item in changes] == ["hub"]
    assert proposed.forms[1] == target.forms[1]
    assert proposed.supports == target.supports
    assert _check(plan, proposed) == [("long_axis", "pair")]
    assert target.model_dump() == raw
