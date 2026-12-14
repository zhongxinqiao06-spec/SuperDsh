"""离线交互作品的固定模板。作品数据和脚本分离，只加载内嵌图片与视频。"""

from base64 import b64encode
from hashlib import sha256
from html import escape

from toolkits.studio_chat.interaction_raster import BAND_MASK
from toolkits.studio_chat.interaction_roam import WALK_SCRIPT, WALK_STYLE

_STYLE = """
:root{color-scheme:dark;--mint:#9af5e8;--line:#e3f9ff38;--ink:#0a1620;
 --pad:clamp(18px,3.6vw,64px);font:500 15px/1.4 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
*{box-sizing:border-box}body{margin:0;background:#080e17;color:#f7fbff;overflow:hidden}
[hidden]{display:none!important}button,input{font:inherit;cursor:pointer;touch-action:manipulation}
button{border:1px solid var(--line);padding:0 18px;background:#07101edb;color:inherit;
 display:inline-flex;align-items:center;justify-content:center;gap:9px;min-height:46px;
 border-radius:16px;white-space:nowrap;transition:background .18s,color .18s}
button:hover{background:#244050}button[aria-pressed=true]{color:var(--mint);border-color:#9af5e8a6}
button:focus-visible,input:focus-visible{outline:3px solid var(--mint);outline-offset:3px}
button i{display:inline-flex}svg{width:19px;height:19px;stroke:currentColor;stroke-width:1.7;fill:none;
 stroke-linecap:round;stroke-linejoin:round;flex-shrink:0}
main,#stage,#stage img,#movie,.veil{position:absolute;inset:0;width:100%;height:100%;overflow:hidden}
#stage{touch-action:pan-y;user-select:none;--split:50%}#stage img,#movie{object-fit:contain}
#stage img{pointer-events:none}#overlay{clip-path:inset(0 0 0 var(--split))}
.veil{background:linear-gradient(#030b19b8,transparent 23%,transparent 64%,#030b19de);pointer-events:none}
header,footer{position:absolute;left:max(env(safe-area-inset-left),var(--pad));
 right:max(env(safe-area-inset-right),var(--pad));display:flex;align-items:center;gap:12px;pointer-events:none}
header{top:max(22px,env(safe-area-inset-top));justify-content:space-between}
header button,footer button,footer input,nav{pointer-events:auto}
h1{margin:0;font-size:clamp(19px,2.2vw,31px);font-weight:600;letter-spacing:.05em;display:flex;
 gap:13px;align-items:center;min-width:0;text-shadow:0 2px 10px #05131fbd}
h1 svg{width:32px;height:32px;color:var(--mint)}
h1 span,#name{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.controls{display:flex;gap:9px;align-items:center}.icon{border-radius:50%;width:46px;padding:0}
#compare{border-radius:26px}.caption{position:absolute;bottom:84px;left:0;
 text-shadow:0 2px 8px #06101d;max-width:92%}
#counter{color:var(--mint);font:600 12px ui-monospace,monospace;letter-spacing:.14em;
 display:flex;align-items:center;gap:12px}
#counter:before{content:"";width:26px;border-top:1px solid}
#name{font-size:clamp(21px,2.1vw,32px);letter-spacing:.04em;margin:7px 0 0;font-weight:500}
footer{bottom:max(26px,env(safe-area-inset-bottom));display:grid;grid-template-columns:1fr auto 1fr}
footer .controls{justify-self:end}#tour{background:#f3f9ff;color:var(--ink);justify-self:start;
 min-height:50px;font-weight:650}#tour[aria-pressed=true]{background:var(--mint)}
nav{display:flex;gap:3px;background:#081220ed;border:1px solid var(--line);
 max-width:min(56vw,860px);padding:5px;border-radius:19px;overflow-x:auto;
 overscroll-behavior-x:contain;scrollbar-width:thin;scrollbar-color:#668083 transparent}
nav button{min-height:43px;color:#d2dfec;border:0;border-radius:14px;background:transparent;padding:0 17px}
nav button[aria-pressed=true]{color:#082229;background:var(--mint);font-weight:650}
nav button span{max-width:15em;overflow:hidden;text-overflow:ellipsis}
#play{color:var(--mint);border-color:#9af5e891}
#split{position:absolute;inset:0;width:100%;height:100%;opacity:0;margin:0;cursor:ew-resize;
 appearance:none;touch-action:none}
#split::-webkit-slider-thumb{appearance:none;width:1px;height:100%}
#divider{position:absolute;top:0;bottom:0;left:var(--split);border-left:2px solid #eefaff;
 pointer-events:none;box-shadow:0 0 9px #04162388}
#divider span{position:absolute;top:50%;transform:translate(-50%,-50%);border-radius:50%;
 width:44px;height:44px;background:#ebfffe;color:#082229;display:grid;place-items:center}
#split:focus-visible+#divider span{outline:4px solid var(--mint);outline-offset:3px}
#seek{position:absolute;bottom:64px;left:0;width:100%;margin:0;accent-color:var(--mint)}
#status{position:absolute;top:22%;left:50%;transform:translateX(-50%);
 background:#091729eb;border-radius:12px;padding:12px 20px;max-width:85%;text-align:center}
#status:empty{display:none}
@media(max-width:820px){
 :root{--pad:18px;font-size:14px}header{top:max(16px,env(safe-area-inset-top))}
 h1{gap:8px}h1 svg{width:24px;height:24px}
 .caption{bottom:124px}footer{grid-template-columns:1fr auto;gap:10px;bottom:max(16px,env(safe-area-inset-bottom))}
 nav{grid-row:1;grid-column:1/-1;justify-self:center;max-width:calc(100vw - 2 * var(--pad))}
 nav button{min-height:40px;padding:0 14px}button{min-height:44px;padding:0 14px;border-radius:14px}
 #tour{min-height:44px}#seek{bottom:107px}.icon{width:44px}#compare{padding:0 12px}
}
@media(max-height:500px){
 header{top:10px}footer{bottom:10px}.caption{bottom:70px}#name{font-size:17px}
 nav{grid-row:auto;grid-column:auto;max-width:44vw}
 footer{grid-template-columns:1fr auto 1fr;gap:4px}
 #seek{bottom:54px}.caption{max-width:70%}#counter{font-size:10px}
}
@media(max-width:620px) and (max-height:500px){
 #tour,#play{font-size:0;gap:0;width:44px;padding:0}
 #name{max-width:78vw}.caption{bottom:57px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
"""

_SCRIPT = """
'use strict'
const by = id => document.getElementById(id)
const work = JSON.parse(by('work').textContent)
const views = work.views
const stage = by('stage'), still = by('still'), overlay = by('overlay')
const tour = by('tour'), compare = by('compare'), split = by('split')
const movie = by('movie'), play = by('play'), seek = by('seek'), sound = by('sound')
const fullscreen = by('fullscreen')
let current = 0, anchor = null, timer = null, touch = null
const label = (button, text) => {
  button.setAttribute('aria-label', text)
  button.querySelector('span').textContent = text
}
const pressed = (button, value) => button.setAttribute('aria-pressed', String(value))
function report(text) { by('status').textContent = text }
function stopTour() {
  clearInterval(timer)
  timer = null
  pressed(tour, false)
  label(tour, '自动巡游')
  by('tourPlay').hidden = false
  by('tourPause').hidden = true
}
function syncPlay() {
  const active = !movie.hidden
  const running = active && !movie.paused
  pressed(play, running)
  label(play, running ? '暂停短片' : active ? '继续播放' : '播放短片')
  by('clipPlay').hidden = running
  by('clipPause').hidden = !running
  seek.hidden = !active
  sound.hidden = !active || !work.movie?.audio
}
function showView(index, automatic = false) {
  if (!automatic) stopTour()
  movie.pause()
  movie.hidden = true
  syncPlay()
  report('')
  const next = (index + views.length) % views.length
  if (anchor === next) anchor = current
  current = next
  const other = anchor !== null
  const first = views[other ? anchor : current]
  const second = views[current]
  still.src = first.src
  still.alt = first.name
  overlay.hidden = split.hidden = by('divider').hidden = !other
  if (other) {
    overlay.src = second.src
    overlay.alt = second.name
  }
  pressed(compare, other)
  label(compare, other ? '退出对照' : '对照')
  by('counter').textContent = 'CAM  ' + number(current + 1) + ' / ' + number(views.length)
  by('name').textContent = other ? first.name + '  /  ' + second.name : second.name
  buttons.forEach((button, i) => pressed(button, current === i))
  const selected = buttons[current]
  const nav = by('views')
  const x = selected.offsetLeft - nav.offsetLeft - nav.scrollLeft
  if (x < 0 || x + selected.offsetWidth > nav.clientWidth) {
    selected.scrollIntoView({block:'nearest', inline:'center'})
  }
}
function toggleTour() {
  if (timer !== null) return stopTour()
  anchor = null
  showView(current)
  pressed(tour, true)
  label(tour, '暂停巡游')
  by('tourPlay').hidden = true
  by('tourPause').hidden = false
  timer = setInterval(() => showView(current + 1, true), 4200)
}
function toggleCompare() {
  if (anchor !== null) {
    anchor = null
    showView(current)
    return
  }
  anchor = current
  split.value = 50
  setSplit()
  showView(current + 1)
}
function setSplit() {
  stage.style.setProperty('--split', split.value + '%')
  split.setAttribute('aria-valuetext', '左侧 ' + split.value + '%')
}
async function togglePlayback() {
  if (play.hidden) return
  if (!movie.hidden && !movie.paused) return movie.pause()
  if (movie.hidden) {
    anchor = null
    showView(current)
    movie.hidden = false
    by('counter').textContent = 'VIDEO'
    by('name').textContent = work.title
    buttons.forEach(button => pressed(button, false))
  }
  try {
    await movie.play()
  } catch {
    if (!movie.hidden) {
      showView(current)
      report('本机无法播放该短片，可继续浏览机位。')
    }
  }
}
const number = value => String(value).padStart(2, '0')
const buttons = views.map((view, index) => {
  const button = document.createElement('button')
  const text = document.createElement('span')
  text.textContent = view.name
  button.append(text)
  button.type = 'button'
  button.dataset.view = index
  button.title = view.name
  button.onclick = () => {
    if (current === index && anchor !== null) anchor = null
    showView(index)
  }
  by('views').append(button)
  return button
})
if (work.movie) {
  play.hidden = false
  movie.src = work.movie.src
  movie.onplay = movie.onpause = syncPlay
  movie.ontimeupdate = () => {
    if (movie.duration) seek.value = 1000 * movie.currentTime / movie.duration
  }
  seek.oninput = () => {
    if (movie.duration) movie.currentTime = movie.duration * seek.value / 1000
  }
  sound.onclick = () => {
    movie.muted = !movie.muted
    pressed(sound, !movie.muted)
    sound.setAttribute('aria-label', movie.muted ? '开启声音' : '关闭声音')
    by('muted').hidden = !movie.muted
    by('audible').hidden = movie.muted
  }
}
if (document.fullscreenEnabled && document.documentElement.requestFullscreen) {
  fullscreen.hidden = false
  fullscreen.onclick = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await document.documentElement.requestFullscreen()
    } catch { report('当前设备未允许全屏。') }
  }
  document.onfullscreenchange = () => {
    pressed(fullscreen, !!document.fullscreenElement)
    fullscreen.setAttribute('aria-label', document.fullscreenElement ? '退出全屏' : '全屏')
  }
}
play.onclick = togglePlayback
tour.onclick = toggleTour
compare.onclick = toggleCompare
split.oninput = setSplit
stage.onpointerdown = event => {
  touch = null
  if (anchor !== null || !movie.hidden || !event.isPrimary) return
  touch = [event.clientX, event.clientY]
  stage.setPointerCapture(event.pointerId)
}
stage.onpointercancel = () => { touch = null }
stage.onpointerup = event => {
  if (!touch || !event.isPrimary) return
  const dx = event.clientX - touch[0], dy = event.clientY - touch[1]
  touch = null
  if (Math.abs(dx) > 42 && Math.abs(dx) > 1.4 * Math.abs(dy)) showView(current + (dx < 0 ? 1 : -1))
}
document.onkeydown = event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.defaultPrevented) return
  const key = event.key
  if (key === 'Escape') { anchor = null; showView(current); return }
  if (event.target instanceof HTMLInputElement) return
  if (key === 'ArrowLeft' || key === 'ArrowRight') showView(current + (key === 'ArrowRight' ? 1 : -1))
  else if (/^[1-9]$/.test(key) && Number(key) <= views.length) buttons[Number(key) - 1].click()
  else if (key === ' ' && !(event.target instanceof HTMLButtonElement)) {
    if (play.hidden || timer !== null) toggleTour()
    else togglePlayback()
  } else if (key.toLowerCase() === 'c') toggleCompare()
  else if (key.toLowerCase() === 'p') toggleTour()
  else if (key.toLowerCase() === 'v' && !play.hidden) togglePlayback()
  else return
  event.preventDefault()
}
document.onvisibilitychange = () => {
  if (document.hidden) { stopTour(); movie.pause() }
}
showView(0)
"""

DATA_OPEN = b'<script type="application/json" id="work">'
DATA_CLOSE = b"</script>"


def _icon(path: str) -> str:
    return f'<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="{path}"/></svg>'


def _hash(text: str) -> str:
    return "'sha256-" + b64encode(sha256(text.encode()).digest()).decode() + "'"


def page(title: str, payload: bytes, *, roam: bool = False, band: bool = False) -> bytes:
    """固定可信脚本按哈希授权，用户信息只作为转义后的纯文本和惰性数据嵌入。"""
    safe = escape(title)
    play = _icon("M7 4.5 20 12 7 19.5Z")
    pause = _icon("M7 5h3v14H7zM14 5h3v14h-3z")
    symbol = _icon("M2 8.5 12 3l10 5.5L12 14zM2 13l10 5.5L22 13M2 17.5 12 23l10-5.5")
    compare = _icon("M12 2v20M9 5H3v14h6M15 5h6v14h-6M6 9v6")
    fit = _icon("M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6")
    split = _icon("M8 7l-5 5 5 5m8-10 5 5-5 5")
    muted = _icon("M11 4 5 9H2v6h3l6 5zM16 9l6 6m0-6-6 6")
    audible = _icon("M11 4 5 9H2v6h3l6 5zM15 8a6 6 0 0 1 0 8M18 5a10 10 0 0 1 0 14")
    style = _STYLE + (WALK_STYLE if roam else "")
    script = _SCRIPT + (WALK_SCRIPT if roam else "")
    # 旧机位包按字节验真。没有环带时维持原有固定脚本、CSP 摘要和候选 ZIP 不变。
    if roam and not band:
        script = script.replace(BAND_MASK, "", 1)
    canvas = controls = guide = ""
    if roam:
        compass = _icon("M12 2a10 10 0 1 1 0 20 10 10 0 1 1 0-20zm4 6-2.3 5.7L8 16l2.3-5.7L16 8z")
        home = _icon("M3 10a9 9 0 1 1 1 7M3 4v6h6")
        canvas = (
            '<canvas id="world" aria-label="自由漫游视图" aria-describedby="guide" hidden></canvas>'
        )
        controls = (
            f'<button id="roam" type="button" title="自由漫游 (F)" aria-label="自由漫游" hidden>{compass}<span>自由漫游</span></button>'
            f'<button id="reset" class="icon" type="button" title="复位 (R)" aria-label="复位" hidden>{home}</button>'
        )
        guide = '<div id="guide" hidden></div>'
    head = f"""<!doctype html>
<html lang="zh-Hans"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; media-src data:; style-src {_hash(style)}; script-src {_hash(script)}; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer"><title>{safe}</title>
<style>{style}</style></head>
<body><main aria-label="{safe}">
<div id="stage">
<img id="still" alt="" draggable="false">
<img id="overlay" alt="" draggable="false" hidden>
<video id="movie" aria-label="短片" muted loop playsinline preload="metadata" hidden></video>
<input type="range" id="split" min="1" max="99" value="50" aria-label="拖动对照分界线" hidden>
<div id="divider" hidden><span>{split}</span></div>{canvas}
</div>
<div class="veil"></div>
<header><h1>{symbol}<span>{safe}</span></h1>
<div class="controls">
{controls}<button type="button" id="compare" title="对照两个机位 (C)">{compare}<span>对照</span></button>
<button type="button" class="icon" id="fullscreen" aria-label="全屏" hidden>{fit}</button>
</div></header>
<footer>
<div class="caption" aria-live="polite" aria-atomic="true"><div id="counter"></div><p id="name"></p>{guide}</div>
<button type="button" id="tour" title="自动巡游 (P)">
<i id="tourPlay">{play}</i><i id="tourPause" hidden>{pause}</i><span>自动巡游</span></button>
<nav id="views" aria-label="选择机位" title="用左右方向键切换机位"></nav>
<div class="controls">
<button type="button" id="sound" aria-label="开启声音" class="icon" hidden>
<i id="muted">{muted}</i><i id="audible" hidden>{audible}</i></button>
<button type="button" id="play" title="播放或暂停短片 (V)" hidden>
<i id="clipPlay">{play}</i><i id="clipPause" hidden>{pause}</i><span>播放短片</span></button>
</div>
<input id="seek" type="range" min="0" max="1000" value="0" aria-label="短片进度" hidden>
</footer>
<div id="status" role="status"></div>
<noscript>请使用支持本地脚本的浏览器打开此交互作品。</noscript>
</main>
"""
    tail = f"\n<script>{script}</script></body></html>\n"
    return b"".join((head.encode(), DATA_OPEN, payload, DATA_CLOSE, tail.encode()))
