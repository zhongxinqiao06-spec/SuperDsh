"""精确返修与工作稿复用。对比原图后返回新候选，不覆盖既有版本。"""

from copy import deepcopy
from typing import cast

from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.media import image_diff
from toolkits.studio_chat.workspace import Workspace, sha


def revise(
    document: dict[str, object],
    changes: list[dict[str, object]],
    policy: dict[str, object] | None = None,
) -> dict[str, object]:
    """一次原子应用属性修正和一对多替换，所有目标均相对于原版，禁止借新图层覆盖别的身份。"""
    from toolkits.studio_chat.graphic_layers import parse_spec
    from toolkits.studio_chat.quality import checked_policy
    from toolkits.studio_chat.repair import repair_document

    if (
        not isinstance(changes, list)
        or not 1 <= len(changes) <= 16
        or not all(isinstance(item, dict) for item in changes)
    ):
        raise ValueError("每轮请指定一至十六处修改")
    if not isinstance(document, dict) or document.get("action") not in ("draw", "edit"):
        raise ValueError("需要平面图层原稿")
    reopen_document(document)
    spec = document.get("spec")
    if not isinstance(spec, dict) or not isinstance(spec.get("layers"), list):
        raise ValueError("该工程没有可修订图层")
    original = {layer["id"] for layer in spec["layers"]}
    locked = set(checked_policy(policy).lockedIds)
    if locked - original:
        raise ValueError("保护图层不存在")
    keys: set[str] = set()
    patches = []
    replacements: dict[str, list[dict[str, object]]] = {}
    for change in changes:
        key = change.get("id")
        if not isinstance(key, str) or key not in original or key in locked or key in keys:
            raise ValueError("修改目标不存在、重复或被锁定")
        keys.add(key)
        if "replaceBy" not in change:
            patches.append(change)
            continue
        layers = change["replaceBy"]
        if (
            set(change) != {"id", "replaceBy"}
            or not isinstance(layers, list)
            or not 1 <= len(layers) <= 32
        ):
            raise ValueError("请提供一至三十二个完整替换图层")
        for layer in layers:
            if not isinstance(layer, dict) or not isinstance(layer.get("id"), str):
                raise ValueError("图层须提供稳定标识")
            if layer["id"] in original and layer["id"] != key:
                raise ValueError("不能重用其他图层标识")
        replacements[key] = layers
    if len(original) - len(replacements) + sum(map(len, replacements.values())) > 128:
        raise ValueError("修改后图层数量超限")
    updated = deepcopy(document)
    if replacements:
        new_spec = cast(dict[str, object], updated["spec"])
        current = cast(list[dict[str, object]], new_spec["layers"])
        new_spec["layers"] = [
            part for layer in current for part in replacements.get(str(layer["id"]), [layer])
        ]
        parse_spec(new_spec)
        new_spec["layers"] = deepcopy(new_spec["layers"])
        reopen_document(updated)
    return repair_document(updated, patches, policy) if patches else updated


def _defects(report: dict[str, object]) -> set[tuple[object, object]]:
    return {(r["code"], r.get("id")) for r in cast(list[dict[str, object]], report["findings"])}


def _automatic(
    original: bytes, document: dict[str, object], policy: dict[str, object]
) -> tuple[dict[str, object], list[object]]:
    """最多两轮，只接受既有问题严格减少的版本，不能用模型意见或放宽阈值冒充改善。"""
    from toolkits.studio_chat.quality import quality_review

    current = quality_review(original, document, policy)
    history: list[object] = []
    for _ in range(2):
        suggestions = cast(list[dict[str, object]], current["suggestions"])
        if (
            current["passed"]
            or not suggestions
            or current["findingCount"] != len(_defects(current))
        ):
            break
        candidate = revise(document, suggestions, policy)
        result = reopen_document(candidate)
        checked = quality_review(result.png, candidate, policy)
        after = _defects(checked)
        if checked["findingCount"] != len(after) or not after < _defects(current):
            break
        history.append(
            {"changes": suggestions, "before": current["issues"], "after": checked["issues"]}
        )
        current, document = checked, candidate
    return document, history


def repaired_candidate(
    workspace: Workspace,
    ref: str,
    record: dict[str, object],
    document: dict[str, object],
    original: bytes,
    policy: dict[str, object],
    changes: list[dict[str, object]] | None,
) -> dict[str, object]:
    """仅保存确有像素变化的下一版，并对新图复检，避免把执行成功误当成质量合格。"""
    from toolkits.studio_chat.quality import quality_review

    history: list[object] = []
    if changes is None:
        updated, history = _automatic(original, document, policy)
        if not history:
            return {
                "ref": ref,
                "sha256": sha(original),
                "candidate": True,
                "modified": False,
                "rounds": [],
                "quality": quality_review(original, document, policy),
            }
    else:
        updated = revise(document, changes, policy)
    result = reopen_document(updated)
    diff = image_diff(original, result.png, updated.get("region"))
    if not diff["changedPixels"] or diff["outsideChangedPixels"]:
        raise ValueError("返修没有产生有效变化或改到了保护区")
    report = quality_review(result.png, updated, policy)
    next_record = {
        **record,
        "parentRef": ref,
        "source": result.source,
        "png": workspace.store(result.png, "png"),
    }
    return {
        "ref": workspace.put("image", next_record),
        "sha256": sha(result.png),
        "candidate": True,
        "modified": True,
        "rounds": history,
        "parentRef": ref,
        "width": result.width,
        "height": result.height,
        "diff": diff,
        "quality": report,
    }
