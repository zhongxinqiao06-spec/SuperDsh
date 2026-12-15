"""使用真实沙箱浏览器检验按下态、渲染证据和错误定位。"""

import os
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.infrastructure.errors import DomainError
from toolkits.studio_chat import program_probe
from toolkits.studio_chat.program_assets import inline_images
from toolkits.studio_chat.program_pack import pack
from toolkits.studio_chat.program_probe import probe
from toolkits.studio_chat.workspace import Workspace

_SCENE = """
const {renderer,scene,camera}=Studio.stage()
camera.position.z=3
const obj=new THREE.Mesh(Studio.bevel(1,1,1,.1), new THREE.MeshBasicMaterial({color:0xff9933}))
scene.add(obj)
const keys=new Set()
window.studioState={boost:false,view:false,fixed:1}
addEventListener('keydown',e=>keys.add(e.code))
addEventListener('keyup',e=>keys.delete(e.code))
addEventListener('pointerdown',()=>{studioState.view=!studioState.view})
function frame(){
  studioState.boost=keys.has('KeyW') && keys.has('ShiftLeft')
  obj.position.x=studioState.boost ? .6 : 0
  obj.position.y=studioState.view ? .4 : 0
  renderer.render(scene,camera)
  requestAnimationFrame(frame)
}
frame()
"""


def _page(code: str) -> bytes:
    return pack({"action": "program", "title": "输入实测", "parts": [["main", code]]})


@pytest.fixture
def chrome() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("需要非 root Chromium 沙箱环境")
    try:
        program_probe._chrome()
    except DomainError:
        pytest.skip("未安装系统 Chromium")


def test_held_state_and_click(chrome: None) -> None:
    combo = {"key": "w+Shift", "ms": 200, "expect": "boost"}
    click = {"x": 80, "y": 120, "ms": 200, "expect": "view"}
    result, shots = probe(_page(_SCENE), [combo, combo, click], 440, 280)
    assert result["browserTested"] and not result["issues"], result
    assert len(shots) == 4
    for sample in result["samples"][1:3]:
        assert sample["gpu"] and sample["triangles"] > 0
        assert sample["priorValue"] is False and sample["state"]["boost"] is True
        assert sample["inputEvents"] == ["KeyW", "ShiftLeft"]
    assert result["samples"][3]["state"]["view"] is True


def test_visual_change_cannot_hide_wrong_state(chrome: None) -> None:
    scene = (
        _SCENE
        + """
const panel=document.createElement('canvas')
panel.id='scale'
panel.style.cssText='position:absolute;inset:0'
root.appendChild(panel)
const ctx=panel.getContext('2d')
ctx.font='24px sans-serif'
ctx.fillText('99999',18,42)
const legend=document.createElement('div')
legend.style.cssText='position:absolute;left:24px;top:16px;font:20px sans-serif'
legend.id='legend'
legend.textContent='meters'
root.appendChild(legend)
"""
    )
    result, _ = probe(_page(scene), [{"x": 30, "y": 50, "ms": 160, "expect": "fixed"}], 440, 280)
    assert "unchanged:fixed" in result["issues"]
    assert "scale / legend" in result["samples"][0]["overlap"]


def test_error_in_author_module(chrome: None) -> None:
    result, _ = probe(_page("const x=0;\nmissingMethod()"), [], 440, 280)
    assert "no_webgl_draw" in result["issues"]
    assert "blank_frame" in result["issues"]
    assert any("missingMethod" in msg for msg in result["issues"])
    assert result["errorsAt"][0]["line"] == 3


def test_broken_shader(chrome: None) -> None:
    code = _SCENE.replace(
        "new THREE.MeshBasicMaterial({color:0xff9933})",
        "new THREE.ShaderMaterial({vertexShader:'void main(){bad();}'})",
    )
    result, _ = probe(_page(code), [], 440, 280)
    assert "shader_link" in result["issues"]
    assert any("vertex:" in msg and "bad" in msg for msg in result["issues"])


def test_report_distinct_shader_lines(chrome: None) -> None:
    result, _ = probe(
        _page("""
const gl=document.createElement('canvas').getContext('webgl')
const shader=gl.createShader(gl.VERTEX_SHADER)
gl.shaderSource(shader,'void main(){\\nabsentA();\\nabsentB();\\n}')
gl.compileShader(shader)
gl.getShaderParameter(shader,gl.COMPILE_STATUS)
"""),
        [],
        440,
        280,
    )
    assert any("absentA" in msg and "absentB" in msg for msg in result["issues"])


@pytest.mark.parametrize("recover", [False, True])
def test_compilation_before_link_or_fallback(chrome: None, recover: bool) -> None:
    code = """
const raw=document.createElement('canvas').getContext('webgl')
const vs=raw.createShader(raw.VERTEX_SHADER)
raw.shaderSource(vs,'void main(){absentFn();}')
raw.compileShader(vs)
raw.getShaderParameter(vs,raw.COMPILE_STATUS)
"""
    result, _ = probe(_page(code + (_SCENE if recover else "")), [], 440, 280)
    assert ("no_webgl_draw" in result["issues"]) is not recover
    assert any("vertex:" in msg and "absentFn" in msg for msg in result["issues"]) is not recover


def test_workspace_texture_offline(chrome: None, tmp_path: Path) -> None:
    space = Workspace(tmp_path, "f" * 64)
    buf = BytesIO()
    Image.new("RGB", (32, 32), (255, 83, 24)).save(buf, "PNG")
    ref = space.put("image", {"png": space.store(buf.getvalue(), "png")})
    scene = _SCENE.replace("color:0xff9933", f"map:new THREE.TextureLoader().load('studio:{ref}')")
    scene += """
const sky=Studio.sky(scene,{stars:1,aurora:1})
const land=Studio.ridge(scene,{radius:80})
const floor=Studio.surface(scene,{ice:1,y:-1})
function update(){
  sky(camera,1)
  floor.update(renderer,camera,1)
  requestAnimationFrame(update)
}
update()
"""
    source, _, info = inline_images(
        space, {"action": "program", "title": "离线贴图", "parts": [["scene", scene]]}
    )
    assert info[0]["ref"] == ref
    page = pack(source)
    assert b"data:image/png;base64," in page
    result, shots = probe(page, [{"key": "w+Shift", "ms": 250, "expect": "boost"}], 440, 280)
    assert result["issues"] == [], result
    with Image.open(BytesIO(shots[0])) as image:
        pixel = image.convert("RGB").getpixel((220, 140))
        assert isinstance(pixel, tuple)
        red, green, blue = pixel
        assert red > 200 and red > green > blue


def test_browser_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(program_probe.shutil, "which", lambda name: None)
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    with pytest.raises(DomainError, match="Chromium"):
        program_probe._chrome()
