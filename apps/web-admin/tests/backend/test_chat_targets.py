"""初稿前的验收约束。仅以内存中的合成答复驱动会话，验证约束、冻结与重试边界。"""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_plan import Blueprint, blueprint
from toolkits.studio_chat.craft_targets import (
    Bearing,
    Branch,
    FormTarget,
    Structure,
    define_structure,
)
from toolkits.studio_chat.creative_session import (
    CallLimit,
    CreativeSession,
    InvalidCandidate,
    Record,
)
from toolkits.studio_chat.workspace import encode


def _form(key: str = "hub", cavity: str = "none") -> Record:
    return dict(
        id=key,
        axis=[0, 1, 0],
        kind="normal",
        size=[20, 6, 20],
        sections=[[0.1, 0.7], [0.5, 1], [0.9, 0.6]],
        cavity=cavity,
    )


def _structure() -> Record:
    return dict(
        forms=[_form("hub", "through"), _form("shell", "bowl")],
        branches=[dict(root="hub", arms=["pair", "tail"], count=3)],
        supports=[dict(load="shell", bases=["hub", "base"])],
    )


def _plan() -> Record:
    members = [
        dict(id="hub", shape="轴环", tier="core", profile="ring"),
        dict(id="shell", shape="内凹件", tier="core", profile="basin"),
        dict(id="pair", shape="对称件", tier="support", count=2),
        dict(id="tail", shape="另一枝", tier="detail"),
        dict(id="base", shape="支座", tier="support"),
    ]
    return Blueprint.model_validate(dict(proportions="合成结构", members=members)).model_dump()


def _lens() -> Lens:
    return Lens.model_validate(
        dict(
            title="合成",
            concept="冻结结构",
            rect=[100, 80, 1100, 620],
            silhouette="上下两层",
            form="assembly",
            motion="rigid",
            horizonY=350,
            groundY=620,
            fov=45,
            sky="#111111",
            horizon="#111111",
            fog="#111111",
            extinction=0,
            ambient=0.3,
            sun={"direction": [0, 1, 1]},
            bloom=0,
            ground="solid",
            floorColor="#aaaaaa",
            wave=0,
            reflection=0,
        )
    )


def test_valid_form_edges_and_no_silent_axis_normalization() -> None:
    form = _form("A" + "b" * 35)
    form.update(
        size=[5000, 2500, 2500],
        axis=[0.0001, 0, 0],
        kind="free",
        sections=[[0.25, 0.5], [0.5, 0.75], [0.75, 0.2]],
    )
    assert FormTarget.model_validate(form).model_dump() == form
    form.update(
        size=[0.01, 5000, 1],
        kind="long",
        axis=[0, -10000, 0],
        sections=[[i / 10, 1] for i in range(1, 10)],
    )
    assert FormTarget.model_validate(form).model_dump() == form
    form.update(kind="free", cavity="through")
    assert FormTarget.model_validate(form).axis == [0, -10000, 0]
    form["axis"] = [0, 0, 0]
    with pytest.raises(ValidationError):
        FormTarget.model_validate(form)


@pytest.mark.parametrize(
    "bad",
    [
        dict(id=""),
        dict(id="1bad"),
        dict(id="a.b"),
        dict(id="a" * 37),
        dict(id="支座"),
        dict(extra=1),
        dict(kind="auto"),
        dict(cavity="closed"),
        dict(kind="free"),
        dict(axis=[1, 0]),
        dict(axis=[1] * 4),
        dict(axis=[0, 0, 0]),
        dict(axis=[0, 0, 0.00009]),
        dict(axis=[0, 0, 10001]),
        dict(axis=[0, 1, float("nan")]),
        dict(size=[1, 1]),
        dict(size=[1] * 4),
        dict(size=[1, 0, 1]),
        dict(size=[1, 0.00999, 1]),
        dict(size=[1, 1e-320, 1]),
        dict(size=[1, 5000.01, 1]),
        dict(size=[1, "2", 3]),
        dict(size=[1, True, 1]),
        dict(size=[1, 2, float("inf")]),
    ],
)
def test_invalid_domain_or_types_are_not_coerced(bad: Record) -> None:
    with pytest.raises(ValidationError):
        FormTarget.model_validate({**_form(), **bad})


@pytest.mark.parametrize(
    "sections",
    [
        [[0.1, 1], [0.9, 1]],
        [[i / 11, 1] for i in range(1, 11)],
        [[0.1, 1], [0.5], [0.9, 1]],
        [[0.1, 1], [0.5, 1, 2], [0.9, 1]],
        [[0, 1], [0.5, 1], [0.9, 1]],
        [[0.1, 1], [0.5, 1], [1, 1]],
        [[0.1, 1], [0.1, 1], [0.9, 1]],
        [[0.2, 1], [0.1, 1], [0.9, 1]],
        [[0.26, 1], [0.5, 1], [0.9, 1]],
        [[0.1, 1], [0.5, 1], [0.74, 1]],
        [[0.1, 0.6], [0.5, 0.74], [0.9, 0.6]],
        [[0.1, 1], [0.5, 0], [0.9, 1]],
        [[0.1, 1], [0.5, 1.01], [0.9, 1]],
        [[0.1, 1], [float("nan"), 1], [0.9, 1]],
    ],
)
def test_cross_sections_require_coverage_order_and_normalized_width(
    sections: list[list[float]],
) -> None:
    with pytest.raises(ValidationError):
        FormTarget.model_validate({**_form(), "sections": sections})


def test_relationship_fields_and_repetition_limits() -> None:
    keys = [f"part{i}" for i in range(18)]
    arm = dict(root="a", arms=keys, count=32)
    base = dict(load="b", bases=keys)
    assert Branch.model_validate(arm).count == 32
    assert Bearing.model_validate(base).bases == keys
    change: Record
    for change in (
        dict(count=1),
        dict(count=33),
        dict(count=True),
        dict(count="3"),
        dict(root="bad-id"),
        dict(arms=[]),
        dict(arms=[*keys, "x"]),
        dict(arms=["1"]),
        dict(score=1),
    ):
        with pytest.raises(ValidationError):
            Branch.model_validate({**arm, **change})
    for change in (
        dict(load="1"),
        dict(bases=[]),
        dict(bases=[*keys, "x"]),
        dict(bases=["a/b"]),
        dict(score=1),
    ):
        with pytest.raises(ValidationError):
            Bearing.model_validate({**base, **change})


@pytest.mark.parametrize(("field", "maximum"), [("forms", 18), ("branches", 12), ("supports", 12)])
def test_structure_lists_are_mandatory_and_bounded(field: str, maximum: int) -> None:
    value = _structure()
    entry = value.pop(field)[0]
    with pytest.raises(ValidationError):
        Structure.model_validate(value)
    value[field] = [entry] * maximum
    Structure.model_validate(value)
    value[field].append(entry)
    with pytest.raises(ValidationError):
        Structure.model_validate(value)
    value[field] = []
    if field == "forms":
        with pytest.raises(ValidationError):
            Structure.model_validate(value)
    else:
        Structure.model_validate(value)


def test_bind_is_complete_and_order_independent_without_mutating_design() -> None:
    plan, raw = _plan(), _structure()
    raw["forms"].reverse()
    frozen = Structure.model_validate(raw)
    old = deepcopy((plan, raw))
    frozen.bind(plan)
    assert (plan, raw) == old
    assert frozen.model_dump() == raw
    assert Structure.model_validate_json(encode(frozen.model_dump())) == frozen
    with pytest.raises(ValueError, match="核心"):
        frozen.bind({"members": []})
    for forms in (
        raw["forms"][:1],
        raw["forms"] + [_form("base")],
        raw["forms"] + [raw["forms"][0]],
    ):
        with pytest.raises(ValueError, match="核心"):
            Structure.model_validate({**raw, "forms": forms}).bind(plan)


@pytest.mark.parametrize(
    ("index", "wrong"), [(0, "none"), (0, "bowl"), (1, "none"), (1, "through")]
)
def test_planned_cavity_cannot_be_weakened(index: int, wrong: str) -> None:
    raw = _structure()
    raw["forms"][index]["cavity"] = wrong
    with pytest.raises(ValueError, match=raw["forms"][index]["id"]):
        Structure.model_validate(raw).bind(_plan())


@pytest.mark.parametrize(
    ("table", "key", "names"), [("branches", "root", "arms"), ("supports", "load", "bases")]
)
def test_bind_rejects_unknown_references_self_links_and_repeated_rows(
    table: str, key: str, names: str
) -> None:
    raw = _structure()
    row = raw[table][0]
    for bad in (
        [row, row],
        [{**row, key: "ghost"}],
        [{**row, names: ["ghost"]}],
        [{**row, names: [row[key]]}],
        [{**row, names: ["base", "base"]}],
    ):
        with pytest.raises(ValueError, match="重复|未声明"):
            Structure.model_validate({**raw, table: bad}).bind(_plan())


def test_expanded_branch_count_is_bound_to_original_plan() -> None:
    plan = _plan()
    target = Structure.model_validate(_structure())
    target.bind(plan)
    plan["members"][2]["count"] = 3
    with pytest.raises(ValueError, match="4"):
        target.bind(plan)
    assert target.branches[0].count == 3


def _session(
    *answers: Record, budget: int = 6
) -> tuple[CreativeSession, list[Record], dict[str, bytes]]:
    calls: list[Record] = []
    log: dict[str, bytes] = {}

    def respond(request: Record) -> Record:
        calls.append(request)
        return dict(
            model="deepseek-flash",
            choices=[
                dict(finish_reason="stop", message={"content": json.dumps(answers[len(calls) - 1])})
            ],
        )

    return CreativeSession("合成设计", respond, journal=log.__setitem__, budget=budget), calls, log


def test_only_valid_design_is_frozen_and_retry_sees_the_binding_error() -> None:
    plan = _plan()
    plan["candidate"] = "不得带入已有几何"
    original = deepcopy(plan)
    bad = _structure()
    bad["branches"][0]["count"] = 2
    answer = _structure()
    task, calls, log = _session(bad, answer)
    result = define_structure(task, _lens(), plan)
    assert plan == original
    assert len(calls) == task.calls == 2
    context = json.loads(calls[0]["messages"][1]["content"])
    assert set(context["必填清单"]) == {"hub", "shell"}
    assert context["可用于分叉和支撑的全部ID及数量"]["pair"] == 2
    assert plan["candidate"] not in str(calls)
    assert "hub" in json.loads(log["core-design-1-invalid.json"])["reason"]
    assert "分枝总数" in calls[1]["messages"][1]["content"]
    assert json.loads(log["core-targets.json"]) == answer == result.model_dump()
    answer["forms"].clear()
    assert len(result.forms) == 2
    assert encode(result.model_dump()) == log["core-targets.json"]


def test_blueprint_retries_at_nineteen_cores_and_freezes_eighteen() -> None:
    members: list[Record] = [
        dict(id=f"piece{i}", shape="部件", tier="core", faces=12) for i in range(19)
    ]
    too_many = dict(proportions="合成边界", members=members)
    accepted = dict(
        proportions="合成边界", members=[*members[:-1], {**members[-1], "tier": "detail"}]
    )
    raw = dict(forms=[_form(row["id"]) for row in members[:-1]], branches=[], supports=[])
    task, calls, log = _session(too_many, accepted, raw)
    lens = _lens()
    plan = blueprint(task, lens)
    target = define_structure(task, lens, plan)
    assert len(calls) == 3
    assert "18" in json.loads(log["assembly-plan-1-invalid.json"])["reason"]
    assert len(plan["members"]) == 19 and len(target.forms) == 18
    assert all(f.id != "piece18" for f in target.forms)


@pytest.mark.parametrize(("budget", "used", "attempts"), [(1, 0, 1), (4, 2, 2), (8, 1, 3)])
def test_invalid_answers_exhaust_at_most_three_attempts_without_a_partial_contract(
    budget: int, used: int, attempts: int
) -> None:
    task, calls, log = _session(*([{"forms": []}] * attempts), budget=budget)
    task.calls = used
    with pytest.raises(InvalidCandidate, match="core-design"):
        define_structure(task, _lens(), _plan())
    assert len(calls) == attempts and task.calls == used + attempts
    assert set(log) == {f"core-design-{i + 1}-invalid.json" for i in range(attempts)}


def test_no_budget_or_wrong_provider_does_not_freeze_or_retry() -> None:
    task, calls, log = _session(budget=1)
    task.calls = 1
    with pytest.raises(CallLimit):
        define_structure(task, _lens(), _plan())
    assert not calls and not log
    fake = CreativeSession("合成设计", lambda _: {"model": "other"}, journal=log.__setitem__)
    with pytest.raises(ValueError, match="响应模型"):
        define_structure(fake, _lens(), _plan())
    assert fake.calls == 1 and not log
