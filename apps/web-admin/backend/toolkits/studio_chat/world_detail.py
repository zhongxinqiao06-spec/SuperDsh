"""用可见像素定位主体，为整景评审补充同帧近看证据。"""

from io import BytesIO

from PIL import Image

from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.world_direction import Stage


def detail_sheet(scene: Stage, overview: bytes, front: bytes) -> bytes:
    """先看主视与局部，再看完整空间。按可见区域截取，不修改颜色或补绘缺失细节。"""
    rows = scene_report({**scene.spec, "samples": 1})["objects"]
    assert isinstance(rows, list)
    boxes = [r["bounds"] for r in rows if r["id"] in scene.ids and r["bounds"]]
    if not boxes:
        raise ValueError("无可核对的主体细节")
    left = min(b[0] for b in boxes)
    top = min(b[1] for b in boxes)
    right = max(b[0] + b[2] for b in boxes)
    bottom = max(b[1] + b[3] for b in boxes)
    margin = max(2, round(0.09 * max(right - left, bottom - top)))
    with decode_image(front) as view, decode_image(overview) as angles:
        if view.size != (scene.spec["width"], scene.spec["height"]):
            raise ValueError("主视图尺寸与投影不一致")
        rect = (
            max(0, left - margin),
            max(0, top - margin),
            min(view.width, right + margin),
            min(view.height, bottom + margin),
        )
        with Image.new("RGB", (1200, 644), "#222631") as board, view.crop(rect) as region:
            with view.resize((576, 336), Image.Resampling.LANCZOS) as overview_view:
                board.paste(overview_view, (12, 12))
            fit = min(576 / region.width, 336 / region.height)
            size = (max(1, round(region.width * fit)), max(1, round(region.height * fit)))
            with region.resize(size, Image.Resampling.BICUBIC) as close:
                board.paste(close, (900 - close.width // 2, 180 - close.height // 2))
            board.paste(angles, (0, 364))
            result = BytesIO()
            board.save(result, format="PNG")
            return result.getvalue()
