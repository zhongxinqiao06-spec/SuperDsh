"""程序试玩与版本保护。通过的程序冻结已执行步骤，按原输入复测，失败保留父稿。"""

import re
from typing import Any

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.program import reject
from toolkits.studio_chat.program_assets import inline_images
from toolkits.studio_chat.program_pack import freeze_program, pack, source_lines
from toolkits.studio_chat.program_probe import probe
from toolkits.studio_chat.workspace import Workspace, encode, sha

_KEY = re.compile(r"[a-zA-Z0-9]|Arrow(Up|Down|Left|Right)|Space|Shift|Enter|Escape|Tab")


def _keys(raw: object, index: int) -> str:
    if not isinstance(raw, str) or len(raw) > 24:
        reject(f"操作 {index} 的 key 需为按键名称。")
    keys = []
    for part in raw.split("+"):
        key = part.strip()
        if part == " " or key.casefold() in {"space", "spacebar"}:
            key = "Space"
        if not _KEY.fullmatch(key):
            reject(
                f"操作 {index} 的 key 请用字母、数字、方向键、Space、Shift、Enter、Escape 或 Tab。"
            )
        keys.append(key)
    if not 1 <= len(keys) <= 3 or len({k.casefold() for k in keys}) != len(keys):
        reject(f"操作 {index} 需 1 至 3 个不重复的按键，以 + 分隔。")
    return "+".join(keys)


def _steps(raw: object, width: int, height: int) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
        reject("test 需要 1 至 6 步实际操作。")
    result = []
    for i, value in enumerate(raw, 1):
        if not isinstance(value, dict):
            reject(f"操作 {i} 缺少按键或点击。")
        step = value.copy()
        duration, expect = step.get("ms"), step.get("expect")
        if type(duration) is not int or not 60 <= duration <= 3200:
            reject(f"操作 {i} 的 ms 需为 60 至 3200 之间的整数。")
        if not isinstance(expect, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,31}", expect):
            reject(f"操作 {i} 的 expect 需为真实状态字段名。")
        if set(step) == {"key", "ms", "expect"}:
            step["key"] = _keys(step["key"], i)
        elif set(step) == {"x", "y", "ms", "expect"}:
            if any(
                type(step[k]) is not int or not 0 <= step[k] < size
                for k, size in (("x", min(width, 1920)), ("y", min(height, 1080)))
            ):
                reject(f"操作 {i} 的点击位置必须是画面内的整数坐标。")
        else:
            reject(f"操作 {i} 请只传 key 或 x、y，附 ms、expect。")
        result.append(step)
    if sum(s["ms"] for s in result) > 9000:
        reject("test 操作总时长不能超过 9000ms。")
    return result


def _checked(item: dict[str, Any]) -> dict[str, Any]:
    report = item.get("report")
    if not isinstance(report, dict) or not (
        isinstance(item.get("program"), str)
        and report.get("projectRef") == item["program"]
        and report.get("passed") is True
        and report.get("browserTested") is True
        and report.get("issues") == []
        and isinstance(report.get("steps"), list)
        and 1 <= len(report["steps"]) <= 6
        and isinstance(report.get("screenshots"), list)
        and isinstance(report.get("samples"), list)
        and len(report["screenshots"]) == len(report["samples"]) == len(report["steps"]) + 1
        and report.get("parentRef") == report["screenshots"][0]
    ):
        raise DomainError(409, "请选择本会话通过试玩的程序候选。")
    return report


def _protected(item: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """由不可变回执派生唯一的续写点，预览时无需向工作区写入文件。"""
    return {
        "kind": "program",
        "draftRef": record["draftRef"],
        "parts": record["parts"],
        "parent": item["program"],
        "baselineRef": "interaction_" + sha(encode(item)),
        "requiredSteps": item["report"]["steps"],
    }


def checkpoint(space: Workspace, ref: str) -> str:
    """从已验证的候选恢复可返修快照。相同回执派生同一引用，无可变最新版本指针。"""
    item = space.get(ref, "interaction")
    _checked(item)
    record = space.get(str(item["program"]), "program")
    return space.put("program", _protected(item, record))


def _source(space: Workspace, ref: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    rec = space.get(ref, "program")
    draft = space.get(str(rec["draftRef"]), "draft")
    return draft, {"action": "program", "title": draft["title"], "parts": rec["parts"]}, rec


def _comparison(
    samples: list[dict[str, Any]], prior: dict[str, Any], passed: bool
) -> dict[str, Any]:
    """只报告同序样本的实测变化，不把差值或三角面数量当作美术提升。"""
    deltas = []
    for before, after in zip(prior["samples"], samples, strict=False):
        deltas.append(
            {
                k: round(after[k] - before[k], 2)
                for k in (
                    "luma",
                    "contrast",
                    "focusContrast",
                    "focusBlackPct",
                    "focusWhitePct",
                    "draws",
                    "triangles",
                )
                if isinstance(after.get(k), (float, int))
                and isinstance(before.get(k), (float, int))
            }
        )
    return {
        "baselineScreenshots": prior["screenshots"],
        "requiredSteps": prior["steps"],
        "retained": passed,
        "sampleDeltas": deltas,
    }


def _valid_evidence(evidence: dict[str, Any], shots: list[bytes]) -> bool:
    """探针读取的是程序能影响的数据。坏样本不能进入报告或让比较器中断。"""
    if not (
        isinstance(evidence, dict)
        and isinstance(shots, list)
        and isinstance(evidence.get("issues"), list)
        and all(isinstance(item, str) for item in evidence["issues"])
        and isinstance(evidence.get("samples"), list)
        and all(isinstance(item, dict) for item in evidence["samples"])
        and all(isinstance(shot, bytes) and shot.startswith(b"\x89PNG\r\n\x1a\n") for shot in shots)
    ):
        return False
    try:
        encode(evidence)
    except (TypeError, ValueError, RecursionError):
        return False
    return True


def _locate_errors(evidence: dict[str, Any], parts: list[list[str]]) -> None:
    """按浏览器实际收到的程序定位模块。第一行严格模式指令不属于任何用户模块。"""
    errors = list(evidence.get("errorsAt") or [])
    geometry = evidence.get("geometry", {})
    errors.extend(geometry.get("invalid", []))
    errors.extend(geometry.get("renderFailures", []))
    errors.extend(geometry.get("connections", {}).get("detached", []))
    errors.extend(geometry.get("connections", {}).get("surfaceHints", []))
    errors.extend(geometry.get("detail", []))
    errors.extend(geometry.get("sight", []))
    errors.extend(geometry.get("examples", []))
    if not errors:
        return
    script, offsets = source_lines(parts)
    lines = script.count("\n") + 1
    for error in errors:
        if not isinstance(error, dict):
            continue
        for field, key, local in (
            ("line", "module", "moduleLine"),
            ("callerLine", "callerModule", "callerModuleLine"),
        ):
            line = error.get(field)
            if type(line) is not int or not 2 <= line <= lines:
                continue
            for start, name in reversed(offsets):
                if line >= start:
                    error.update({key: name, local: line - start + 1})
                    break


def playtest(space: Workspace, ref: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """只封存实际通过的工程，保留每次失败的诊断截图与可重试引用。"""
    from toolkits.studio_chat.interaction_candidate import _zip

    draft, source, record = _source(space, ref)
    width, height = int(draft["width"]), int(draft["height"])
    steps = _steps(steps, width, height)
    prior = None
    if "baselineRef" in record:
        prior = _checked(space.get(record["baselineRef"], "interaction"))
        protected = prior["steps"]
        # 输入顺序、时长和断言目标都影响状态，不能删掉曾经可用的按键或改为更弱的观察项。
        if steps[: len(protected)] != protected:
            return {
                "projectRef": ref,
                "baselineRef": record["baselineRef"],
                "requiredSteps": protected,
                "candidate": False,
                "passed": False,
                "browserTested": False,
                "visualReviewed": False,
                "issues": ["baseline_steps_changed"],
                "next": "未运行。请按原顺序、时长与期望字段重放 requiredSteps，可在末尾追加操作。",
            }
    # 一次试玩、带封面封包和历史回读共用同一份运行库，防止期间升级改变成品。
    source, assets, details = inline_images(space, source)
    source = freeze_program(source)
    evidence, shots = probe(pack(source), steps, width, height)
    if not _valid_evidence(evidence, shots):
        evidence = {"browserTested": False, "samples": [], "issues": ["invalid_runtime_evidence"]}
        shots = []
    else:
        _locate_errors(evidence, source["parts"])
    refs = [
        space.put(
            "image", {"action": "capture", "png": space.store(shot, "png"), "projectRef": ref}
        )
        for shot in shots
    ]
    samples = evidence["samples"]
    issues = list(evidence["issues"])
    if not issues and (
        evidence.get("browserTested") is not True
        or len(samples) != len(shots)
        or len(shots) != len(steps) + 1
    ):
        issues.append("incomplete_playtest")
    passed = not issues
    report: dict[str, Any] = {
        **evidence,
        "issues": issues,
        "projectRef": ref,
        "width": width,
        "height": height,
        "steps": steps,
        "screenshots": refs,
        "passed": passed,
        "candidate": passed,
        "visualReviewed": False,
    }
    if details:
        report["inlineImages"] = details
    if prior:
        report.update(
            baselineRef=record["baselineRef"], comparison=_comparison(samples, prior, passed)
        )
    if not passed:
        # 软件渲染与截图的暂时性超时并不能证明网格过密。不要诱导无证据的降质返修。
        timeout_only = bool(issues) and all(
            issue.startswith("browser_timeout_or_unavailable:") for issue in issues
        )
        return {
            **report,
            "next": (
                "仅浏览器不可用或超时，无法凭此判断面数过高。保留源码和画质，使用相同 projectRef 和 "
                "steps 原样重试一次。若仍超时，报告未验证的机位和阶段，避免反复重试或盲目简化。"
                if timeout_only
                else "根据 issues 和 samples 定向 patch 错误模块，保留原工程，再用相同 steps 测试。"
            ),
        }
    page = pack(source, shots[0])
    report.update(
        parentRef=refs[0],
        hasVideo=False,
        hasRoam=True,
        views=1,
        htmlSha256=sha(page),
        sha256=sha(_zip(page)),
    )
    runtime = space.put("runtime", source["runtime"])
    item: dict[str, Any] = {"program": ref, "report": report, "runtimeRef": runtime}
    if assets:
        item["pngAssets"] = {key: space.store(data, "png") for key, data in assets.items()}
    candidate = space.put("interaction", item)
    return {
        **report,
        "ref": candidate,
        "testedProjectRef": ref,
        "projectRef": checkpoint(space, candidate),
        "next": (
            "已完成同操作复测。先核对差异和 observations，重复测量相同区域不增加信息。"
            "若未改善，不要反复微调参数，请保留更好版本。现在选最佳 ref 复核，说明实测边界。"
            if prior
            else "返修使用本次返回的 projectRef，复测保留原 steps。最终候选用 ref 复核。"
        ),
    }


def reopen(
    space: Workspace, item: dict[str, Any]
) -> tuple[dict[str, Any], bytes, dict[str, Any], dict[str, Any]]:
    """重建单文件并校验输入、截图和摘要。复用运行回执，静态重开不算再次试驾。"""
    from toolkits.studio_chat.interaction_candidate import _zip

    report = _checked(item)
    draft, source, record = _source(space, item["program"])
    if "pngAssets" in item:
        source, _, _ = inline_images(space, source, item["pngAssets"])
    if "runtimeRef" in item:
        runtime = space.get(item["runtimeRef"], "runtime")
        runtime.pop("kind")
        source["runtime"] = runtime
    if (
        "baselineRef" in record
        and report["steps"][: len(record["requiredSteps"])] != record["requiredSteps"]
    ):
        raise DomainError(409, "工作稿缺少原有交互步骤的复测证据。")
    for image in report["screenshots"]:
        shot = space.get(image, "image")
        if shot.get("projectRef") != item["program"] or shot.get("action") != "capture":
            raise DomainError(409, "截图与本轮程序版本不匹配。")
        space.read(str(shot["png"]))
    page = pack(source, space.preview(report["parentRef"]))
    archive = _zip(page)
    if sha(page) != report["htmlSha256"] or sha(archive) != report["sha256"]:
        raise DomainError(409, "交互作品运行库或证据已变化，需重新试运行")
    return (
        draft,
        archive,
        source,
        {
            **report,
            "testedProjectRef": item["program"],
            "projectRef": "program_" + sha(encode(_protected(item, record))),
            "sourceReopened": True,
            "mediaType": "application/zip",
        },
    )
