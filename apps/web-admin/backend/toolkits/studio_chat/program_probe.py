"""临时 Chromium 的黑盒操作与逐帧证据。与平台浏览器、网络、用户资料完全分开。"""

import os
import re
import shutil
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import Error, sync_playwright

from app.infrastructure.errors import DomainError
from toolkits.studio_chat import program_geometry

# 用同一组视口坐标核对画布文字与 DOM 文本，截断工作量，回执不复制页面文字。
_TEXT = """(() => {
  const labels=new WeakMap(),proto=CanvasRenderingContext2D.prototype
  const clear=proto.clearRect,paint=proto.fillText
  proto.clearRect=function(...args){
    labels.delete(this.canvas)
    return clear.apply(this,args)
  }
  proto.fillText=function(...args){
    const value=paint.apply(this,args), c=this.canvas
    if(!c.isConnected||this.globalAlpha<.25)return value
    let list=labels.get(c)
    if(!list)labels.set(c,list=[])
    if(list.length>=80||typeof args[0]!=='string')return value
    const [,x,y]=args,t=this.getTransform(),m=this.measureText(args[0])
    if(t.b||t.c||typeof x!=='number'||typeof y!=='number')return value
    list.push([(x-m.actualBoundingBoxLeft)*t.a+t.e,(y-m.actualBoundingBoxAscent)*t.d+t.f,
               (x+m.actualBoundingBoxRight)*t.a+t.e,(y+m.actualBoundingBoxDescent)*t.d+t.f])
    return value
  }
  function overlaps(){
    const boxes=[],hits=new Set(),range=document.createRange()
    function add(el,x,y,u,v){
      const w=u-x,h=v-y
      if(w<3||h<5||u<0||v<0||x>innerWidth||y>innerHeight||boxes.length>=180)return
      const tag=/^[A-Za-z][A-Za-z0-9_-]{0,24}$/.test(el.id)?el.id:el.tagName
      for(const [a,b,c,d,name] of boxes){
        const dw=Math.min(c,u)-Math.max(a,x),dh=Math.min(d,v)-Math.max(b,y)
        if(dw>0&&dh>0&&dw*dh>.23*Math.min(w*h,(c-a)*(d-b))&&hits.size<5)
          hits.add(name+' / '+tag)
      }
      boxes.push([x,y,u,v,tag])
    }
    const tree=document.createTreeWalker(document.body,NodeFilter.SHOW_ELEMENT|NodeFilter.SHOW_TEXT)
    for(let i=0,node;i<600&&(node=tree.nextNode());i++){
      if(labels.has(node)&&node.checkVisibility({opacityProperty:true,visibilityProperty:true})){
        const r=node.getBoundingClientRect(),sx=r.width/node.width,sy=r.height/node.height
        for(const [x,y,u,v] of labels.get(node))add(node,r.x+sx*x,r.y+sy*y,r.x+sx*u,r.y+sy*v)
      }else if(node.nodeType===3&&node.length<100&&node.nodeValue.trim()){
        const el=node.parentElement
        if(!el||!el.checkVisibility({opacityProperty:true,visibilityProperty:true}))continue
        range.selectNodeContents(node)
        const r=range.getBoundingClientRect()
        add(el,r.x,r.y,r.right,r.bottom)
      }
    }
    return Array.from(hits)
  }
  Object.defineProperty(window,'__studioText',{value:overlaps})
})()
"""

_INIT = (
    _TEXT
    + """;(() => {
  let frames=0,calls=0,triangles=0,last=0,previous=0,gpu=false,issues=[],compileFailure='';
  const controls = new Set(), errorsAt=[]
  addEventListener('error',e=>{
    if(e.isTrusted&&e.lineno>0&&errorsAt.length<4) errorsAt.push({line:e.lineno,column:e.colno})
  },true)
  for(const name of ['keydown','pointerdown'])addEventListener(name,e=>{if(e.isTrusted)controls.add(e.code||name)},true)
  function tick(){frames++;if(calls)last=calls;if(triangles)previous=triangles;calls=triangles=0;requestAnimationFrame(tick)}
  requestAnimationFrame(tick)
  for(const kind of [WebGLRenderingContext,WebGL2RenderingContext]){
    const p=kind.prototype
    for(const name of ['drawArrays','drawElements','drawArraysInstanced','drawElementsInstanced']){
      const fn=p[name]; if(!fn)continue
      p[name]=function(...a){gpu=true;calls++;if(a[0]===4)triangles+=(name.startsWith('drawArrays')?a[2]:a[1])*(name.endsWith('Instanced')?a.at(-1):1)/3;return fn.apply(this,a)}
    }
    const link=p.linkProgram,parameter=p.getShaderParameter
    const clean=v=>String(v||'').replace(/[^A-Za-z0-9 _=+.,:()'-]/g,' ').slice(0,180)
    function diagnostic(gl,shader){
      const stage=parameter.call(gl,shader,gl.SHADER_TYPE)===gl.VERTEX_SHADER?'vertex':'fragment'
      const log=(gl.getShaderInfoLog(shader)||'').slice(0,1800)
      const lines=(gl.getShaderSource(shader)||'').split('\\n')
      const faults=new Map()
      for(const m of log.matchAll(/ERROR: *\\d+:(\\d+):([^\\n]*)/g)){
        const line=Number(m[1]),src=lines[line-1]
        if(faults.has(line)||!src)continue
        faults.set(line,line+': '+clean(m[2]).slice(0,74)+' | '+clean(src).trim().slice(0,96))
        if(faults.size===3)break
      }
      return stage+': '+(faults.size?[...faults.values()].join(' / '):clean(log))
    }
    // 原生 WebGL 可能在链接前直接退出。只记录页面主动检查到的失败，
    // 有实际绘制时不把特性探测或成功回退的着色器当作阻断问题。
    p.getShaderParameter=function(shader,name){
      const value=parameter.call(this,shader,name)
      if(!gpu&&!compileFailure&&name===this.COMPILE_STATUS&&value===false){
        compileFailure=diagnostic(this,shader)
      }
      return value
    }
    p.linkProgram=function(o){
      link.call(this,o)
      if(this.getProgramParameter(o,this.LINK_STATUS)||issues.length>=6)return
      issues.push('shader_link')
      for(const shader of this.getAttachedShaders(o)||[]){
        if(!parameter.call(this,shader,this.COMPILE_STATUS))issues.push(diagnostic(this,shader))
      }
      if(issues.length===1)issues.push('link: '+clean(this.getProgramInfoLog(o)))
    }
  }
  addEventListener('securitypolicyviolation',e=>issues.push('blocked_'+e.violatedDirective))
  addEventListener('webglcontextlost',()=>issues.push('context_lost'),true)
  Object.defineProperty(window,'__studioCheck',{value:(measure=false)=> {
    const state={}, input=window.studioState||{}
    for(const k of Object.keys(input).slice(0,24)){
      const v=input[k]
      if(!/^[a-zA-Z][a-zA-Z0-9_]{0,31}$/.test(k))continue
      if(typeof v==='boolean'||Number.isFinite(v))state[k]=v
      else if(typeof v==='string'&&v.length<50)state[k]=v
    }
    const inputEvents=Array.from(controls).slice(0,6)
    controls.clear()
    const overlap=measure&&document.body&&Element.prototype.checkVisibility?window.__studioText():[]
    const errors=!gpu&&compileFailure?[...issues,compileFailure]:issues
    return {frames,draws:last,triangles:Math.round(previous),gpu,state,inputEvents,issues:errors.slice(0,6),errorsAt,overlap}
  }})
})()"""
)


def _chrome() -> str:
    for choice in ("chromium", "chromium-browser", "google-chrome", "chrome", "msedge"):
        if path := shutil.which(choice):
            return path
    for var, suffix in (
        ("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
        ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
    ):
        if var in os.environ and (p := Path(os.environ[var]) / suffix).is_file():
            return str(p)
    raise DomainError(503, "缺少可用的沙箱浏览器，请安装 Chromium 后重新实测。")


def _visual(data: bytes, previous: bytes | None) -> dict[str, Any]:
    with Image.open(BytesIO(data)) as pic:
        sample = pic.convert("RGB").resize((120, 68))
    light = sample.convert("L")
    stats = ImageStat.Stat(light)
    delta = 0.0
    if previous:
        with Image.open(BytesIO(previous)) as before:
            diff = ImageChops.difference(sample, before.convert("RGB").resize(sample.size))
        delta = round(sum(ImageStat.Stat(diff).mean) / 3, 2)
    focus = light.crop((42, 23, 78, 57))
    histogram = focus.histogram()
    # 全图均值会掩盖局部过曝。分区比较的是像素分布，不推断物体类别或光源方向。
    top = sample.crop((0, 0, 120, 20))
    clipping = max(sum(channel.histogram()[249:]) for channel in top.split())
    sides = [ImageStat.Stat(light.crop((x, 23, x + 32, 48))) for x in (0, 88)]
    return {
        "luma": round(stats.mean[0], 1),
        "contrast": round(stats.stddev[0], 1),
        "delta": delta,
        "topClippedPct": round(100 * clipping / 2400, 1),
        "sideLuma": [round(side.mean[0]) for side in sides],
        "sideContrast": [round(side.stddev[0], 1) for side in sides],
        "focusLuma": round(ImageStat.Stat(focus).mean[0]),
        "focusContrast": round(ImageStat.Stat(focus).stddev[0], 1),
        "focusWhitePct": round(100 * sum(histogram[235:]) / sum(histogram), 1),
        "focusBlackPct": round(100 * sum(histogram[:14]) / sum(histogram), 1),
        "bands": [
            round(ImageStat.Stat(light.crop((0, a, 120, b))).mean[0])
            for a, b in [(0, 20), (20, 48), (48, 68)]
        ],
    }


def probe(
    data: bytes, steps: list[dict[str, Any]], width: int, height: int
) -> tuple[dict[str, Any], list[bytes]]:
    """独立无凭据上下文，所有网络请求在浏览器层阻断。输入后采集真实像素与模型声明的状态，分列证据。"""
    errors: list[str] = []
    frames: list[bytes] = []
    samples: list[dict[str, Any]] = []
    result: dict[str, Any] = {"issues": errors, "samples": samples, "browserTested": False}
    # 子文档中第二个脚本从严格模式起算。只暴露业务行列，不回传浏览器栈和文件路径。
    prefix, marker, _ = data.partition(b"&lt;/script&gt;\n&lt;script&gt;\n")
    offset = prefix.count(b"\n") + marker.count(b"\n")
    phase = "launch"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=_chrome(),
                headless=True,
                chromium_sandbox=True,
                args=[
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                    # 软件 WebGL 仍在 SwiftShader 上执行。避免合成器延迟一帧，
                    # 导致截图保留上个机位而几何与键盘状态已更新。
                    "--disable-gpu-compositing",
                    "--disable-renderer-backgrounding",
                    "--disable-background-timer-throttling",
                    "--disable-background-networking",
                    "--disable-extensions",
                    "--no-first-run",
                ],
                timeout=9000,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k.upper()
                    in {
                        "SYSTEMROOT",
                        "WINDIR",
                        "TMP",
                        "TEMP",
                        "PATH",
                        "LANG",
                        "LD_LIBRARY_PATH",
                        "TMPDIR",
                    }
                },
            )
            try:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    offline=True,
                    service_workers="block",
                    accept_downloads=False,
                    permissions=[],
                )
                context.set_default_timeout(7500)
                # 使用本地拦截的固定虚拟来源，避免 about:blank 跨站子框架在 Chromium 崩溃。
                url = "https://studio.invalid/"
                context.route("**/*", lambda route: route.abort())
                context.route(
                    url,
                    lambda route: route.fulfill(
                        status=200, content_type="text/html; charset=utf-8", body=data
                    ),
                    times=1,
                )
                context.add_init_script(script=_INIT + "\n" + program_geometry.SCRIPT)
                page = context.new_page()

                def page_error(error: Error) -> None:
                    if len(errors) < 10:
                        detail = str(error.name or "Error") + " " + error.message[:135]
                        errors.append(re.sub(r"[^a-zA-Z0-9 _.$:()-]", "?", detail))

                page.on("pageerror", page_error)
                compile_log: list[str] = []

                def console_error(message: Any) -> None:
                    if message.type != "error" or len(errors) >= 10:
                        return
                    text = message.text[:240]
                    if "Shader Error" in text or "VALIDATE_STATUS" in text:
                        errors.append("shader_error")
                    elif not compile_log and re.match(r"^ERROR: *\d+:\d+:", text):
                        # 一些程序会在包装层安装前就开始编译。只在完全无绘制时
                        # 附带有限首行，避免探测性编译失败阻止成功回退的作品。
                        detail = re.sub(r"[^a-zA-Z0-9 _.$:()'-]", "?", text.splitlines()[0][:170])
                        compile_log.append("shader_log: " + detail)
                    elif text.startswith("THREE.BufferGeometry.computeBounding") and "NaN" in text:
                        # 无效包围体可能已使物体被裁剪，单靠有绘制调用无法发现。
                        if "geometry_nan_bounds" not in errors:
                            errors.append("geometry_nan_bounds")

                page.on("console", console_error)
                phase = "load"
                page.goto(url, wait_until="load", timeout=12500)
                child = page.frames[-1]
                if child == page.main_frame or child.url != "about:srcdoc":
                    errors.append("sandbox_unavailable")
                    return result, frames
                phase = "first_frame"
                page.locator("iframe").focus()
                child.wait_for_function(
                    "()=>window.__studioCheck && window.__studioCheck().frames>=3", timeout=12000
                )
                result["browserTested"] = True
                notes: list[str] = []
                result["observations"] = notes

                def measure_geometry(frame: int) -> None:
                    raw = child.evaluate(
                        """() => {
                          const v = JSON.stringify(window.__studioGeometry())
                          return v.length <= 1500000 ? v : ''
                        }"""
                    )
                    program_geometry.accumulate(result, raw, offset, frame)

                for index, step in enumerate([{}, *steps]):
                    phase = f"step_{index}"
                    # 释放后重新采集本次操作的基线，连续两次按住同一控制也能分别断言。
                    page.wait_for_timeout(140)
                    # 首次合成时 Chrome 偶尔把焦点退回外层。只对焦，不向页面注入事件。
                    if "key" in step and (
                        index == 1 or not child.evaluate("()=>document.hasFocus()")
                    ):
                        page.bring_to_front()
                        page.locator("iframe").evaluate("f=>{f.focus();f.contentWindow.focus()}")
                        child.wait_for_function("()=>document.hasFocus()", timeout=2000)
                    # 已收到真实绘制后先保留首帧几何。截图在软件渲染繁忙时可能独立超时。
                    if not step:
                        measure_geometry(index)
                    before = child.evaluate("()=>window.__studioCheck()")
                    keys = step["key"].split("+") if "key" in step else []
                    previous = frames[-1] if frames else None
                    if (
                        step
                        and index > 1
                        and steps[index - 2]["expect"] == step["expect"]
                        and before["state"].get(step["expect"])
                        != samples[-1]["state"].get(step["expect"])
                    ):
                        previous = page.screenshot(timeout=5500)
                    try:
                        if step and not errors:
                            if keys:
                                for key in keys:
                                    page.keyboard.down(key)
                            else:
                                page.mouse.click(step["x"], step["y"])
                            page.wait_for_timeout(step["ms"])
                        # 瞬态效果和证据须在松键之前同时保留。
                        snap = page.screenshot(timeout=8000)
                        stats = child.evaluate("()=>window.__studioCheck(true)")
                    finally:
                        for key in reversed(keys):
                            page.keyboard.up(key)
                    locations = stats.pop("errorsAt", [])
                    if locations and marker:
                        result["errorsAt"] = [
                            {"line": p["line"] - offset, "column": p["column"]}
                            for p in locations
                            if p["line"] > offset
                        ]
                    metric = _visual(snap, previous)
                    stats.update(metric)
                    errors.extend(stats.pop("issues"))
                    if metric["contrast"] < 4:
                        errors.append("blank_frame")
                    if not stats["gpu"] or not stats["draws"]:
                        errors.append("no_webgl_draw")
                        if not stats["gpu"]:
                            errors.extend(compile_log)
                    if metric["focusWhitePct"] > 12 or metric["focusBlackPct"] > 48:
                        notes.append(f"第{index}帧中下部过亮或过暗，检查光晕、曝光与遮挡")
                    if metric["focusContrast"] < 13:
                        notes.append(f"第{index}帧中下部几乎无层次，请检查主体是否被遮挡")
                    if metric["topClippedPct"] > 24:
                        notes.append(f"第{index}帧顶部大面积通道饱和，检查天空层次和叠加文字可读性")
                    if abs(metric["sideLuma"][0] - metric["sideLuma"][1]) > 55:
                        notes.append(f"第{index}帧中景左右亮度差较大，检查光束方向和侧边遮挡")
                    if max(metric["sideContrast"]) < 12:
                        notes.append(f"第{index}帧两侧中景层次偏少，检查环境轮廓、雾化或空白")
                    if stats.get("overlap"):
                        notes.append(f"第{index}帧疑似文字重叠，请核对 overlap 中的画布或 DOM 区域")
                    if samples and step:
                        if len(stats["inputEvents"]) < max(1, len(keys)):
                            errors.append("input_not_received")
                        expected = step["expect"]
                        stats["priorValue"] = before["state"].get(expected)
                        if (
                            expected not in before["state"]
                            or expected not in stats["state"]
                            or stats["state"][expected] == before["state"][expected]
                        ):
                            errors.append("unchanged:" + expected)
                        if metric["delta"] < 0.04 or stats["frames"] <= before["frames"]:
                            errors.append("no_frame_change")
                    samples.append(stats)
                    frames.append(snap)
                    # 按键释放后采集同一机位的空间状态，避免几何传输延长按键时长。
                    if step:
                        measure_geometry(index)
                    program_geometry.evaluate_geometry(result, final=False)
                    if errors:
                        break
            finally:
                browser.close()
    except Error as exc:
        errors.append("browser_timeout_or_unavailable:" + type(exc).__name__)
        result["browserPhase"] = phase
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError):
        errors.append("invalid_runtime_evidence")
    program_geometry.evaluate_geometry(result)
    if result.get("observations"):
        result["observations"] = list(dict.fromkeys(result["observations"]))
    result["issues"] = list(dict.fromkeys(errors))[:10]
    return result, frames
