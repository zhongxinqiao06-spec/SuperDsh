"""对话创作图像工具的纯字节样本，不读取用户文件、网络或模型配置。"""

from hashlib import sha256
from io import BytesIO
from zlib import crc32

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from toolkits.studio_chat.media import (
    MediaError,
    decode_image,
    image_diff,
    image_locate,
    image_measure,
    image_view,
    media_ingest,
    review_media,
)
from toolkits.studio_chat.media_decode import MAX_BYTES


def _png(image: Image.Image) -> bytes:
    metadata = PngInfo()
    metadata.add_text("Comment", "private metadata")
    buffer = BytesIO()
    image.save(buffer, format="PNG", pnginfo=metadata)
    return buffer.getvalue()


def _sample() -> bytes:
    image = Image.new("RGBA", (4, 2), (255, 0, 0, 0))
    image.putpixel((1, 0), (255, 0, 0, 255))
    image.putpixel((2, 0), (0, 255, 0, 127))
    image.putpixel((3, 1), (252, 2, 0, 255))
    return _png(image)


@pytest.mark.parametrize("encoding", ["PNG", "JPEG", "WEBP"])
def test_decode_static_images_and_require_declared_type(encoding: str) -> None:
    buffer = BytesIO()
    Image.new("RGB", (7, 5), "orange").save(buffer, format=encoding)
    raw = buffer.getvalue()
    media_type = f"image/{encoding.lower()}"
    assert media_ingest(raw, media_type) == {
        "width": 7,
        "height": 5,
        "size": len(raw),
        "sha256": sha256(raw).hexdigest(),
        "mediaType": media_type,
    }
    with pytest.raises(MediaError, match="声明"):
        media_ingest(raw, "image/svg+xml")
    with pytest.raises(MediaError):
        media_ingest(raw[:-4])


def test_exif_orientation_applies_before_regions_and_metadata_is_stripped() -> None:
    image = Image.new("RGB", (40, 20), "black")
    image.paste("red", box=(0, 0, 20, 20))
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "private metadata"
    buffer = BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    raw = buffer.getvalue()
    assert media_ingest(raw)["width"] == 20
    cropped = image_view(raw, [0, 0, 20, 10], 8)
    with Image.open(BytesIO(cropped)) as output:
        assert output.size == (8, 4)
        assert min(output.getchannel("R").tobytes()) > 230
        assert not output.getexif()
    assert b"private metadata" not in cropped


def test_view_is_a_lossless_local_crop_never_upscaled() -> None:
    cropped = image_view(_sample(), [1, 0, 2, 1])
    assert b"private metadata" not in cropped
    with decode_image(cropped) as output:
        assert output.size == (2, 1)
        assert output.getpixel((0, 0)) == (255, 0, 0, 255)
        assert output.getpixel((1, 0)) == (0, 255, 0, 127)


def test_color_measurement_and_bounds_ignore_fully_transparent_pixels() -> None:
    raw = _sample()
    result = image_measure(raw, [0, 0, 3, 2])
    assert result["region"] == [0, 0, 3, 2]
    assert result["visiblePixels"] == 2
    assert result["opaquePixels"] == 1
    assert result["transparentPixels"] == 4
    assert result["meanRgb"] == [127.5, 127.5, 0.0]
    assert result["lumaRange"] == [76, 150]
    assert result["lumaHistogram"] == [int(i in (4, 9)) for i in range(16)]
    assert image_measure(raw)["sampledPalette"] == [
        {"color": "#FE0100", "share": 0.6667},
        {"color": "#00FF00", "share": 0.3333},
    ]
    assert image_measure(raw, [0, 0, 1, 2])["sampledPalette"] == []
    assert image_measure(raw, [0, 0, 1, 2])["meanRgb"] is None
    assert image_locate(raw, "#ff0000")["bounds"] == [1, 0, 1, 1]
    similar = image_locate(raw, "#FF0000", 3)
    assert similar["matchedPixels"] == 2
    assert similar["bounds"] == [1, 0, 3, 2]
    assert image_locate(raw, "#ffffff")["bounds"] is None


def test_diff_compares_all_four_channels_across_strip_boundaries() -> None:
    image = Image.new("RGBA", (7, 400), "white")
    image.putpixel((6, 399), (5, 6, 7, 0))
    before = _png(image)
    image.putpixel((3, 127), (254, 255, 255, 255))
    image.putpixel((4, 128), (255, 255, 255, 254))
    accepted = _png(image)
    box = [3, 127, 2, 2]
    diff = image_diff(before, accepted, box)
    assert diff["bounds"] == box
    assert diff["changedPixels"] == 2
    assert diff["outsideChangedPixels"] == 0
    assert image_diff(before, before)["bounds"] is None
    assert review_media(accepted, original=before, allowed_region=box)["passed"] is True
    image.putpixel((6, 399), (5, 6, 8, 0))
    after = _png(image)
    diff = image_diff(before, after, box)
    assert diff["changedPixels"] == 3
    assert diff["outsideChangedPixels"] == 1
    assert diff["bounds"] == [3, 127, 4, 273]
    result = review_media(after, original=before, allowed_region=box)
    assert result["passed"] is False
    assert result["issues"] == ["protected_pixels_changed"]


def test_review_reopens_and_distinguishes_pixel_evidence_from_visual_review() -> None:
    raw = _sample()
    result = review_media(raw, width=4, height=2, sha256=sha256(raw).hexdigest())
    assert result["passed"] is True and result["visualReviewed"] is False
    blank = _png(Image.new("RGBA", (1, 1)))
    mismatch = review_media(blank, width=4, height=2, sha256="0" * 64, original=raw)
    assert mismatch["passed"] is False
    assert mismatch["issues"] == [
        "width_mismatch",
        "height_mismatch",
        "digest_mismatch",
        "no_visible_pixels",
        "source_size_mismatch",
    ]
    with pytest.raises(MediaError):
        image_diff(raw, blank)
    with pytest.raises(MediaError):
        review_media(raw, allowed_region=[0, 0, 1, 1])
    with pytest.raises(MediaError):
        review_media(raw, sha256="not-a-hash")


@pytest.mark.parametrize(
    "region",
    [[0, 0, 5, 1], [1, 1, 0, 1], [True, 0, 1, 1], [0, 0, 0.5, 2], [-1, 0, 2, 1], [0], "left"],
)
def test_invalid_regions_never_clip_silently(region: object) -> None:
    with pytest.raises(MediaError):
        image_view(_sample(), region)
    with pytest.raises(MediaError):
        image_diff(_sample(), _sample(), region)


def test_color_and_budget_boundaries() -> None:
    for color in ["red", "#ffff", "#ＦＦ００００"]:
        with pytest.raises(MediaError):
            image_locate(_sample(), color)
    with pytest.raises(MediaError):
        image_locate(_sample(), "#ff0000", True)
    with pytest.raises(MediaError):
        image_view(_sample(), max_side=2049)
    with pytest.raises(MediaError):
        decode_image(_sample(), max_pixels=7)
    with pytest.raises(MediaError):
        decode_image(_sample(), max_side=3)
    with pytest.raises(MediaError):
        decode_image(_sample(), max_pixels=2**40)
    with pytest.raises(MediaError):
        decode_image(bytes(MAX_BYTES + 1))


@pytest.mark.parametrize("encoding", ["PNG", "WEBP", "GIF"])
def test_animated_inputs_are_not_silently_converted_to_first_frame(encoding: str) -> None:
    output = BytesIO()
    Image.new("RGB", (4, 4), "white").save(
        output,
        format=encoding,
        save_all=True,
        append_images=[Image.new("RGB", (4, 4), "black")],
        duration=200,
    )
    with pytest.raises(MediaError):
        decode_image(output.getvalue())


def test_rejects_malformed_checksums_and_bombs_before_codec_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _sample()
    oversized = bytearray(source)
    oversized[16:24] = (5000).to_bytes(4) * 2
    oversized[29:33] = crc32(oversized[12:29]).to_bytes(4)
    broken = bytearray(source)
    broken[-16] ^= 1
    webp = b"RIFF" + (22).to_bytes(4, "little") + b"WEBPVP8X" + bytes(8) + b"\xff" * 6

    def unexpected_open(*args: object, **kwargs: object) -> None:
        pytest.fail("超限输入不应抵达图像解码器")

    monkeypatch.setattr(Image, "open", unexpected_open)
    for bad in [bytes(oversized), bytes(broken), webp, b"<svg/>", b"", b"https://example.org"]:
        with pytest.raises(MediaError):
            decode_image(bad)
