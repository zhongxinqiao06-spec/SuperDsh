"""导出可离线运行的 WebGL2 工程预览，不改原交互件的协议和发布校验。"""

import json
from base64 import b64encode
from hashlib import sha256
from html import escape

from toolkits.studio_chat.celestial_light import CelestialLight
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.interaction import check_interaction
from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.interaction_motion import MOTION
from toolkits.studio_chat.scene_geometry import Camera
from toolkits.studio_chat.world_webgl_controls import CONTROLS
from toolkits.studio_chat.world_webgl_material import MATERIAL_JS
from toolkits.studio_chat.world_webgl_programs import PROGRAMS
from toolkits.studio_chat.world_webgl_renderer import RENDERER

_HEADER = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; object-src 'none';base-uri 'none'">
<title>{label}</title>
"""
_STYLE = """
<style>
*{box-sizing:border-box}body{margin:0;background:#08131e;color:#f6feff;font:14px/1.4 system-ui,sans-serif}
canvas{position:fixed;inset:0;width:100%;height:100%;touch-action:none;cursor:grab}
canvas:active{cursor:grabbing}
header,footer{position:fixed;left:0;right:0;display:flex;align-items:center;gap:12px;padding:22px;pointer-events:none;text-shadow:0 1px 6px #000}
header{top:0;background:linear-gradient(#02091399,transparent);justify-content:space-between}
strong{font-size:19px;letter-spacing:.06em;overflow-wrap:anywhere}
a{color:inherit;pointer-events:auto;white-space:nowrap;text-underline-offset:4px}
header button{flex:none;pointer-events:auto;background:#06111bd9;border:1px solid #ffffff55;border-radius:12px}
header strong{margin-right:auto}
footer{bottom:0;background:linear-gradient(transparent,#020913b0);flex-direction:column}
nav,button{border-radius:14px}nav{display:flex;gap:4px;flex-wrap:wrap;justify-content:center;padding:5px;background:#06111bc7;border:1px solid #ffffff40;pointer-events:auto}
button{display:block;cursor:pointer;padding:10px 14px;font:inherit;background:transparent;color:inherit;border:0}
button[aria-pressed=true]{background:#9af6f2;color:#0a2730;font-weight:600}
button:hover{outline:1px solid #fff}
main{position:fixed;inset:0;display:grid;place-content:center;text-align:center;padding:25px;background:#0a1c2c}
.clean header,.clean footer,[hidden]{display:none}
@media(max-width:640px){header,footer{padding:12px}small{display:none}button{padding:8px 10px}}
</style>
"""
_BEGIN = """
'use strict'
const canvas=document.getElementById('world')
const fail=error=>{
  console.error(error)
  document.querySelector('main').hidden=false
}
function init(){
const {world,cameras}=JSON.parse(document.getElementById('scene').textContent)
const scene=world.source,fx=scene.effects||{}
const rgb=s=>[1,3,5].map(i=>parseInt(s.slice(i,i+2),16)/255)
const gl=canvas.getContext('webgl2',{alpha:false,antialias:false})
if(!gl)throw Error('WebGL2 不可用')
"""
_END = """
}
try{init()}catch(error){fail(error)}
"""


def _label(text: object) -> str:
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 90 or not text.isprintable():
        raise ValueError("需要简短、非空的单行标题或机位名称")
    return text.strip()


def _views(primary: Record, cameras: list[Record]) -> list[Record]:
    views: list[Record] = []
    if len(cameras) > 12:
        raise ValueError("最多提供十二个候选机位")
    for item in [{"name": "主机位", "camera": primary}, *cameras]:
        camera = Camera.model_validate(item.get("camera", item))
        if sum((a - b) ** 2 for a, b in zip(camera.target, camera.eye, strict=True)) < 1e-10:
            raise ValueError("机位视线不能为零")
        params = camera.model_dump()
        if any(row["camera"] == params for row in views):
            continue
        views.append({"name": _label(item.get("name", f"机位 {len(views) + 1}")), "camera": params})
    return views


def build_world_viewer(title: str, spec: Record, cameras: list[Record], fallback: bytes) -> bytes:
    """复用已审计的场景、镜头与运动，保留同目录 index.html 作为无 WebGL 的访问入口。"""
    if not check_interaction(fallback)["passed"]:
        raise ValueError("备用离线作品核验失败")
    return _viewer(title, spec, cameras, True)


def embedded_viewer(title: str, spec: Record, cameras: list[Record]) -> bytes:
    """根据可信三维工程生成独立页面，内嵌时没有外部跳转或资源加载。"""
    return _viewer(title, spec, cameras, False)


def celestial_viewer(title: str, spec: Record, views: list[Record], plan: Record) -> bytes:
    """在已求解整景之上增加静态天穹，不改变原有交互包或启用动画。"""
    ids = [p["id"] for p in spec["objects"]]
    orbit = plan["planet"]
    contacts = [ids.index(k) for k in dict.fromkeys(plan.get("anchors", [])) if k in ids]
    sky = CelestialLight(
        **plan["cosmos"],
        globe=ids.index(orbit["body"]),
        annulus=ids.index(orbit["annulus"]),
        ground=ids.index(plan["surface"]),
        contacts=contacts[:24],
    )
    return _viewer(title, spec, views, False, sky)


def _viewer(
    title: str, spec: Record, cameras: list[Record], links: bool, sky: CelestialLight | None = None
) -> bytes:
    label = escape(_label(title))
    link = '<a href="./index.html">机位与短片</a>' if links else ""
    fallback_link = '<a href="./index.html">查看离线作品</a>' if links else ""
    world = compile_scene(spec, (spec["width"], spec["height"]))
    if sky:
        world["sky"] = sky.model_dump()
    views = _views(spec["camera"], cameras)
    # 设计稿仅进入 JSON 数据块。所有可执行脚本固定，策略哈希不随模型输出变化。
    payload = json.dumps(
        {"world": world, "cameras": views},
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    script = "\n".join((_BEGIN, MOTION, MATERIAL_JS, PROGRAMS, RENDERER, CONTROLS, _END))
    digest = b64encode(sha256(script.encode()).digest()).decode()
    header = _HEADER.format(digest=digest, label=label)
    return f"""{header}{_STYLE}<body>
<canvas id="world" aria-label="{label}"></canvas>
<header><strong>{label}</strong>{link}<button id="fullscreen" hidden>全屏查看</button></header>
<footer><small>拖动转向　滚轮进退　WASD 移动　Q/E 升降　P 播放或暂停　R 复位　H 隐藏控件</small>
<nav aria-label="观察机位"></nav></footer>
<main hidden><p>当前设备无法完成 WebGL2 绘制。</p>{fallback_link}</main>
<script id="scene" type="application/json">{payload}</script>
<script>{script}</script></body></html>""".encode()
