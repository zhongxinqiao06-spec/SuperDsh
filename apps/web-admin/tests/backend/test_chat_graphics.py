"""独立对话绘图的真实像素、可编辑来源、选区及资源边界。"""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image

from toolkits.studio_chat import graphics
from toolkits.studio_chat.graphics import graphic_draw, proof_sheet, raster_edit
from toolkits.studio_chat.media_decode import decode_image


def _solid(color: str, w: int = 48, h: int = 32) -> dict[str, object]:
    return {
        "width": w,
        "height": h,
        "layers": [{"id": "rect1", "type": "rect", "box": [0, 0, w, h], "fill": color}],
    }


def test_order_alpha_and_replay() -> None:
    layers: list[dict[str, object]] = [
        {"id": "base", "type": "rect", "box": [0, 0, 20, 12], "fill": "#0000ff"},
        {"id": "veil", "type": "rect", "box": [5, 3, 7, 4], "fill": "#ff000080"},
        {"id": "round", "type": "rect", "box": [24, 0, 16, 16], "radius": 6, "fill": "#ffffff"},
        {"id": "dot", "type": "ellipse", "box": [0, 16, 14, 14], "fill": "#ff0000"},
        {
            "id": "tri",
            "type": "polygon",
            "points": [[15, 30], [23, 16], [31, 30]],
            "fill": "#00ff00",
        },
        {
            "id": "rule",
            "type": "line",
            "points": [[36, 17], [36, 31]],
            "width": 3,
            "fill": "#0000ff",
        },
    ]
    spec: dict[str, object] = {"width": 48, "height": 32, "layers": layers}
    before = deepcopy(spec)
    result = graphic_draw(spec)
    assert spec == before
    layers[0]["fill"] = "#000000"
    assert graphic_draw(result.source).png == result.png
    assert graphic_draw(spec).png != result.png
    with decode_image(result.png) as image:
        assert image.size == (result.width, result.height) == (48, 32)
        assert image.getpixel((8, 4)) == (128, 0, 127, 255)
        assert image.getpixel((12, 4)) == (0, 0, 255, 255)
        assert image.getpixel((47, 31)) == (0, 0, 0, 0)
        assert image.getpixel((32, 8)) == (255, 255, 255, 255)
        assert image.getpixel((6, 22)) == (255, 0, 0, 255)
        assert image.getpixel((23, 25)) == (0, 255, 0, 255)
        assert image.getpixel((36, 22)) == (0, 0, 255, 255)


def _gradient(**changes: object) -> dict[str, object]:
    layer = {
        "id": "sky",
        "type": "gradient",
        "box": [1, 2, 5, 3],
        "axis": "x",
        "fill": "#ff000040",
        "endFill": "#0000ff",
        **changes,
    }
    return {"width": 7, "height": 6, "layers": [layer]}


@pytest.mark.parametrize("axis", ["x", "y"])
def test_gradient_rgba_endpoints_and_editable_source(axis: str) -> None:
    result = graphic_draw(_gradient(axis=axis))
    assert graphic_draw(result.source).png == result.png
    with decode_image(result.png) as image:
        assert image.getpixel((1, 2)) == (255, 0, 0, 64)
        assert image.getpixel((5, 4)) == (0, 0, 255, 255)
        assert image.getpixel((3, 3)) == (128, 0, 128, 160)
        assert image.getpixel((0, 2)) == (0, 0, 0, 0)
        assert image.getpixel((1, 4)) == image.getpixel((1, 2) if axis == "x" else (5, 4))


def test_gradient_transparent_overlay_retains_background() -> None:
    patch = _gradient(fill="#ffffff00", endFill="#ff0000")
    base = graphic_draw(_solid("#0000ff", 7, 6)).png
    result = raster_edit(base, [0, 0, 7, 6], patch)
    with decode_image(result.png) as image:
        assert image.getpixel((1, 2)) == (0, 0, 255, 255)
        assert image.getpixel((5, 2)) == (255, 0, 0, 255)
        assert image.getpixel((6, 2)) == (0, 0, 255, 255)
    source = result.source["spec"]
    assert isinstance(source, dict)
    assert raster_edit(base, [0, 0, 7, 6], source).png == result.png


@pytest.mark.parametrize(
    "bad",
    [
        _gradient(axis="z"),
        _gradient(endFill="red"),
        _gradient(box=[1, 1, 1, 4]),
        _gradient(axis="y", box=[1, 1, 4, 1]),
        _gradient(box=[2, 3, 5, 4]),
    ],
)
def test_gradient_rejects_invalid_geometry_and_colors(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        graphic_draw(bad)


def _text(value: str, x: int = 4) -> dict[str, object]:
    layer = {
        "id": "title",
        "type": "text",
        "x": x,
        "y": 2,
        "size": 24,
        "text": value,
        "fill": "#224466",
    }
    return {"width": 200, "height": 80, "layers": [layer]}


def test_text_uses_installed_font_or_rejects_missing_glyphs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with decode_image(graphic_draw(_text("Chat")).png) as image:
        assert image.getbbox() is not None
    # Linux 的最小 CI 镜像可能没有中文字库。此时须失败，不能交付方框字。
    if graphics._font().getname()[0] in {"Noto Sans CJK SC", "Microsoft YaHei"}:
        with decode_image(graphic_draw(_text("星桥")).png) as image:
            assert image.getbbox() is not None
    monkeypatch.setattr(graphics, "_FONTS", ())
    with pytest.raises(ValueError, match="缺少字形"):
        graphic_draw(_text("星桥"))
    with pytest.raises(ValueError, match="超出画布"):
        graphic_draw(_text("Caption", 195))
    with pytest.raises(ValueError, match="单行"):
        graphic_draw(_text("a\nb"))


def test_local_overlay_preserves_every_unselected_pixel() -> None:
    original = graphic_draw(_solid("#abcdeff0")).png
    selection = [4, 9, 8, 6]
    result = raster_edit(original, selection, _solid("#ff0000", 8, 6))
    assert result.source["sourceSha256"] == sha256(original).hexdigest()
    assert result.source["region"] == selection
    with decode_image(original) as expected, decode_image(result.png) as actual:
        expected.paste((255, 0, 0, 255), (4, 9, 12, 15))
        assert actual.tobytes() == expected.tobytes()


def test_edit_uses_exif_corrected_coordinate_space() -> None:
    with Image.new("RGB", (12, 8), "white") as image, BytesIO() as buffer:
        exif = Image.Exif()
        exif[274] = 6
        image.save(buffer, format="JPEG", exif=exif)
        source = buffer.getvalue()
    changed = raster_edit(source, [6, 10, 2, 2], _solid("#000000", 2, 2))
    with decode_image(changed.png) as image:
        assert image.size == (8, 12)
        assert image.getpixel((7, 11)) == (0, 0, 0, 255)
        assert image.getpixel((5, 10)) == (255, 255, 255, 255)


@pytest.mark.parametrize(
    "area", [[-1, 1, 2, 2], [47, 4, 2, 2], [0, 0, 1, 1], [0, 1, 2], [True, 1, 2, 2]]
)
def test_rejects_invalid_or_mismatched_region(area: list[int]) -> None:
    source = graphic_draw(_solid("#abcdef")).png
    with pytest.raises(ValueError, match="选区"):
        raster_edit(source, area, _solid("#000000", 2, 2))


def test_proof_sheet_order_and_input_integrity() -> None:
    red = graphic_draw(_solid("#ff0000", 384, 96)).png
    blue = graphic_draw(_solid("#0000ff", 96, 256)).png
    proof = proof_sheet([red, blue])
    assert proof.source == {"sourceSha256": [sha256(data).hexdigest() for data in (red, blue)]}
    with decode_image(proof.png) as image:
        assert image.getpixel((204, 140)) == (255, 0, 0, 255)
        assert image.getpixel((600, 140)) == (0, 0, 255, 255)
        assert image.getpixel((204, 30)) == image.getpixel((480, 140)) == image.getpixel((0, 0))
    for sources in ([red], [red] * 7, [red, b"unsupported"]):
        with pytest.raises(ValueError):
            proof_sheet(sources)


@pytest.mark.parametrize(
    "invalid",
    [
        {"background": "url(https://example.invalid/picture)"},
        {"background": "#ffff"},
        {"src": "file:///private"},
        {"width": True},
        {"width": 4097},
        {"width": 4096, "height": 1025},
        {"layers": []},
        {"layers": [{"id": "a", "type": "script", "fill": "#000000"}]},
        {
            "layers": [
                {"id": "a", "type": "rect", "box": [0, 0, 5, 2], "fill": "#ffffff", "radius": 4}
            ]
        },
        {"layers": [{"id": "a", "type": "ellipse", "box": [1, 1, 48, 32], "fill": "#ffffff"}]},
        {"layers": [{"id": "a", "type": "polygon", "points": [[0, 1]] * 129, "fill": "#ffffff"}]},
        {"layers": [{"id": "a", "type": "ellipse", "box": [1, 1, 5, 5], "fill": "#ffffff"}] * 2},
    ],
)
def test_rejects_non_declarative_or_invalid_spec(invalid: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        graphic_draw({**_solid("#cccccc"), **invalid})


def test_rejects_cumulative_overdraw_and_oversize_inputs_before_allocating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = {"type": "rect", "box": [0, 0, 2048, 2048], "fill": "#eeeeee"}
    layers = [{**layer, "id": f"a{i}"} for i in range(9)]
    with Image.new("RGB", (4097, 2)) as image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        source = buffer.getvalue()

    def reject_allocation(*args: object, **kwargs: object) -> None:
        pytest.fail("尺寸或累计成本超额应在分配画布或解码前被拒绝")

    monkeypatch.setattr(Image, "new", reject_allocation)
    monkeypatch.setattr(Image, "open", reject_allocation)
    with pytest.raises(ValueError, match="累计"):
        graphic_draw({"width": 2048, "height": 2048, "layers": layers})
    with pytest.raises(ValueError, match="尺寸"):
        raster_edit(source, [0, 0, 2, 2], _solid("#ffffff", 2, 2))
