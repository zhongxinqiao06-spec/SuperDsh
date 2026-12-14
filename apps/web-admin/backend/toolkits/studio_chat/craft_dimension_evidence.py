"""按独立清单中的原始除法方向复算设计包络。证据仅解释比例，不能批准装配稿。"""

from collections import Counter
from collections.abc import Mapping

from toolkits.studio_chat.craft_expectations import Expectations, Ratio
from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_requirements import comparisons, role_lengths
from toolkits.studio_chat.craft_targets import FormTarget, Structure
from toolkits.studio_chat.creative_session import Record

type _Bindings = Mapping[str, list[str]]
# 必须与 requirement_issues 的上下界比较完全一致。先比较再格式化，禁止把圆整值送回判定。
_EPS = 1e-8
_GUIDE = (
    "按 ratios 原顺序。左为分子，右为分母，严禁倒算。max/min 取单件最长/最短边。"
    "仅在独立核对角色与实物对应后使用。若改绑须重算，比例合格不代表结构合格。"
)


def _invalid(
    plan: Record,
    forms: dict[str, FormTarget],
    needs: Expectations,
    bindings: _Bindings,
    lengths: dict[str, float],
) -> dict[str, str]:
    members = {item["id"]: item for item in plan["members"]}
    if (
        len(bindings) > 26
        or set(bindings) - {r.id for r in needs.roles}
        or any(
            not isinstance(group, list)
            or len(group) > 26
            or any(not isinstance(k, str) or k not in members for k in group)
            for group in bindings.values()
        )
    ):
        raise ValueError("映射越界或引用非当前稿件")
    # 先统一计数再逐组核验，复用同一构件的所有角色都失去尺寸证据，避免先列者占用身份。
    occupied = Counter(k for group in bindings.values() for k in group)
    invalid = {}
    for role in needs.roles:
        ids = bindings.get(role.id, [])
        if not ids:
            invalid[role.id] = "待绑定"
        elif any(occupied[k] > 1 for k in ids):
            invalid[role.id] = "重复占用"
        elif role.segments and role.id not in lengths:
            invalid[role.id] = "缺少完整有序的链或链长证据"
        elif sum(members[k].get("count") or 1 for k in ids) != (role.segments or role.count):
            invalid[role.id] = "展开数不符"
        elif role.core and any(k not in forms for k in ids):
            invalid[role.id] = "缺少核心包络"
        elif role.cavity and any(forms[k].cavity != role.cavity for k in ids):
            invalid[role.id] = "空腔不符"
    return invalid


def _measure(
    rule: Ratio,
    forms: dict[str, FormTarget],
    bindings: _Bindings,
    invalid: dict[str, str],
    lengths: dict[str, float],
) -> Record:
    row: Record = {
        "numerator": f"{rule.left}.{rule.dim}",
        "denominator": f"{rule.right}.{rule.ref}",
        "low": rule.low,
        "high": rule.high,
        "ok": None,
    }
    if rule.left in invalid or rule.right in invalid:
        return row
    # 同源按单件，异源取全组合。阵列中的同型实例复用同一包络，不需要展开顶点或实例表。
    values = comparisons(rule, forms, bindings, lengths)

    def witness(v: tuple[float, str, float, str, float]) -> Record:
        value, a, x, b, y = v
        return {"leftId": a, "leftValue": x, "rightId": b, "rightValue": y, "value": value}

    least, greatest = min(values), max(values)
    lo, hi = least[0], greatest[0]
    row.update(
        prototypePairs=len(values),
        minimum=witness(least),
        maximum=witness(greatest),
        lowerMargin=lo - rule.low,
        upperMargin=rule.high - hi,
        ok=(lo >= rule.low - _EPS and hi <= rule.high + _EPS),
    )
    return row


def _num(value: float) -> str:
    return str(int(value)) if value.is_integer() else repr(value)


def _line(row: Record) -> str:
    formula = (
        f"{row['numerator']} ÷ {row['denominator']} ∈ [{_num(row['low'])},{_num(row['high'])}]"
    )
    if row["ok"] is None:
        return formula + "，待核对映射"

    def term(v: Record) -> str:
        return (
            f"{v['leftId']}({_num(v['leftValue'])}) ÷ "
            f"{v['rightId']}({_num(v['rightValue'])}) = {_num(v['value'])}"
        )

    lo, hi = row["minimum"], row["maximum"]
    evidence = term(lo) if row["prototypePairs"] == 1 else f"最小 {term(lo)}，最大 {term(hi)}"
    status = "符合" if row["ok"] else "超界"
    return (
        f"{formula}。{evidence}。{status}，下/上裕量 "
        f"{row['lowerMargin']:.6g} / {row['upperMargin']:.6g}"
    )


def _prompt(rows: list[Record], invalid: dict[str, str]) -> str:
    # 保留全部条目。长身份或多比例时按原清单序号紧凑汇总，禁止截断半条等式。
    guide = _GUIDE
    if invalid:
        guide += " 有映射未核实，不得以缺失读数作为通过。"
    else:
        guide += " 比较容差 1e-8。"
    text = guide + "\n" + "\n".join(_line(row) for row in rows)
    if len(text.encode()) <= 4096:
        return text
    compact = [guide + " 以下编号从1开始，列出 left.dim ÷ right.ref 的极值，容差 1e-8。"]
    for i, row in enumerate(rows, 1):
        result = "待核对映射"
        if row["ok"] is not None:
            result = f"{_num(row['minimum']['value'])}~{_num(row['maximum']['value'])} " + (
                "符合" if row["ok"] else "超界"
            )
        compact.append(f"#{i} {result}")
    return "\n".join(compact)


def dimension_evidence(
    plan: Record, targets: Structure, needs: Expectations, bindings: Mapping[str, list[str]]
) -> Record:
    """返回各条约束的有向数值、最坏配对、原始裕量和模型短文。缺映射只出公式。

    complete 仅表示映射齐备，ok 仅判定对应的比例。绑定冲突与无效输入不可解释成通过。
    复验者仍须自行辨认角色，整体验收仍由原来的结构与实拍检查决定。
    """
    try:
        if (
            not isinstance(targets, Structure)
            or not isinstance(needs, Expectations)
            or not isinstance(bindings, Mapping)
        ):
            raise ValueError("需要完整结构和绑定表")
        checked = validated_plan(plan)
        shape = Structure.model_validate(targets.model_dump())
        shape.bind(checked)
        evidence = Expectations.model_validate(needs.model_dump())
        forms = {f.id: f for f in shape.forms}
        lengths = role_lengths(checked, shape, evidence, bindings)
        invalid = _invalid(checked, forms, evidence, bindings, lengths)
        rows = [_measure(rule, forms, bindings, invalid, lengths) for rule in evidence.ratios]
        return {
            "rows": rows,
            "invalidRoles": invalid,
            "complete": not invalid,
            "prompt": _prompt(rows, invalid),
        }
    except (ValueError, TypeError, IndexError, KeyError, OverflowError):
        return {
            "rows": [],
            "invalidRoles": {},
            "complete": False,
            "prompt": "结构或映射无效，未取得数值证据。请先独立核对角色、件数与尺寸。",
        }
