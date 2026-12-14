"""离线巡游验收。从已入库交互工程的机位自动插值，不覆盖 Flash 原片或写回作品。"""

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from toolkits.studio_chat.video import review_video
from toolkits.studio_chat.video_timeline import MAX_TOTAL_PIXELS
from toolkits.studio_chat.world_film import render_webgl_film


def render_tour(folder: Path) -> None:
    """使用相同的软件 WebGL2 模板与模型设计的所有机位生成循环运镜演示。"""
    project = json.loads((folder / "interaction.json").read_text(encoding="utf-8"))
    views = [item["camera"] for item in project["views"]]
    spec = {**project["scene"], "camera": views[0]}
    width, height = spec["width"], spec["height"]
    fps = 15
    count = min(len(views) * 2 * fps, 12 * fps, MAX_TOTAL_PIXELS // (width * height))
    if count <= len(views):
        raise ValueError("机位超过可用的帧数")
    tracks = []
    for name in ("eye", "target", "fov"):
        keys = []
        for index, view in enumerate([*views, views[0]]):
            values = view[name] if name != "fov" else [view[name]]
            keys.append([round((count - 1) * index / len(views)), *values])
        if any(key[1:] != keys[0][1:] for key in keys):
            tracks.append({"target": "camera", "property": name, "easing": "spline", "keys": keys})
    timeline = {
        "width": width,
        "height": height,
        "fps": fps,
        "frames": count,
        "tracks": tracks,
        "useMotions": bool(spec.get("motions")),
    }
    with TemporaryDirectory(dir=folder) as temp:

        def rasterize(html: bytes, frames: int) -> Iterator[tuple[int, bytes]]:
            script = Path(__file__).resolve().parents[1] / "tooling" / "chat-world-frames.mjs"
            subprocess.run(
                ["node", str(script), temp, str(frames)], input=html, check=True, timeout=400
            )
            for index in range(frames):
                yield index, (Path(temp) / f"{index}.png").read_bytes()

        data = render_webgl_film({"action": "scene", "spec": spec}, timeline, temp, rasterize)
        report = review_video(data, timeline, temp)
        assert report["passed"] and not report["frozenPairs"], report
        (folder / "tour.mp4").write_bytes(data)
        (folder / "tour-check.json").write_text(
            json.dumps({"timeline": timeline, "report": report}, indent=2), encoding="utf-8"
        )
        print(folder.name, count, report["durationMs"], report["frozenPairs"], flush=True)


if __name__ == "__main__":
    root = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"])
    for name in ("tide", "summit"):
        render_tour(root / name)
