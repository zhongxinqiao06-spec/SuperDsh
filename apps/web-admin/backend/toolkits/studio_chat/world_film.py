"""可选的离线 WebGL 逐帧导出。宿主持有浏览器，工具只收发封闭页面和有序 PNG。"""

import json
from base64 import b64encode
from collections.abc import Callable, Iterable, Iterator
from hashlib import sha256

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.interaction_motion import MOTION
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.scene_geometry import Camera
from toolkits.studio_chat.video_codec import encode_movie
from toolkits.studio_chat.video_timeline import (
    MAX_FRAME_PIXELS,
    Timeline,
    parse_timeline,
    project_frame,
)
from toolkits.studio_chat.world_webgl import _BEGIN, _END, _HEADER
from toolkits.studio_chat.world_webgl_material import MATERIAL_JS
from toolkits.studio_chat.world_webgl_programs import PROGRAMS
from toolkits.studio_chat.world_webgl_renderer import RENDERER

type Rasterize = Callable[[bytes, int], Iterable[tuple[int, bytes]]]

_SEEK = """
window.drawFrame = index => {
  if(!Number.isInteger(index) || index<0 || index>=cameras.length) throw Error('无效帧')
  const {eye,target,fov,time}=cameras[index],v=delta(target,eye)
  const forward=unit(v), right=unit(cross(forward,[0,1,0]))
  if(!Math.hypot(...right)) throw Error('不支持垂直镜头')
  paint({eye,forward,right,up:cross(right,forward),fov,distance:Math.hypot(...v)},time)
  if(gl.isContextLost()||gl.getError()!==gl.NO_ERROR) throw Error('离线绘制失败')
  return canvas.toDataURL('image/png')
}
"""


def frame_source(source: Record, track: Timeline) -> bytes:
    """相机和时间均由 CPU 工程投影，不使用墙钟、录屏、网络或模型脚本。"""
    if source.get("action") != "scene" or any(t.target != "camera" for t in track.tracks):
        raise ValueError("仅支持三维相机轨道和已绑定的主体动作")
    world = compile_scene(source["spec"], (track.width, track.height))
    cameras = []
    for i in range(track.frames):
        spec = project_frame(source, track, i)["spec"]
        assert isinstance(spec, dict)
        cameras.append({**spec["camera"], "time": spec.get("time", 0)})
    return _document(world, cameras, track.width, track.height)


def sample_views(spec: Record, cameras: list[Record], rasterize: Rasterize) -> list[bytes]:
    """固定同一时刻，复用交付着色程序取景。拒绝乱序、漏帧或伪造的画幅。"""
    if len(cameras) != 3:
        raise ValueError("整景审片需要三个机位")
    width, height = spec["width"], spec["height"]
    world = compile_scene(spec, (width, height))
    poses = [
        {**Camera.model_validate(c).model_dump(), "time": spec.get("time", 0)} for c in cameras
    ]
    output: list[bytes] = []
    for i, png in rasterize(_document(world, poses, width, height), len(poses)):
        if type(i) is not int or i != len(output) or i >= len(poses):
            raise ValueError("机位取样顺序错误")
        _check_image(png, width, height)
        output.append(png)
    if len(output) != len(poses):
        raise ValueError("机位图不完整")
    return output


def _document(world: Record, cameras: list[Record], width: int, height: int) -> bytes:
    payload = json.dumps(
        {"world": world, "cameras": cameras},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    script = "\n".join((_BEGIN, MOTION, MATERIAL_JS, PROGRAMS, RENDERER, _SEEK, _END))
    header = _HEADER.format(
        label="离线取帧", digest=b64encode(sha256(script.encode()).digest()).decode()
    )
    return f"""{header}<body><canvas id="world" width="{width}" height="{height}"></canvas>
<main hidden>取帧失败</main><script id="scene" type="application/json">{payload}</script>
<script>{script}</script></body></html>""".encode()


def _check_image(data: bytes, width: int, height: int, *, pixels: bool = False) -> bytes:
    if not isinstance(data, bytes) or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("帧格式错误")
    with decode_image(data, max_side=1920, max_pixels=MAX_FRAME_PIXELS) as image:
        if image.size != (width, height) or image.getchannel("A").getextrema() != (255, 255):
            raise ValueError("画幅或不透明度不符")
        if not pixels:
            return data
        with image.convert("RGB") as rgb:
            return rgb.tobytes()


def checked_pixels(items: Iterable[tuple[int, bytes]], track: Timeline) -> Iterator[bytes]:
    """禁止漏帧、乱序、过量或以其他尺寸图像代替电影画幅。"""
    count = 0
    for index, data in items:
        if type(index) is not int or index != count or index >= track.frames:
            raise ValueError("帧标识或格式错误")
        yield _check_image(data, track.width, track.height, pixels=True)
        count += 1
    if count != track.frames:
        raise ValueError("帧数不足")


def render_webgl_film(
    source: Record, timeline: Record, directory: str, rasterize: Rasterize
) -> bytes:
    """宿主按帧返回无损取样，复用既有编码、重解码和抽检链。"""
    track = parse_timeline(timeline)
    frames = rasterize(frame_source(source, track), track.frames)
    return encode_movie(checked_pixels(frames, track), track, directory, timeout=480)
