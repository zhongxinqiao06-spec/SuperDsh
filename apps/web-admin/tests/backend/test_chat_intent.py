"""T00 结构化计划对照，不用关键词猜测意图，也不启动模型或工具。"""

import pytest

from toolkits.studio_chat.intent import IntentError, intent_check, intent_context


def test_default_is_consultation_and_forbidden_dependencies_do_not_block_other_work() -> None:
    context = intent_context(scope="turn1", forbidden=["share"])
    result = intent_check(
        context,
        {
            "scope": "turn1",
            "forbidden": ["deliver"],
            "steps": [
                {"id": "ask", "action": "consult"},
                {"id": "draft", "action": "create"},
                {"id": "save", "action": "deliver"},
                {"id": "later", "action": "consult", "dependsOn": ["draft"]},
            ],
        },
    )
    assert result["forbidden"] == ["deliver", "share"]
    assert result["ready"] == ["ask"]
    assert result["blocked"] == {
        "draft": "unavailable",
        "save": "forbidden",
        "later": "dependency_blocked",
    }


def test_first_missing_target_prompts_once_and_creation_needs_no_reference() -> None:
    context = intent_context(scope="turn", allowed_actions=["analyze", "edit", "create", "wait"])
    result = intent_check(
        context,
        {
            "scope": "turn",
            "steps": [
                {"id": "inspect", "action": "analyze", "question": "要核对哪张图片？"},
                {"id": "fix", "action": "edit", "question": "要改哪一稿？"},
                {"id": "new", "action": "create"},
                {"id": "pick", "action": "wait"},
            ],
        },
    )
    assert result["question"] == "要核对哪张图片？"
    assert result["waiting"] == {
        "inspect": "clarification",
        "fix": "clarification",
        "pick": "user_choice",
    }
    assert result["ready"] == ["new"]


def test_authorized_copy_cannot_be_retargeted_to_style_source_or_older_scope() -> None:
    aliases = {"img": "target", "sample": "style", "copy": "candidate"}
    context = intent_context(scope="rev1", references=aliases, allowed_actions=["edit", "select"])
    aliases["sample"] = "target"
    steps = [
        {"id": "good", "action": "edit", "target": "img", "refs": ["sample"]},
        {"id": "style", "action": "edit", "target": "sample"},
        {"id": "protected", "action": "edit", "target": "img", "preserve": ["img"]},
        {"id": "pick", "action": "select", "target": "copy"},
        {"id": "other", "action": "edit", "target": "private_alias"},
    ]
    result = intent_check(context, {"scope": "rev1", "steps": steps})
    assert result["ready"] == ["good", "pick"]
    assert result["blocked"] == {
        "style": "target_mismatch",
        "protected": "protected_target",
        "other": "reference_unavailable",
    }
    assert "private_alias" not in str(result)
    with pytest.raises(IntentError, match="范围"):
        intent_check(context, {"scope": "rev2", "steps": steps})


def test_trusted_condition_cannot_be_removed_and_delivery_still_needs_approval() -> None:
    def check(satisfied: list[str]) -> dict[str, object]:
        context = intent_context(
            scope="turn",
            references={"chosen": "candidate"},
            allowed_actions=["deliver"],
            required_conditions={"deliver": ["selected"]},
            satisfied=satisfied,
        )
        step = {"id": "save", "action": "deliver", "target": "chosen", "requires": ["checked"]}
        return intent_check(context, {"scope": "turn", "steps": [step]})

    assert check(["checked"])["waiting"] == {"save": "condition"}
    assert check(["selected"])["waiting"] == {"save": "condition"}
    result = check(["checked", "selected"])
    assert not result["ready"]
    assert result["confirm"] == ["save"]


def test_predecessor_is_not_a_completed_receipt_and_unrelated_steps_are_available() -> None:
    context = intent_context(scope="turn", allowed_actions=["create", "deliver", "consult"])
    result = intent_check(
        context,
        {
            "scope": "turn",
            "steps": [
                {"id": "file", "action": "deliver", "dependsOn": ["draft"]},
                {"id": "draft", "action": "create"},
                {"id": "text", "action": "consult"},
            ],
        },
    )
    assert result["order"] == ["draft", "text", "file"]
    assert result["ready"] == ["draft", "text"]
    assert result["waiting"] == {"file": "dependency"}
    assert not result["confirm"]


def test_uncertain_submission_is_checked_before_new_writes_and_stop_is_not_cancel() -> None:
    pending = intent_context(
        scope="turn",
        allowed_actions=["query", "create"],
        references={"job": "pending_receipt"},
    )
    steps = [{"id": "new", "action": "create"}, {"id": "q", "action": "query", "target": "job"}]
    result = intent_check(pending, {"scope": "turn", "steps": steps})
    assert result["ready"] == ["q"]
    assert result["waiting"] == {"new": "check_receipt"}
    current = intent_context(
        scope="turn",
        allowed_actions=["stop", "cancel"],
        references={"job": "receipt"},
    )
    cancel = {"id": "cancel", "action": "cancel", "target": "job"}
    stopped = intent_check(
        current,
        {"scope": "turn", "steps": [cancel, {"id": "pause", "action": "stop"}]},
    )
    assert stopped["ready"] == ["pause"]
    assert stopped["waiting"] == {"cancel": "stopped"}
    assert not stopped["confirm"]
    assert intent_check(current, {"scope": "turn", "steps": [cancel]})["confirm"] == ["cancel"]


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [{"id": "q", "action": "consult"}] * 2,
        [{"id": str(n), "action": "consult"} for n in range(17)],
        [{"id": "q", "action": "consult", "dependsOn": ["missing"]}],
        [{"id": "q", "action": "consult", "dependsOn": ["q"]}],
        [
            {"id": "a", "action": "create", "dependsOn": ["b"]},
            {"id": "b", "action": "create", "dependsOn": ["a"]},
        ],
        [{"id": "q", "action": "consult", "target": "../source"}],
        [{"id": "q", "action": "consult", "question": "   "}],
        [{"id": "q", "action": "deliver", "approved": True}],
        [{"id": "q", "action": "run_shell"}],
    ],
)
def test_rejects_invalid_plan_graph_and_forged_privileges(steps: object) -> None:
    with pytest.raises(IntentError):
        intent_check(intent_context(scope="turn"), {"scope": "turn", "steps": steps})


def test_rejects_invalid_context_and_extra_authority_in_flash_output() -> None:
    with pytest.raises(IntentError):
        intent_context(scope="turn", forbidden="deliver")
    with pytest.raises(IntentError):
        intent_context(scope="turn", references={"other": "admin"})
    with pytest.raises(IntentError):
        intent_check(
            intent_context(scope="turn"),
            {"scope": "turn", "satisfied": ["anything"], "steps": [{"id": "a", "action": "wait"}]},
        )
