"""程序作品的不可变分段源稿。用户代码只作为数据保存，绝不在宿主解释器运行。"""

import re
from typing import Any, Never, cast

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.program_guide import PROGRAM_GUIDE
from toolkits.studio_chat.workspace import Workspace, encode

_ACTION_FIELDS = {
    "write": {"name", "code"},
    "read": {"name", "offset"},
    "patch": {"changes"},
    "test": {"steps"},
}


def reject(reason: str) -> Never:
    """参数错误只反馈定位所需的信息，不回显用户源码或内部异常。"""
    raise DomainError(422, reason, "studio_tool_arguments_invalid")


def _name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,25}", value):
        reject("模块名必须为字母开头的英文短名，不含路径。")
    return value


def _patch(parts: dict[str, str], changes: object) -> None:
    if not isinstance(changes, list) or not 1 <= len(changes) <= 16:
        reject("patch 需 1 至 16 项 changes，逐项指定 name、old、new。")
    # 所有位置相对同一份父稿计算。拒绝匹配新写入的文字，避免顺序改变导致误改。
    edits: dict[str, list[tuple[int, int, str]]] = {}
    for index, change in enumerate(changes, 1):
        if not isinstance(change, dict) or set(change) != {"name", "old", "new"}:
            reject(f"修改 {index} 只接受 name、old、new。")
        key = _name(change["name"])
        old, new = change["old"], change["new"]
        if (
            not isinstance(old, str)
            or not 1 <= len(old) <= 12000
            or not isinstance(new, str)
            or len(new) > 24000
        ):
            reject(f"修改 {index} 的 old 必须为 1 至 12000 字符，new 最多 24000 字符。")
        if key not in parts:
            reject(f"修改 {index} 找不到模块 {key}，请用 read 不传 name 列出模块。")
        text = parts[key]
        start = text.find(old)
        if start < 0:
            reject(
                f"修改 {index} 在 {key} 中无匹配，未保存任何改动。请 read 核对原文、空格和换行。"
            )
        # count() 不会发现相互重叠的两个命中，如在 aaa 中查找 aa。
        second = text.find(old, start + 1)
        if second != -1:
            reject(
                f"修改 {index} 在 {key} 的字符偏移 {start}、{second} 等处重复匹配。"
                f"未保存任何改动。请 read 读取前后文，扩展 old 使其唯一。"
            )
        end = start + len(old)
        spans = edits.setdefault(key, [])
        if any(start < b and end > a for a, b, _ in spans):
            reject(f"修改 {index} 与同批修改重叠。请将这些改动合成一项，未保存任何改动。")
        spans.append((start, end, new))
    before = parts.copy()
    for key, spans in edits.items():
        for a, b, new in sorted(spans, reverse=True):
            parts[key] = parts[key][:a] + new + parts[key][b:]
    if parts == before:
        reject("修改前后源码相同，未生成重复版本。")


def _read(parts: dict[str, str], args: dict[str, Any]) -> dict[str, Any]:
    modules = {k: len(v) for k, v in parts.items()}
    if "name" not in args:
        if "offset" in args:
            reject("指定 offset 时也要指定 name。")
        return {"modules": modules, "programGuide": PROGRAM_GUIDE}
    key = _name(args["name"])
    start = args.get("offset", 0)
    if type(start) is not int or not 0 <= start <= 32000:
        reject("offset 必须是模块范围内的非负整数。")
    if key not in parts:
        return {"modules": modules, "missing": key}
    if start > len(parts[key]):
        reject("offset 必须是模块范围内的非负整数。")
    chunk = parts[key][start : start + 4800]
    end = start + len(chunk)
    return {
        "name": key,
        "offset": start,
        "length": len(parts[key]),
        "code": chunk,
        "nextOffset": end if end < len(parts[key]) else None,
    }


def program(space: Workspace, args: dict[str, Any]) -> dict[str, Any]:
    """按不可变引用追加或定向返修。通过试玩的候选也可作为续写起点。"""
    action = args.get("action")
    if not isinstance(action, str) or action not in _ACTION_FIELDS:
        reject("请选择 write、read、patch 或 test。")
    extra = args.keys() - _ACTION_FIELDS[action] - {"action", "draftRef", "projectRef"}
    if extra:
        # 仅回显契约内的字段名。用户自造的键和值不能进入拒绝回执。
        known = {key for fields in _ACTION_FIELDS.values() for key in fields if key in extra}
        unwanted = "、".join(sorted(known)) or "未声明字段"
        allowed = "、".join(sorted(_ACTION_FIELDS[action]))
        reject(f"{action} 不接受 {unwanted}。除动作和工程引用外只允许 {allowed}。")
    ref = args.get("projectRef")
    draft = args.get("draftRef")
    baseline: dict[str, Any] = {}
    if "projectRef" in args:
        if not isinstance(ref, str) or not re.fullmatch(
            r"(?:program|interaction)_[a-f0-9]{64}", ref
        ):
            reject("projectRef 只接受本会话返回的完整工程或已试玩的程序候选引用。")
        if ref.startswith("interaction_"):
            from toolkits.studio_chat.program_candidate import checkpoint

            ref = checkpoint(space, ref)
        record = space.get(ref, "program")
        draft = record["draftRef"]
        if args.get("draftRef", draft) != draft:
            reject("不能把工程写入其他工作稿。")
        parts = dict(cast(list[list[str]], record["parts"]))
        if "baselineRef" in record:
            baseline = {
                "baselineRef": record["baselineRef"],
                "requiredSteps": record["requiredSteps"],
            }
    elif action == "write":
        parts = {}
    else:
        reject("首段 write 必须传 draftRef，随后每次使用最近返回的 projectRef。")
    if not isinstance(draft, str) or not re.fullmatch(r"draft_[a-f0-9]{64}", draft):
        reject("draftRef 只接受本会话返回的完整工作稿引用。")
    space.get(draft, "draft")
    if action == "test":
        from toolkits.studio_chat.program_candidate import playtest

        return playtest(space, cast(str, ref), args.get("steps", []))
    if action == "read":
        return {"projectRef": ref, **baseline, **_read(parts, args)}
    if action == "patch":
        _patch(parts, args.get("changes"))
    else:
        key = _name(args.get("name"))
        code = args.get("code")
        if not isinstance(code, str) or not code.strip() or key in parts:
            reject("write 必须追加新模块。已有模块请用 patch 局部更新。")
        parts[key] = code
    try:
        if (
            len(parts) > 28
            or any(len(code) > 32000 for code in parts.values())
            or len(encode(list(parts.items()))) > 320000
        ):
            reject("最多28段，每段32000字符，总工程320000字节。")
    except UnicodeEncodeError:
        reject("源码包含无效字符，未保存任何改动。")
    result = space.put(
        "program", {"draftRef": draft, "parts": list(parts.items()), "parent": ref, **baseline}
    )
    return {
        "projectRef": result,
        "modules": {k: len(v) for k, v in parts.items()},
        "candidate": False,
        **({"programGuide": PROGRAM_GUIDE} if ref is None else {}),
        **baseline,
        "next": "新模块用 write，已有模块用 patch，完成后 test。保留 requiredSteps，仅在步数与时长有余量时追加。",
    }
