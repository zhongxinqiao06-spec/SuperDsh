"""CPU 动画入口。只对图层或三维源稿逐帧重绘，审计以实际 MP4 解码结果为准。"""

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from hashlib import sha256
from itertools import groupby
from time import monotonic

from PIL import Image

from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.video_codec import decode_frame, encode_movie, frame_checksums
from toolkits.studio_chat.video_timeline import (
    MAX_FRAME_PIXELS,
    MAX_FRAMES,
    MAX_TOTAL_PIXELS,
    Timeline,
    frame_document,
    parse_timeline,
    project_frame,
    validate_timeline,
)

__all__ = ["frame_document", "render_video", "review_video", "sample_video", "validate_timeline"]


def render_source(document: dict[str, object]) -> bytes:
    """三维对象由场景内核重新投影和遮挡，绝不以光栅平移替代。"""
    if document.get("action") == "scene":
        from toolkits.studio_chat.scene import render_scene

        spec = document.get("spec")
        if set(document) != {"action", "spec"} or not isinstance(spec, dict):
            raise ValueError("需要可重绘的三维场景源稿")
        return render_scene(spec)
    return reopen_document(document).png


def rgb_frame(png: bytes, timeline: Timeline) -> bytes:
    """实时编码与断点恢复使用同一画幅、透明通道和黑底合成规则。"""
    with decode_image(png, max_side=1920, max_pixels=MAX_FRAME_PIXELS) as frame:
        if frame.size != (timeline.width, timeline.height):
            raise ValueError("渲染结果与时间线尺寸不符")
        with Image.new("RGB", frame.size, "black") as rgb:
            rgb.paste(frame, mask=frame.getchannel("A"))
            return rgb.tobytes()


def _pixels(document: dict[str, object], timeline: Timeline, timeout: float) -> Iterator[bytes]:
    start = monotonic()
    budget = timeout - min(2.0, timeout / 8)

    def raster(index: int) -> bytes:
        if monotonic() - start > budget:
            raise ValueError("逐帧渲染超过预算，请减少帧数、图层或场景复杂度")
        return rgb_frame(render_source(project_frame(document, timeline, index)), timeline)

    # 只在受管短片工作进程内并行有限的中小画幅帧。分小批、顺序编码，避免提前分配整条时间线。
    spec = document.get("spec")
    if (
        document.get("action") == "scene"
        and isinstance(spec, dict)
        and spec.get("samples", 1) == 1
        and timeline.width * timeline.height <= 540000
        and timeline.frames >= 8
    ):
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="frame") as pool:
            for first in range(0, timeline.frames, 2):
                yield from pool.map(raster, range(first, min(first + 2, timeline.frames)))
    else:
        for index in range(timeline.frames):
            yield raster(index)


def render_video(
    document: dict[str, object],
    timeline: dict[str, object],
    directory: str,
    *,
    timeout: float = 36,
) -> bytes:
    """生成待复核 H.264。只有宿主可延长离线时限，时间线不能自行提升运行预算。"""
    track = parse_timeline(timeline)
    return encode_movie(_pixels(document, track, timeout), track, directory, timeout=timeout)


def sample_video(data: bytes, frame: int, directory: str) -> bytes:
    """从已授权视频按零基帧号精确取样，返回重新解码的无损 PNG。"""
    png = decode_frame(data, frame, directory)
    with decode_image(png, max_side=1920, max_pixels=MAX_FRAME_PIXELS):
        return png


def _header(report: str, prefix: str, separator: str) -> tuple[int, int]:
    match = re.search(rf"^#{prefix} 0: (\d+){separator}(\d+)\s*$", report, re.MULTILINE)
    if not match or min(int(match[1]), int(match[2])) <= 0:
        raise ValueError("视频的实际时间基或画幅无法读取")
    return int(match[1]), int(match[2])


def _streams(report: str, pixels: int) -> tuple[list[str], int, list[str]]:
    """检查每个解码帧的 PTS、时长、字节数和摘要。音轨按 48k 单声道累计。"""
    hashes: list[str] = []
    samples = 0
    issues: set[str] = set()
    for line in report.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        fields = [value.strip() for value in line.split(",")]
        if len(fields) != 6 or not re.fullmatch("[0-9a-f]{64}", fields[5]):
            raise ValueError("无法解析已解码帧的校验信息")
        stream, _, pts, duration, size = map(int, fields[:5])
        if stream == 0:
            if pts != len(hashes) or duration != 1 or size != pixels * 3:
                issues.add("video_timestamps_or_size_invalid")
            hashes.append(fields[5])
        elif stream == 1:
            if pts != samples or duration <= 0 or size != duration * 2:
                issues.add("audio_timestamps_or_size_invalid")
            samples += duration
        else:
            raise ValueError("出现未授权的音视频轨道")
    if not hashes or len(hashes) > MAX_FRAMES or pixels * len(hashes) > MAX_TOTAL_PIXELS:
        raise ValueError("视频帧数或总像素超出预算")
    return hashes, samples, sorted(issues)


def review_video(data: bytes, timeline: dict[str, object], directory: str) -> dict[str, object]:
    """重解码全片并校验时长、画幅和音轨。首中尾的哈希与 sample_video 的 PNG 对应。"""
    expected = parse_timeline(timeline)
    report = frame_checksums(data, directory)
    width, height = _header(report, "dimensions", "x")
    numerator, denominator = _header(report, "tb", "/")
    fps = Fraction(denominator, numerator)
    hashes, audio_samples, issues = _streams(report, width * height)
    count = len(hashes)
    duration = count / fps
    if (width, height) != (expected.width, expected.height):
        issues.append("frame_size_mismatch")
    if count != expected.frames:
        issues.append("frame_count_mismatch")
    if fps != expected.fps:
        issues.append("frame_rate_mismatch")
    if duration != Fraction(expected.frames, expected.fps):
        issues.append("duration_mismatch")
    if bool(audio_samples) != (expected.toneHz is not None):
        issues.append("audio_track_mismatch")
    # AAC 末包可被零填充。只容忍一个编码块，不能用容器声明的总时长代替声音证据。
    if audio_samples and abs(audio_samples - 48000 * duration) > 1024:
        issues.append("audio_duration_mismatch")
    runs = [sum(1 for _ in group) for _, group in groupby(hashes)]
    if len(runs) == 1:
        issues.append("all_frames_frozen")
    samples = [
        {"frame": index, "sha256": sha256(sample_video(data, index, directory)).hexdigest()}
        for index in sorted({0, count // 2, count - 1})
    ]
    return {
        "passed": not issues,
        "issues": issues,
        "sha256": sha256(data).hexdigest(),
        "width": width,
        "height": height,
        "frames": count,
        "fps": int(fps) if fps.denominator == 1 else float(fps),
        "durationMs": round(1000 * duration),
        "frozenPairs": count - len(runs),
        "longestFreeze": max(runs) if max(runs) > 1 else 0,
        "hasAudio": bool(audio_samples),
        "audioDurationMs": round(audio_samples / 48),
        "samples": samples,
        "visualReviewed": False,
    }
