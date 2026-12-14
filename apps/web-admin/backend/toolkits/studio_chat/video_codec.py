"""受控的 FFmpeg 编解码边界。只接受像素或已授权字节，不拼接用户路径、命令或滤镜。"""

import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer

from app.integrations.dsh.process_tree import WindowsProcessTree
from toolkits.studio_chat.media_decode import MAX_BYTES
from toolkits.studio_chat.video_timeline import MAX_FRAME_PIXELS, MAX_FRAMES, Timeline

_COMMON = [
    "-nostdin",
    "-loglevel",
    "error",
    "-nostats",
    "-xerror",
    "-max_alloc",
    "33554432",
    "-filter_threads",
    "1",
    "-threads",
    "1",
    "-protocol_whitelist",
    "pipe",
]
_DECODE = [
    "-f",
    "mov",
    "-max_pixels",
    str(MAX_FRAME_PIXELS),
    "-enable_drefs",
    "0",
    "-use_absolute_path",
    "0",
    "-noautorotate",
    "-c:v",
    "h264",
    "-c:a",
    "aac",
    "-i",
    "pipe:0",
]


def _executable() -> str:
    """沿用部署端选择，Windows 优先使用仓库锁定的本地二进制。"""
    configured = os.getenv("WEB_ADMIN_FFMPEG_EXECUTABLE")
    if configured:
        executable = configured
    elif sys.platform == "linux":
        executable = shutil.which("ffmpeg") or ""
    else:
        try:
            executable = str(import_module("imageio_ffmpeg").get_ffmpeg_exe())
        except (ImportError, RuntimeError):
            executable = ""
    if not executable or not Path(executable).is_absolute() or not Path(executable).is_file():
        raise ValueError("未找到已配置的 FFmpeg，无法处理视频")
    return executable


def _run(
    args: list[str],
    directory: str,
    *,
    source: bytes | None = None,
    pixels: Iterable[bytes] | None = None,
    timeout: float = 16,
) -> bytes:
    """有界超时覆盖阻塞写入。取消、异常或下游提前关闭时始终回收进程和管道。"""
    if source is not None and (
        not isinstance(source, bytes)
        or not 12 <= len(source) <= MAX_BYTES
        or source[4:8] != b"ftyp"
    ):
        raise ValueError("请提供大小不超过 16 MiB 的 MP4 候选")
    command = [_executable(), *_COMMON, *args]
    tree = WindowsProcessTree()
    expired = Event()
    try:
        child = subprocess.Popen(
            command,
            cwd=directory,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if pixels is None else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={
                key: value
                for key, value in os.environ.items()
                if key
                in {
                    "SystemRoot",
                    "SYSTEMROOT",
                    "WINDIR",
                    "PATH",
                    "LANG",
                    "LC_ALL",
                    "LD_LIBRARY_PATH",
                }
            },
        )
    except OSError:
        raise ValueError("无法启动视频编解码器") from None

    def expire() -> None:
        expired.set()
        child.kill()

    watchdog = Timer(timeout, expire)
    watchdog.daemon = True
    try:
        tree.attach(child.pid)
        watchdog.start()
        if pixels is not None:
            assert child.stdin is not None
            for frame in pixels:
                child.stdin.write(frame)
            child.stdin.close()
            child.wait()
            result = b""
        else:
            result, _ = child.communicate(input=source)
        if expired.is_set():
            raise ValueError("视频处理超时，请降低尺寸或帧数")
        if child.returncode != 0:
            raise ValueError("视频编解码失败，请检查文件完整性与画幅")
        return result
    except OSError:
        if expired.is_set():
            raise ValueError("视频处理超时，请降低尺寸或帧数") from None
        raise ValueError("视频读写失败，请检查画面和输出预算") from None
    finally:
        watchdog.cancel()
        if watchdog.is_alive():
            watchdog.join()
        if child.poll() is None:
            child.kill()
        child.wait()
        tree.close()
        if child.stdout is not None:
            child.stdout.close()
        if child.stdin is not None and not child.stdin.closed:
            try:
                child.stdin.close()
            except BrokenPipeError:
                pass


def encode_movie(
    pixels: Iterable[bytes], track: Timeline, directory: str, *, timeout: float = 36
) -> bytes:
    """逐帧输入 RGB，编码 H.264 及可选合成音轨。固定文件名只在临时私有目录可见。"""
    if type(timeout) not in (int, float) or not 1 <= timeout <= 480:
        raise ValueError("离线视频超时须在 1 至 480 秒之间")
    args = [
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgb24",
        "-video_size",
        f"{track.width}x{track.height}",
        "-framerate",
        str(track.fps),
        "-i",
        "pipe:0",
    ]
    if track.toneHz:
        duration = track.frames / track.fps
        args.extend(
            [
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={track.toneHz}:sample_rate=48000:duration={duration:.9f}",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-af",
                f"afade=t=in:d=0.01,afade=t=out:st={duration - 0.02:.9f}:d=0.02",
            ]
        )
    else:
        args.extend(["-map", "0:v:0", "-an"])
    args.extend(
        [
            "-map_metadata",
            "-1",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-bf",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-fs",
            str(MAX_BYTES + 1),
            "-f",
            "mp4",
            "movie.mp4",
        ]
    )
    with TemporaryDirectory(dir=directory) as scratch:
        _run(args, scratch, pixels=pixels, timeout=timeout)
        path = Path(scratch) / "movie.mp4"
        if not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
            raise ValueError("视频超过 16 MiB 或写入未完成")
        return path.read_bytes()


def frame_checksums(data: bytes, directory: str) -> str:
    """全量解码并逐帧记录时间戳、长度和 SHA-256，超出预算时最多再取一帧判错。"""
    output = _run(
        [
            *_DECODE,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-threads",
            "1",
            "-c:v",
            "rawvideo",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-c:a",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-frames:v",
            str(MAX_FRAMES + 1),
            "-frames:a",
            "600",
            "-hash",
            "sha256",
            "-f",
            "framehash",
            "pipe:1",
        ],
        directory,
        source=data,
    )
    return output.decode("ascii", errors="replace")


def decode_frame(data: bytes, frame: int, directory: str) -> bytes:
    """按解码顺序取原尺寸 PNG，不用关键帧快速寻址冒充精确选帧。"""
    if type(frame) is not int or not 0 <= frame < MAX_FRAMES:
        raise ValueError("请提供有效的零基帧号")
    png = _run(
        [
            *_DECODE,
            "-map",
            "0:v:0",
            "-an",
            "-threads",
            "1",
            "-vf",
            f"select=eq(n\\,{frame})",
            "-frames:v",
            "1",
            "-c:v",
            "png",
            "-pix_fmt",
            "rgb24",
            "-f",
            "image2pipe",
            "pipe:1",
        ],
        directory,
        source=data,
    )
    if not png or len(png) > MAX_BYTES:
        raise ValueError("所选帧不存在或超过图像预算")
    return png
