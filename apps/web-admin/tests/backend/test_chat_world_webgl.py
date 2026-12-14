"""WebGL2 本地副本只嵌入可信模板和同一几何，不让场景文本成为脚本。"""

import json
import re
from base64 import b64encode
from hashlib import sha256

import pytest

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.interaction import build_interaction
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.world_webgl import build_world_viewer


def _scene() -> Record:
    return {
        "width": 128,
        "height": 80,
        "camera": {"eye": [0, 1, 3], "target": [0, 0, 0]},
        "effects": {
            "water": {"level": -0.6},
            "particles": [
                {"center": [0, 1, 0], "size": [2, 3, 2], "count": 16, "color": "#abcdef"}
            ],
        },
        "motions": [{"type": "rigid", "objects": ["o"], "period": 6, "angle": 12}],
        "materials": [{"id": "m", "color": "#72af31", "opacity": 0.8}],
        "meshes": [{"id": "b", "type": "box"}],
        "objects": [{"id": "o", "mesh": "b", "material": "m", "position": [0, 0, 0]}],
    }


_OTHER = {"eye": [3, 1, 4], "target": [0, 0, 0], "fov": 47}


def _fallback(spec: Record) -> bytes:
    return build_interaction(
        "回退",
        [("主", render_scene(spec)), ("侧", render_scene({**spec, "camera": _OTHER}))],
        scene=spec,
    )


def test_webgl_embeds_verified_geometry_and_csp_protected_script() -> None:
    spec = _scene()
    caption = '</script><script src="untrusted"></script>'
    cameras = [spec["camera"], {"name": caption, "camera": _OTHER}]
    page = build_world_viewer(caption, spec, cameras, _fallback(spec)).decode()
    assert caption not in page and "<script src=" not in page
    assert page.count("<script") == page.count("</script>") == 2
    body = page.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    doc = json.loads(body)
    assert doc["world"] == compile_scene(spec, (128, 80))
    assert len(doc["cameras"]) == 2 and doc["cameras"][1]["name"] == caption
    digest = re.search(r"script-src 'sha256-([^']+)'", page)
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]
    assert digest and digest[1] == b64encode(sha256(script.encode()).digest()).decode()
    assert 'id="fullscreen"' in page and "document.documentElement.requestFullscreen()" in script
    assert "window.top===window" in script and "fullscreenchange" in script
    assert 'href="./index.html"' in page and "data:video/" not in page


def test_webgl_rejects_bad_fallback_camera_and_model() -> None:
    spec = _scene()
    fallback = _fallback(spec)
    with pytest.raises(ValueError, match="备用"):
        build_world_viewer("标题", spec, [], fallback + b"broken")
    with pytest.raises(ValueError, match="视线"):
        build_world_viewer("标题", spec, [{"eye": [0, 0, 0], "target": [0, 0, 0]}], fallback)
    with pytest.raises(ValueError):
        build_world_viewer("标题", {**spec, "objects": []}, [], fallback)
