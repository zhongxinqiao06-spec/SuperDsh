"""T00 只检查本轮结构化意图，不推断用户原话、不调模型、不授予执行权限。"""

from collections.abc import Iterable, Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

type _Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
type _Keys = Annotated[list[_Key], Field(max_length=32)]
type _Action = Literal[
    "consult", "analyze", "create", "edit", "select", "wait", "query", "cancel", "deliver", "stop"
]
type _Role = Literal[
    "source", "reference", "style", "target", "selection", "candidate", "receipt", "pending_receipt"
]
_TARGETS = {
    "analyze": {"source", "reference", "style", "target", "selection", "candidate"},
    "edit": {"target", "selection", "candidate"},
    "select": {"candidate"},
    "deliver": {"candidate"},
    "query": {"receipt", "pending_receipt"},
    "cancel": {"receipt"},
}
_CHANGES = {"create", "edit", "select", "cancel", "deliver"}


class IntentError(ValueError):
    """上层需重新获取上下文或修正计划，错误不回显未经授权的输入。"""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class IntentContext(_Strict):
    """由应用从本轮授权快照生成，只向模型提供不透明范围标签与本轮可见别名。"""

    scope: _Key
    allowed_actions: tuple[_Action, ...] = Field(max_length=16)
    references: dict[_Key, _Role] = Field(max_length=64)
    forbidden: tuple[_Key, ...] = Field(max_length=32)
    required_conditions: dict[_Action, tuple[_Key, ...]] = Field(max_length=16)
    satisfied: tuple[_Key, ...] = Field(max_length=32)


class _Step(_Strict):
    id: _Key
    action: _Action
    target: _Key | None = None
    refs: _Keys = Field(default_factory=list)
    dependsOn: _Keys = Field(default_factory=list)
    requires: _Keys = Field(default_factory=list)
    preserve: _Keys = Field(default_factory=list)
    question: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
        | None
    ) = None


class IntentPlan(_Strict):
    """Flash 的候选计划。没有身份、绑定、已完成、已批准等可伪造的执行字段。"""

    scope: _Key
    forbidden: _Keys = Field(default_factory=list)
    steps: list[_Step] = Field(min_length=1, max_length=16)


def _keys(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise IntentError("上下文的别名、条件和动作须分别列出")
    return tuple(values)


def intent_context(
    *,
    scope: str,
    allowed_actions: Iterable[str] = ("consult", "wait"),
    references: Mapping[str, str] | None = None,
    forbidden: Iterable[str] = (),
    required_conditions: Mapping[str, Iterable[str]] | None = None,
    satisfied: Iterable[str] = (),
) -> IntentContext:
    """复制宿主可信输入。账号、产品、目标、修订或授权变化时，调用方必须更新 scope。"""
    try:
        return IntentContext.model_validate(
            {
                "scope": scope,
                "allowed_actions": _keys(allowed_actions),
                "references": dict(references or {}),
                "forbidden": _keys(forbidden),
                "required_conditions": {
                    action: _keys(keys) for action, keys in (required_conditions or {}).items()
                },
                "satisfied": _keys(satisfied),
            }
        )
    except (ValidationError, TypeError, AttributeError) as error:
        raise IntentError("本轮意图上下文无效") from error


def _ordered(plan: IntentPlan) -> list[_Step]:
    # 对缺失依赖显式报错，避免拓扑排序将它当成一个无前置条件的新节点。
    steps = {step.id: step for step in plan.steps}
    if len(steps) != len(plan.steps):
        raise IntentError("计划内的步骤标识重复")
    graph: TopologicalSorter[str] = TopologicalSorter()
    for step in plan.steps:
        if set(step.dependsOn) - steps.keys():
            raise IntentError("计划包含不存在的前置步骤")
        graph.add(step.id, *step.dependsOn)
    try:
        return [steps[key] for key in graph.static_order()]
    except CycleError:
        raise IntentError("计划步骤存在循环依赖") from None


def intent_check(context: IntentContext, plan: object) -> dict[str, object]:
    """校验已解析的 JSON 对象。返回候选步骤 ID，调用者仍须逐项复核真实权限及收据。"""
    try:
        parsed = IntentPlan.model_validate(plan)
    except ValidationError:
        raise IntentError("意图计划结构无效") from None
    if parsed.scope != context.scope:
        raise IntentError("本轮范围已变化，请重新核对原稿和授权")
    ordered = _ordered(parsed)
    forbidden = set(context.forbidden).union(parsed.forbidden)
    paused = any(step.action == "stop" for step in ordered)
    unknown = "pending_receipt" in context.references.values()
    blocked: dict[str, str] = {}
    waiting: dict[str, str] = {}
    ready: list[str] = []
    confirm: list[str] = []
    question: str | None = None
    for step in ordered:
        key, action = step.id, step.action
        refs = set(step.refs).union(step.preserve)
        if step.target:
            refs.add(step.target)
        required = set(context.required_conditions.get(action, ())).union(step.requires)
        if action in forbidden:
            blocked[key] = "forbidden"
        elif action not in context.allowed_actions:
            blocked[key] = "unavailable"
        elif refs - context.references.keys():
            blocked[key] = "reference_unavailable"
        elif step.target and context.references[step.target] not in _TARGETS.get(action, set()):
            blocked[key] = "target_mismatch"
        elif action == "edit" and step.target in step.preserve:
            blocked[key] = "protected_target"
        elif any(dep in blocked for dep in step.dependsOn):
            blocked[key] = "dependency_blocked"
        elif paused and action in _CHANGES:
            waiting[key] = "stopped"
        elif unknown and action in _CHANGES:
            waiting[key] = "check_receipt"
        elif step.dependsOn:
            # 上游可开始不等于已完成。取得真实结果后以新上下文重评剩余分支。
            waiting[key] = "dependency"
        elif not required.issubset(context.satisfied):
            waiting[key] = "condition"
        elif step.question or (action in _TARGETS and not step.target):
            waiting[key] = "clarification"
            question = question or step.question or "这次要处理的具体对象是哪一个？"
        elif action == "wait":
            waiting[key] = "user_choice"
        elif action in {"cancel", "deliver"}:
            confirm.append(key)
        else:
            ready.append(key)
    return {
        "scope": context.scope,
        "forbidden": sorted(forbidden),
        "order": [step.id for step in ordered],
        "ready": ready,
        "confirm": confirm,
        "waiting": waiting,
        "blocked": blocked,
        "question": question,
    }
