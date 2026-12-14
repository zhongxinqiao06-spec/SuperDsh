"""真实 PNG 上的空间证据、可见性、对比度与可重开审计。"""

import json
from copy import deepcopy
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image

from toolkits.studio_chat.document import reopen_document, source_document
from toolkits.studio_chat.graphics import raster_edit
from toolkits.studio_chat.quality import quality_review
from toolkits.studio_chat.repair import repair_document
from toolkits.studio_chat.vision import image_evidence


def _png(image: Image.Image) -> bytes:
    with BytesIO() as output:
        image.save(output, "PNG", compress_level=1)
        return output.getvalue()


def _draw(*layers: dict[str, object], background: str = "#FFFFFF") -> dict[str, object]:
    return {
        "action": "draw",
        "spec": {"width": 200, "height": 80, "background": background, "layers": list(layers)},
    }


def _title(color: str = "#EEEEEE") -> dict[str, object]:
    return {
        "type": "text",
        "id": "title",
        "text": "TEST",
        "size": 30,
        "x": 10,
        "y": 8,
        "fill": color,
    }


def _panel(color: str = "#ffffff") -> dict[str, object]:
    return {"type": "rect", "id": "panel", "box": [0, 0, 200, 80], "fill": color}


def _audit(doc: dict[str, object], **policy: object) -> dict[str, object]:
    return quality_review(reopen_document(doc).png, doc, policy)


def test_spatial_evidence_reports_original_coordinates() -> None:
    with Image.new("RGBA", (720, 480), "#001122") as image:
        image.paste("#FF3300", (320, 140, 420, 220))
        data = _png(image)
    report = image_evidence(data, [200, 60, 360, 240])
    assert len(json.dumps(report, allow_nan=False)) < 1800
    assert report["sha256"] == sha256(data).hexdigest()
    assert report["sampleSize"] == [256, 171]
    grid = report["grid"]
    assert isinstance(grid, dict)
    assert grid["cells"][0][0] == "#001122"
    assert grid["cells"][4][0].startswith("#D")
    boxes = report["salientRegions"]
    assert isinstance(boxes, list)
    x, y, w, h = boxes[0]
    assert x <= 370 <= x + w and y <= 180 <= y + h
    assert report["region"] == [200, 60, 360, 240]
    with pytest.raises(ValueError):
        image_evidence(data, [0, 0, 721, 1])


def test_tiny_transparent_and_flat_evidence() -> None:
    with Image.new("RGBA", (1, 1), "#12345600") as image:
        report = image_evidence(_png(image))
    assert report["palette"] == [] and report["salientRegions"] == [] and report["edgeShare"] == 0
    grid = report["grid"]
    assert isinstance(grid, dict) and grid["cells"] == [[None, 0, 0]]
    with Image.new("RGBA", (40, 8), "#ffffff") as image:
        image.paste("#000000", (20, 0, 40, 8))
        result = image_evidence(_png(image))
    assert result["verticalEdgeShare"] == 0.025 and result["horizontalEdgeShare"] == 0


def test_monochrome_is_valid_but_hidden_required_layer_is_not() -> None:
    doc = _draw(_panel())
    assert _audit(doc)["passed"]
    assert _audit(doc, visibleIds=["panel"])["issues"] == ["layer_hidden"]
    assert _audit(_draw(_panel("#00000000"), background="#00000000"))["issues"] == [
        "transparent_canvas"
    ]
    report = _audit(doc, titleId="panel", width=201, height=82, lockedIds=["logo"])
    assert report["issues"] == [
        "title_not_text",
        "missing_layer",
        "width_mismatch",
        "height_mismatch",
    ]


def test_large_shape_visibility_and_budget_rejection() -> None:
    disc: dict[str, object] = {
        "type": "ellipse",
        "id": "dot",
        "box": [0, 0, 200, 80],
        "fill": "#333333",
    }
    assert _audit(_draw(disc), visibleIds=["dot"])["passed"]
    hidden = _audit(_draw(disc, _panel()), visibleIds=["dot"])
    assert hidden["issues"] == ["layer_hidden"]
    oversized = _draw(*[{**disc, "id": str(i)} for i in range(129)])
    with pytest.raises(ValueError):
        quality_review(b"", oversized)
    with pytest.raises(ValueError):
        repair_document(_draw(disc), [{"id": "dot", "set": {"box": [0] * 100_000}}])


def test_title_auto_fix_uses_measured_pixels_and_respects_locks() -> None:
    doc = _draw(_panel(), _title())
    original = deepcopy(doc)
    audit = _audit(doc, titleId="title", expectedTitle="TEST")
    assert audit["issues"] == ["low_contrast"] and audit["visualReviewed"] is False
    suggestions = audit["suggestions"]
    assert isinstance(suggestions, list) and suggestions == [
        {"id": "title", "set": {"fill": "#000000"}}
    ]
    revised = repair_document(doc, [{"id": "title", "autoContrast": True}])
    assert revised == repair_document(doc, suggestions)
    assert _audit(revised)["passed"]
    assert _audit(revised, titleId="title", expectedTitle="Title", safeMargin=9)["issues"] == [
        "title_mismatch",
        "unsafe_margin",
    ]
    assert _audit(doc, lockedIds=["title"])["suggestions"] == []
    with pytest.raises(ValueError):
        repair_document(doc, suggestions, {"lockedIds": ["title"]})
    assert doc == original


def test_edit_review_uses_underlying_image_and_global_positions() -> None:
    with Image.new("RGBA", (250, 130), "#000000") as image:
        data = _png(image)
    spec = {"width": 200, "height": 80, "layers": [_title("#121212")]}
    result = raster_edit(data, [30, 20, 200, 80], spec)
    doc = source_document({"action": "edit", "source": result.source}, data)
    report = quality_review(result.png, doc, {"safeMargin": 22})
    assert report["issues"] == ["low_contrast"]
    findings = report["findings"]
    assert isinstance(findings, list) and findings[0]["box"][:2] == [40, 28]
    assert report["suggestions"] == [{"id": "title", "set": {"fill": "#FFFFFF"}}]
    revised = repair_document(doc, [{"id": "title", "autoContrast": True}])
    assert revised["basePng"] == doc["basePng"] and revised["region"] == doc["region"]
    assert _audit(revised)["passed"]
    with Image.open(BytesIO(result.png)) as forged:
        assert quality_review(_png(forged), doc)["issues"] == ["low_contrast"]
        forged.putpixel((0, 0), (0, 0, 12, 255))
        assert quality_review(_png(forged), doc)["issues"] == ["source_pixels_mismatch"]


def test_safe_margin_suggestions_use_patch_coordinates_and_never_escape() -> None:
    with Image.new("RGBA", (400, 180), "#ffffff") as image:
        data = _png(image)
    result = raster_edit(
        data, [4, 5, 200, 80], {"width": 200, "height": 80, "layers": [_title("#000000")]}
    )
    doc = source_document({"action": "edit", "source": result.source}, data)
    suggestions = _audit(doc, safeMargin=20)["suggestions"]
    assert isinstance(suggestions, list) and suggestions == [
        {"id": "title", "set": {"x": 16, "y": 15}}
    ]
    assert _audit(repair_document(doc, suggestions), safeMargin=20)["passed"]
    assert _audit(doc, safeMargin=90)["suggestions"] == []
    assert _audit(doc, safeMargin=20, lockedIds=["title"])["suggestions"] == []


def test_occlusion_cannot_be_repaired_by_color_alone() -> None:
    doc = _draw(_title("#000000"), _panel())
    report = _audit(doc)
    assert report["issues"] == ["layer_hidden", "low_contrast"]
    assert not report["suggestions"]
    with pytest.raises(ValueError):
        repair_document(doc, [{"id": "title", "autoContrast": True}])


def test_translucent_overlays_and_changed_gradient_affect_auto_contrast() -> None:
    sky: dict[str, object] = {
        "type": "gradient",
        "fill": "#010101",
        "endFill": "#222222",
        "box": [0, 0, 200, 80],
        "id": "sky",
        "axis": "x",
    }
    doc = _draw(sky, _title(), _panel("#ffffff10"))
    assert _audit(doc)["passed"]
    updated = repair_document(
        doc,
        [
            {"id": "title", "autoContrast": True},
            {"id": "sky", "set": {"fill": "#FFFFFF", "endFill": "#EEEEEE"}},
        ],
    )
    assert _audit(updated)["passed"]
    assert _audit(_draw(sky, _title(), _panel("#ffffffEE")))["issues"] == ["low_contrast"]


@pytest.mark.parametrize(
    "policy",
    [
        {"minContrast": float("nan")},
        {"visibleIds": ["a", "a"]},
        {"lockedIds": ["a"] * 17},
        {"expectedTitle": "Title"},
        {"safeMargin": True},
        {"lockIds": ["title"]},
    ],
)
def test_reject_invalid_policy(policy: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _audit(_draw(_title()), **policy)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "missing", "set": {"fill": "#000000"}},
        {"id": "title", "set": {"type": "rect"}},
        {"id": "title", "set": {"id": "next"}},
        {"id": "title", "set": {"x": 199}},
        {"id": "title", "set": {"text": "a\nb"}},
        {"id": "title", "set": {"path": "not-allowed"}},
        {"id": "title", "set": {"fill": "#ffffff"}, "autoContrast": True},
        {"id": "title", "autoContrast": 1},
        {"id": "panel", "set": {"box": [0, 0, 220, 80]}},
        {"id": "panel", "autoContrast": True},
    ],
)
def test_reject_invalid_patches_without_mutation(change: dict[str, object]) -> None:
    doc = _draw(_panel(), _title())
    original = deepcopy(doc)
    with pytest.raises(ValueError):
        repair_document(doc, [change])
    assert doc == original


def test_batch_is_atomic_and_detached_from_inputs() -> None:
    doc = _draw(_panel(), _title())
    box = [1, 1, 199, 79]
    patch: dict[str, object] = {"id": "panel", "set": {"box": box}}
    with pytest.raises(ValueError):
        repair_document(doc, [patch, patch])
    with pytest.raises(ValueError):
        repair_document(doc, [patch], {"lockedIds": ["deleted"]})
    assert doc == _draw(_panel(), _title())
    updated = repair_document(doc, [patch])
    original = deepcopy(updated)
    box[0] = 22
    assert updated == original
