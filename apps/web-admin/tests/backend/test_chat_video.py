"""视频工具契约与真实本机编解码。使用隔离临时目录，不启动模型或业务服务。"""

import asyncio
import os
from collections.abc import Iterator
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import pytest
from PIL import Image

from toolkits.studio_chat.document import source_document
from toolkits.studio_chat.graphics import graphic_draw, raster_edit
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.video import (
    frame_document,
    render_video,
    review_video,
    sample_video,
    validate_timeline,
)
from toolkits.studio_chat.video_codec import _run, encode_movie
from toolkits.studio_chat.video_timeline import parse_timeline

DRAW: dict[str, object] = {
    "action": "draw",
    "spec": {
        "width": 96,
        "height": 64,
        "background": "#121c33",
        "layers": [{"id": "红方块", "type": "rect", "box": [4, 5, 20, 20], "fill": "#fe1212"}],
    },
}


def motion() -> dict:
    """小尺寸测试片仍须真实跨帧改变内容。"""
    return {
        "width": 96,
        "height": 64,
        "frames": 9,
        "fps": 9,
        "tracks": [
            {"target": "layer:红方块", "property": "offset", "keys": [[0, 0, 0], [8, 56, 8]]}
        ],
    }


@pytest.fixture
def scratch() -> Iterator[str]:
    """跟随标准验证入口，检查每条成功和异常路径均未遗留临时文件。"""
    root = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]).resolve()
    assert root.is_relative_to(
        Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
    )
    with TemporaryDirectory(dir=root) as path:
        yield path
        assert not list(Path(path).iterdir())


def test_video_h264_real_full_decode_and_aac(scratch: str) -> None:
    timeline = {**motion(), "toneHz": 440}
    original = deepcopy(DRAW)
    data = render_video(DRAW, timeline, scratch)
    assert DRAW == original
    assert data[4:8] == b"ftyp" and b"avc1" in data and b"mp4a" in data
    result = review_video(data, timeline, scratch)
    assert result["passed"] is True and not result["issues"]
    assert result["fps"] == 9 and result["frames"] == 9
    assert result["durationMs"] == 1000 and result["hasAudio"] is True
    assert abs(int(str(result["audioDurationMs"])) - 1000) <= 22
    assert result["frozenPairs"] == 0 and result["visualReviewed"] is False
    samples = cast(list[dict], result["samples"])
    assert [s["frame"] for s in samples] == [0, 4, 8]
    for sample in samples:
        index = sample["frame"]
        png = sample_video(data, index, scratch)
        assert sample["sha256"] == sha256(png).hexdigest()
        with decode_image(png) as image:
            assert image.size == (96, 64)
            pixel = image.getpixel((12 + index * 7, 12 + index))
            assert isinstance(pixel, tuple) and pixel[0] > 200
    mismatch = motion()
    mismatch.update(width=80, fps=6, frames=7)
    mismatch["tracks"][0]["keys"][-1][0] = 6
    bad = review_video(data, mismatch, scratch)
    assert bad["passed"] is False
    assert set(cast(list, bad["issues"])) == {
        "frame_size_mismatch",
        "frame_rate_mismatch",
        "frame_count_mismatch",
        "duration_mismatch",
        "audio_track_mismatch",
    }
    with pytest.raises(ValueError):
        sample_video(data, 9, scratch)
    with pytest.raises(ValueError):
        review_video(data[: len(data) // 2], timeline, scratch)


def test_frozen_movie_is_not_a_motion_candidate(scratch: str) -> None:
    timeline = motion()
    timeline["tracks"][0]["keys"][-1] = [8, 0, 0]
    data = render_video(DRAW, timeline, scratch)
    report = review_video(data, timeline, scratch)
    assert not report["passed"] and report["issues"] == ["all_frames_frozen"]
    assert report["longestFreeze"] == 9 and report["frozenPairs"] == 8
    assert report["hasAudio"] is False


def test_edit_track_uses_local_pixels_and_retains_original(scratch: str) -> None:
    timeline = motion()
    timeline["tracks"][0]["keys"][-1] = [8, 18, 0]
    with Image.new("RGB", (96, 64), "#06dd8e") as base, BytesIO() as out:
        base.save(out, "PNG")
        source = out.getvalue()
    spec = cast(dict, deepcopy(DRAW["spec"]))
    spec.update(width=48, height=36, background="#00000000")
    edit = raster_edit(source, [16, 16, 48, 36], spec)
    doc = source_document({"action": "edit", "source": edit.source}, source)
    data = render_video(doc, timeline, scratch)
    with decode_image(sample_video(data, 8, scratch)) as image:
        backdrop, subject = image.getpixel((6, 6)), image.getpixel((48, 31))
        assert isinstance(backdrop, tuple) and backdrop[1] > 180
        assert isinstance(subject, tuple) and subject[0] > 180
    timeline["tracks"][0]["keys"][-1] = [8, 36, 0]
    with pytest.raises(ValueError):
        render_video(doc, timeline, scratch)


def test_scene_reprojects_camera_and_transformed_mesh(scratch: str) -> None:
    document: dict[str, object] = {
        "action": "scene",
        "spec": {
            "width": 96,
            "height": 64,
            "camera": {"eye": [0, 1, 4], "target": [0, 0, 0]},
            "objects": [
                {"id": "subject", "mesh": "box", "material": "color", "position": [0, 0, 0]}
            ],
            "materials": [{"id": "color", "color": "#ffa017"}],
            "meshes": [{"id": "box", "type": "box"}],
        },
    }
    timeline = motion()
    timeline["tracks"] = [
        {"target": "camera", "property": "eye", "keys": [[0, 0, 1, 4], [8, 1, 2, 4]]},
        {"target": "camera", "property": "fov", "keys": [[0, 50], [8, 34]]},
        {"target": "object:subject", "property": "position", "keys": [[0, -1, 0, 0], [8, 1, 0, 0]]},
        {"target": "object:subject", "property": "rotation", "keys": [[0, 0, 0, 0], [8, 0, 90, 0]]},
        {"target": "object:subject", "property": "scale", "keys": [[0, 1, 1, 1], [8, 1, 2, 1]]},
    ]
    mid = cast(dict, frame_document(document, timeline, 4)["spec"])
    assert mid["camera"] == {"eye": [0.5, 1.5, 4], "target": [0, 0, 0], "fov": 42}
    assert mid["objects"][0]["rotation"] == [0, 45, 0]
    assert mid["objects"][0]["scale"] == [1, 1.5, 1]
    assert mid["objects"][0]["position"] == [0, 0, 0]
    result = review_video(render_video(document, timeline, scratch), timeline, scratch)
    assert result["passed"] and result["frozenPairs"] == 0


def test_validate_keys_smooth_interpolation_and_malformed_documents() -> None:
    timeline = motion()
    timeline["tracks"][0]["easing"] = "smooth"
    assert validate_timeline(validate_timeline(timeline)) == validate_timeline(timeline)
    rendered = cast(dict, frame_document(DRAW, timeline, 2)["spec"])
    assert rendered["layers"][0]["box"][:2] == [13, 6]
    assert graphic_draw(rendered).width == 96
    for key in (
        [[0, 0, 0], [0, 2, 3], [8, 3, 5]],
        [[0, 0, 0], [8, float("inf"), 3]],
        [[0, 0, 0], [8, 1]],
        [[0, 0, 0], [8.1, 2, 3]],
    ):
        with pytest.raises(ValueError):
            validate_timeline({**timeline, "tracks": [{**timeline["tracks"][0], "keys": key}]})
    timeline["tracks"][0]["target"] = "layer:missing"
    with pytest.raises(ValueError):
        frame_document(DRAW, timeline, 0)


@pytest.mark.parametrize(
    "change",
    [
        {"width": 1},
        {"width": 65},
        {"width": 1920, "height": 1920},
        {"height": True},
        {"frames": 241},
        {"fps": 31},
        {"fps": 0},
        {"toneHz": 2},
        {"tracks": []},
        {"filter": "http://example.invalid"},
        {"tracks": motion()["tracks"] * 2},
    ],
)
def test_reject_video_budget_or_unknown_configuration(change: dict) -> None:
    with pytest.raises(ValueError):
        validate_timeline({**motion(), **change})


def test_decode_only_bounded_mp4_and_kill_on_timeout(scratch: str) -> None:
    with pytest.raises(ValueError):
        sample_video(b"http://invalid", 0, scratch)
    with pytest.raises(ValueError):
        sample_video(b"0000ftyp0000", 0, scratch)
    with pytest.raises(ValueError, match="超时"):
        _run(["-f", "lavfi", "-i", "color=size=32x32", "-f", "null", "-"], scratch, timeout=0.1)


def test_cancelled_render_never_returns_partial_file(scratch: str) -> None:
    """在真实编码器等待下一帧时打断生产者，必须传播取消并释放输出文件。"""

    def cancel_stream() -> Iterator[bytes]:
        yield bytes(96 * 64 * 3)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        encode_movie(cancel_stream(), parse_timeline(motion()), scratch)


def test_timeline_budget_does_not_only_check_single_frame() -> None:
    timeline = motion()
    timeline.update(width=1920, height=1080, fps=30, frames=32)
    timeline["tracks"][0]["keys"][-1][0] = 31
    with pytest.raises(ValueError, match="总量"):
        validate_timeline(timeline)
    with pytest.raises(ValueError, match="时长"):
        validate_timeline({**timeline, "width": 96, "height": 64, "fps": 2})
