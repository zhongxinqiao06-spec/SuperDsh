"""图层稿的可重复审图。只报告可观测的像素和规格问题，不推断审美或语义。"""

from hashlib import sha256
from typing import Annotated

from PIL import ImageChops
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.graphic_layers import MAX_PIXELS, MAX_SIDE, TextLayer, parse_spec
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.review_samples import measure_layers

_Id = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]


class ReviewPolicy(BaseModel):
    """尺寸和安全边距均按整图计算。保护 ID 由调用方传入，修改时再次强制核对。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    width: int | None = Field(default=None, ge=1, le=MAX_SIDE)
    height: int | None = Field(default=None, ge=1, le=MAX_SIDE)
    minContrast: float = Field(default=4.5, ge=1, le=21)
    safeMargin: int = Field(default=0, ge=0, le=1024)
    titleId: _Id | None = None
    expectedTitle: str | None = Field(default=None, min_length=1, max_length=256)
    lockedIds: list[_Id] = Field(default_factory=list, max_length=16, fail_fast=True)
    visibleIds: list[_Id] = Field(default_factory=list, max_length=16, fail_fast=True)


def checked_policy(policy: dict[str, object] | None) -> ReviewPolicy:
    """拒绝拼错的字段和矛盾的校验条件，避免意外跳过保护。"""
    if policy is not None and (
        not isinstance(policy, dict) or len(policy) > len(ReviewPolicy.model_fields)
    ):
        raise ValueError("审图规格或保护条件无效")
    try:
        rules = ReviewPolicy.model_validate({} if policy is None else policy)
    except ValidationError:
        raise ValueError("审图规格或保护条件无效") from None
    if rules.expectedTitle is not None and rules.titleId is None:
        raise ValueError("校验标题文字需要指定 titleId")
    if any(len(ids) != len(set(ids)) for ids in (rules.lockedIds, rules.visibleIds)):
        raise ValueError("图层 ID 列表不能重复")
    return rules


def _safe_position(
    item: TextLayer,
    box: list[int],
    image_size: tuple[int, int],
    patch_size: tuple[int, int],
    margin: int,
) -> dict[str, int]:
    # 把整图的安全区映射到局部图层坐标。若局部稿本身太小，拒绝输出越界的伪修复。
    adjusted: dict[str, int] = {}
    for axis, (field, position) in enumerate((("x", item.x), ("y", item.y))):
        offset = box[axis] - position
        length = box[axis + 2]
        lower = max(0, margin - offset)
        upper = min(patch_size[axis], image_size[axis] - margin - offset) - length
        if upper < lower:
            return {}
        if position < lower or position > upper:
            adjusted[field] = max(lower, min(upper, position))
    return adjusted


def quality_review(
    data: bytes, document: dict[str, object], policy: dict[str, object] | None = None
) -> dict[str, object]:
    """比对真实像素及源稿，检查全部文字和显式指定图层，给出可复核的修订建议。"""
    rules = checked_policy(policy)
    if not isinstance(document, dict) or not isinstance(raw := document.get("spec"), dict):
        raise ValueError("需要可编辑的图层工程")
    spec = parse_spec(raw)
    canonical = reopen_document(document)
    issues: list[str] = []
    findings: list[dict[str, object]] = []
    suggestions: list[dict[str, object]] = []

    def flag(code: str, prop: str, **details: object) -> None:
        if code not in issues:
            issues.append(code)
        findings.append({"code": code, "property": prop, **details})

    layers = {item.id: item for item in spec.layers}
    targets = set(rules.visibleIds) | {it.id for it in spec.layers if isinstance(it, TextLayer)}
    required = targets | set(rules.lockedIds)
    if rules.titleId:
        required.add(rules.titleId)
        title = layers.get(rules.titleId)
        if title is not None and not isinstance(title, TextLayer):
            flag("title_not_text", "type", id=rules.titleId)
        elif (
            isinstance(title, TextLayer)
            and rules.expectedTitle is not None
            and title.text != rules.expectedTitle
        ):
            flag("title_mismatch", "text", id=rules.titleId)
    for missing in sorted(required - layers.keys()):
        flag("missing_layer", "id", id=missing)

    with decode_image(data, max_pixels=MAX_PIXELS, max_side=MAX_SIDE) as image:
        if rules.width is not None and rules.width != image.width:
            flag("width_mismatch", "width", expected=rules.width)
        if rules.height is not None and rules.height != image.height:
            flag("height_mismatch", "height", expected=rules.height)
        if image.getbbox() is None:
            flag("transparent_canvas", "background")
        # PNG 的编码或元数据不同不算改稿，逐通道核对包括选区外的整图。
        matches = image.size == (canonical.width, canonical.height)
        if matches and data != canonical.png:
            with (
                decode_image(canonical.png) as expected,
                ImageChops.difference(image, expected) as diff,
            ):
                matches = diff.getbbox(alpha_only=False) is None
        if not matches:
            flag("source_pixels_mismatch", "spec")
        else:
            for sample in measure_layers(image, document, spec, targets):
                item, box = sample.layer, sample.box
                x, y, w, h = box
                margin = min(x, y, image.width - x - w, image.height - y - h)
                patch: dict[str, object] = {}
                if margin < rules.safeMargin:
                    flag(
                        "unsafe_margin",
                        "position",
                        id=item.id,
                        box=box,
                        actual=margin,
                        minimum=rules.safeMargin,
                    )
                    if isinstance(item, TextLayer):
                        patch.update(
                            _safe_position(
                                item, box, image.size, (spec.width, spec.height), rules.safeMargin
                            )
                        )
                if not sample.visible:
                    flag("layer_hidden", "visibility", id=item.id, box=box)
                if isinstance(item, TextLayer) and sample.contrast < rules.minContrast:
                    flag(
                        "low_contrast",
                        "fill",
                        id=item.id,
                        box=box,
                        ratio=round(sample.contrast, 3),
                        minimum=rules.minContrast,
                        visibleShare=round(sample.visible, 3),
                        **({"weakBox": sample.weak_box} if sample.weak_box else {}),
                    )
                    # 位置改变后底色可能不同，移动后应先复查，再决定是否需要换色。
                    if not patch and sample.best_ratio >= rules.minContrast:
                        patch["fill"] = sample.best_color
                if patch and item.id not in rules.lockedIds and len(suggestions) < 16:
                    suggestions.append({"id": item.id, "set": patch})
        return {
            "passed": not issues,
            "issues": issues,
            "findings": findings[:32],
            "findingCount": len(findings),
            "suggestions": suggestions,
            "sha256": sha256(data).hexdigest(),
            "width": image.width,
            "height": image.height,
            "visualReviewed": False,
            "limits": "每层至多采样 512 个高覆盖点，文字对比度取白底合成后整行及有效分段低十分位的最小值。仅检验像素和声明图层。",
        }
