"""自由观察的离线控制器，所有键、触点、渲染循环在退出或隐藏后释放。"""

from toolkits.studio_chat.interaction_motion import MOTION
from toolkits.studio_chat.interaction_raster import RASTER

WALK_STYLE = """
#stage.roaming{touch-action:none}
#world{position:absolute;inset:0;width:100%;height:100%;cursor:grab;touch-action:none}
#world:active{cursor:grabbing}
#roam{border-radius:24px}
#guide{font-size:13px;padding:6px 0 0;color:#d3e6eb;text-shadow:0 2px 4px #081320}
@media(max-width:600px){
 #roam,#compare{font-size:0;gap:0;width:44px;padding:0}
 #guide{font-size:12px}
 header .controls{gap:6px}
}
@media(max-height:500px){#guide{display:none}}
"""

WALK_SCRIPT = (
    """
{
"""
    + MOTION
    + RASTER
    + """
const world=by('world'),roam=by('roam'),reset=by('reset'),guide=by('guide')
const data=work.world, scene=data.source, start=scene.camera
const aim=delta(start.target,start.eye), length=Math.hypot(...aim)
const keys=new Set(), pointers=new Map()
const dynamic=!!(data.motions.length || scene.effects?.water?.wave || scene.effects?.hologram.length
  || scene.effects?.particles.some(p=>p.velocity.some(Boolean)))
const auto=dynamic && !matchMedia('(prefers-reduced-motion: reduce)').matches
let raster=null,eye,yaw,pitch,handle=0,last=0,activeAt=0,dirty=false,elapsed=0
let samples=170000,settled=false,lag=0,freeze=false,detail=true
function basis() {
  const c=Math.cos(pitch)
  const forward=[Math.sin(yaw)*c,Math.sin(pitch),-Math.cos(yaw)*c]
  const right=[Math.cos(yaw),0,Math.sin(yaw)]
  return {eye,right,forward,up:cross(right,forward),near:Math.max(1e-5,length*.001)}
}
function translate(side,height,ahead) {
  const b=basis()
  eye=eye.map((v,i)=>clamp(v+length*(side*b.right[i]+height*b.up[i]+ahead*b.forward[i]),-1e8,1e8))
}
function turn(x,y) {
  yaw+=x
  pitch=clamp(pitch+y,-Math.PI*.49999,Math.PI*.49999)
}
function queue() {
  if (!handle && !world.hidden && !document.hidden) handle=requestAnimationFrame(drawFrame)
}
function wake() {
  activeAt=performance.now()
  detail=true
  settled=false
  dirty=true
  queue()
}
function home() {
  freeze=false
  eye=start.eye.slice()
  yaw=Math.atan2(aim[0],-aim[2])
  pitch=Math.asin(clamp(aim[1]/length,-1,1))
  elapsed=0
  last=0
  wake()
}
function pause() {
  keys.clear()
  pointers.clear()
  cancelAnimationFrame(handle)
  handle=last=0
}
function leave() {
  if (world.hidden) return
  pause()
  stage.classList.remove('roaming')
  world.hidden=reset.hidden=guide.hidden=true
  pressed(roam,false)
  label(roam,'自由漫游')
}
const viewMode=showView
showView=(i,automatic=false)=>{leave();viewMode(i,automatic)}
function drawFrame(now) {
  handle=0
  if (world.hidden || document.hidden) return
  const dt=last?clamp((now-last)/1000,0,.12):0
  if (last && dt<.022 && !dirty) {queue();return}
  last=now
  if (keys.size) {
    const amount=k=>Number(keys.has(k))*dt*(keys.has('shift')?1:.36)
    turn((amount('arrowright')-amount('arrowleft'))*3,(amount('arrowup')-amount('arrowdown'))*3)
    translate(amount('d')-amount('a'),amount('e')-amount('q'),amount('w')-amount('s'))
    activeAt=now
    dirty=true
  }
  // 静态场景停止重绘，动态作品在无人交互后暂停；隐藏标签页不补算后台时间。
  const animate=auto && !freeze && now-activeAt<90000
  // 区分相机移动与物体运动，停下观察时即使动画仍在继续也要恢复采样密度。
  const refine=detail && !keys.size && !pointers.size && now-activeAt>280
  if (dirty || animate || (refine && !settled)) {
    if (animate) elapsed+=dt
    const t=Math.min(3600,scene.time+elapsed)
    const w=world.clientWidth||1,h=world.clientHeight||1
    const pixels=refine?(animate?Math.max(240000,samples):760000):samples
    const ratio=Math.min(devicePixelRatio||1,Math.sqrt(pixels/(w*h)),1200/w,960/h)
    const begin=performance.now()
    try {
      raster??=makeRaster(world,data)
      raster(basis(),t,Math.max(1,Math.round(w*ratio)),Math.max(1,Math.round(h*ratio)))
    } catch (error) {
      if (error.message==='travel') {
        showView(current)
        report('已到场景运动边界，可重新进入漫游。')
        return
      }
      if (error.message==='overdraw' && (samples>54000 || refine)) {
        detail=false
        samples=54000
        dirty=true;queue();return
      }
      showView(current)
      report('这个视角超出实时绘制预算，请从机位重新进入。')
      return
    }
    const cost=performance.now()-begin
    if (!refine) {
      lag=lag*.65+cost*.35
      if (lag>51 && samples>54000) {samples=Math.max(54000,Math.floor(samples*.72));lag=28}
      else if (lag<17 && samples<290000 && elapsed>.4) {samples=Math.min(290000,Math.floor(samples*1.12));lag=28}
    }
    world.dataset.pose=JSON.stringify([...eye,yaw,pitch])
    world.dataset.detail=String(refine)
    world.dataset.time=String(t)
    world.dataset.triangles=String(data.triangles)
    settled=refine || !detail
    dirty=false
  }
  if (keys.size || animate || !settled) queue()
}
function toggle() {
  if (!world.hidden) {showView(current);return}
  anchor=null
  showView(current)
  stage.classList.add('roaming')
  world.hidden=reset.hidden=guide.hidden=false
  pressed(roam,true)
  label(roam,'退出漫游')
  by('counter').textContent='3D'
  by('name').textContent='自由漫游'
  guide.textContent=matchMedia('(pointer:coarse)').matches?
    '单指转向 · 双指平移和缩放':'拖动转向 · 滚轮进退 · WASD 移动 · Q/E 升降'+(auto?' · P 定格 / 继续':'')
  buttons.forEach(btn=>pressed(btn,false))
  home()
}
roam.onclick=toggle
reset.onclick=home
roam.hidden=false
pressed(roam,false)
const oldKey=document.onkeydown
document.onkeydown=e=>{
  if (e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented) return
  const k=e.key.toLowerCase()
  if (k==='f') {if (!e.repeat) toggle();e.preventDefault();return}
  if (!world.hidden && k==='r') {home();e.preventDefault();return}
  if (!world.hidden && k==='p' && auto) {
    if (!e.repeat) {freeze=!freeze;wake();report(freeze?'已定格，可移动观察细节。':'已继续播放。')}
    e.preventDefault();return
  }
  if (!world.hidden && ['a','w','s','d','q','e','arrowup','arrowdown','arrowleft','arrowright','shift'].includes(k)) {
    keys.add(k)
    wake()
    e.preventDefault()
    return
  }
  oldKey(e)
}
document.addEventListener('keyup',e=>keys.delete(e.key.toLowerCase()))
window.addEventListener('blur',()=>{keys.clear();pointers.clear()})
window.addEventListener('resize',()=>{if (!world.hidden) wake()})
document.addEventListener('visibilitychange',()=>{
  if (document.hidden) pause()
  else if (!world.hidden) wake()
})
world.onwheel=e=>{
  e.preventDefault()
  translate(0,0,clamp(-e.deltaY*(e.deltaMode===0 ? .001:.03),-.3,.3))
  wake()
}
world.onpointerdown=e=>{
  e.stopPropagation()
  if (pointers.size>=2) return
  world.setPointerCapture(e.pointerId)
  pointers.set(e.pointerId,[e.clientX,e.clientY])
  wake()
}
world.onpointermove=e=>{
  const old=pointers.get(e.pointerId)
  if (!old) return
  const dx=e.clientX-old[0],dy=e.clientY-old[1],side=Math.max(100,Math.min(world.clientWidth,world.clientHeight))
  if (pointers.size===2) {
    const other=Array.from(pointers.entries()).find(([id])=>id!==e.pointerId)[1]
    const d=Math.hypot(other[0]-e.clientX,other[1]-e.clientY)-Math.hypot(other[0]-old[0],other[1]-old[1])
    translate(-dx/(2*side),dy/(2*side),d/side)
  } else turn(-dx*1.65/side,dy*1.65/side)
  pointers.set(e.pointerId,[e.clientX,e.clientY])
  wake()
}
world.onpointerup=world.onpointercancel=world.onlostpointercapture=e=>{
  e.stopPropagation()
  pointers.delete(e.pointerId)
}
}
"""
)
