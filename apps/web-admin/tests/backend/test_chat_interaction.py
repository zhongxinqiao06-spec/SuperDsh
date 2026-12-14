"""检查离线作品的固定模板、内嵌媒体、可复现性和场景时间线，不代替浏览器实测。"""

import os
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import pytest

from toolkits.studio_chat.interaction import build_interaction, check_interaction
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.video import frame_document, render_video, validate_timeline


def _source() -> dict:
    return {
        "action": "scene",
        "spec": {
            "width": 128,
            "height": 80,
            "camera": {"eye": [0, 1, 4], "target": [0, 0, 0]},
            "meshes": [{"id": "mesh", "type": "box"}],
            "materials": [{"id": "material", "color": "#fda855"}],
            "objects": [
                {"id": "subject", "mesh": "mesh", "position": [0, 0, 0], "material": "material"}
            ],
            "time": 2.0,
        },
    }


def _timeline() -> dict:
    return {
        "width": 128,
        "height": 80,
        "frames": 9,
        "fps": 8,
        "toneHz": 330,
        "tracks": [
            {
                "target": "camera",
                "property": "eye",
                "easing": "spline",
                "keys": [[0, -2, 1, 4], [4, 0, 1, 4], [8, 2, 2, 4]],
            }
        ],
    }


def _views() -> list[tuple[str, bytes]]:
    return [
        (name, render_scene(cast(dict, frame_document(_source(), _timeline(), n)["spec"])))
        for n, name in [(0, "左侧"), (4, "正面"), (8, "右侧")]
    ]


def test_interaction_static_contract_rejects_modified_scripts_or_frames() -> None:
    photos = _views()
    html = build_interaction("展厅 & '光'", photos)
    assert html == build_interaction("展厅 & '光'", photos)
    report = check_interaction(html)
    assert report["passed"] and report["browserTested"] is False
    assert report["views"] == 3 and not report["hasVideo"]
    assert report["viewSha256"] == [sha256(data).hexdigest() for _, data in photos]
    assert b"connect-src 'none'" in html and b"script-src 'sha256-" in html
    assert b"innerHTML" not in html and b"fetch(" not in html
    for changed in (
        html + b"<script>alert(1)</script>",
        html.replace(b"4200", b"4100"),
        html.replace(b64encode(photos[0][1]), b64encode(photos[1][1])),
        html.replace(b"data:image/png;base64,", b"file:"),
        html[:300],
    ):
        assert not check_interaction(changed)["passed"]
    with pytest.raises(ValueError):
        build_interaction("</script>", photos)
    with pytest.raises(ValueError):
        build_interaction("图", [photos[0], ("同图不同名", photos[0][1])])
    with pytest.raises(ValueError):
        build_interaction("图", photos, b"1234ftypvideo")


def test_interaction_embeds_real_movie_and_enforces_host_budget() -> None:
    root = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]).resolve()
    assert root.is_relative_to(
        Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
    )
    with TemporaryDirectory(dir=root) as directory:
        data = render_video(_source(), _timeline(), directory, timeout=480)
        html = build_interaction("移动机位", _views(), data)
        report = check_interaction(html)
        assert report["passed"] and report["hasVideo"] and report["hasAudio"]
        assert report["videoSha256"] == sha256(data).hexdigest()
        assert b"data:video/mp4;base64," + b64encode(data) in html
        for timeout in [0, 481, float("nan"), True]:
            with pytest.raises(ValueError):
                render_video(_source(), _timeline(), directory, timeout=timeout)
        assert not list(Path(directory).iterdir())
    with pytest.raises(ValueError):
        validate_timeline({**_timeline(), "timeout": 480})


def test_clock_absolute_seconds_and_monotone_camera_spline() -> None:
    source, timeline = _source(), _timeline()
    specs = [cast(dict, frame_document(source, timeline, n)["spec"]) for n in range(9)]
    assert [spec["time"] for spec in specs] == [2 + n / 8 for n in range(9)]
    assert source["spec"]["time"] == 2
    xs = [spec["camera"]["eye"][0] for spec in specs]
    assert xs == sorted(xs) and xs[0] == -2 and xs[4] == 0 and xs[-1] == 2
    assert xs[4] - xs[3] == xs[5] - xs[4] and xs[1] - xs[0] < xs[4] - xs[3]
    del source["spec"]["time"]
    assert "time" not in cast(dict, frame_document(source, timeline, 4)["spec"])
    source["spec"]["effects"] = {"bloom": 0.3}
    assert cast(dict, frame_document(source, timeline, 4)["spec"])["time"] == 0.5
