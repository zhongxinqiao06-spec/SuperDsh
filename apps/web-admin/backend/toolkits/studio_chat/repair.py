"""按已有图层 ID 修订声明式源稿，不接受路径、图层插入、重排或脚本。"""

from copy import deepcopy

from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.graphic_layers import TextLayer, parse_spec
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.quality import checked_policy
from toolkits.studio_chat.review_samples import measure_layers


def repair_document(
    document: dict[str, object],
    changes: list[dict[str, object]],
    policy: dict[str, object] | None = None,
) -> dict[str, object]:
    """每层仅可 set 属性或请求 autoContrast。全部通过重绘验证后才返回独立副本。"""
    rules = checked_policy(policy)
    if not isinstance(document, dict) or not isinstance(raw := document.get("spec"), dict):
        raise ValueError("需要可编辑的图层工程")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 16:
        raise ValueError("一次需要指定 1 至 16 个图层")
    spec = parse_spec(raw)
    reopen_document(document)
    original = {item.id: item for item in spec.layers}
    if set(rules.lockedIds) - original.keys():
        raise ValueError("保护图层不存在")
    candidate = deepcopy(document)
    updated = candidate["spec"]
    assert isinstance(updated, dict)
    layers = {layer["id"]: layer for layer in updated["layers"]}
    seen: set[str] = set()
    automatic: set[str] = set()
    for change in changes:
        if (
            not isinstance(change, dict)
            or len(change) != 2
            or not isinstance(key := change.get("id"), str)
        ):
            raise ValueError("每项修订需要图层 ID")
        if key not in layers or key in seen or key in rules.lockedIds:
            raise ValueError("图层不存在、重复或已锁定")
        seen.add(key)
        if set(change) == {"id", "autoContrast"} and change["autoContrast"] is True:
            if not isinstance(original[key], TextLayer):
                raise ValueError("只有文字可以自动调整对比度")
            automatic.add(key)
            continue
        fields = change.get("set")
        if set(change) != {"id", "set"} or not isinstance(fields, dict) or not fields:
            raise ValueError("修订需要非空 set 或 autoContrast")
        allowed = original[key].model_dump(by_alias=True).keys() - {"id", "type"}
        if len(fields) > len(allowed) or fields.keys() - allowed:
            raise ValueError("不能改写图层 ID、类型或未声明的属性")
        layers[key].update(fields)
    # 先应用用户明确指定的修改，再对新的背景、位置和遮挡情况计算可用文字颜色。
    result = reopen_document(candidate)
    if automatic:
        with decode_image(result.png) as image:
            for sample in measure_layers(image, candidate, parse_spec(updated), automatic):
                if sample.contrast >= rules.minContrast and sample.visible:
                    continue
                if sample.best_ratio < rules.minContrast or sample.best_ratio <= sample.contrast:
                    raise ValueError("仅调整文字颜色无法满足对比度，请调整背景或遮挡")
                layers[sample.layer.id]["fill"] = sample.best_color
        # 多个自动修改可能彼此遮挡，因此用真实重绘像素重新检查一次。
        with decode_image(reopen_document(candidate).png) as image:
            for sample in measure_layers(image, candidate, parse_spec(updated), automatic):
                if sample.contrast < rules.minContrast or not sample.visible:
                    raise ValueError("修订后对比度仍不达标")
    return deepcopy(candidate)
