"""本地三维查看器的机位、导航、显隐与资源释放。控件仅操作内嵌的已校验场景。"""

CONTROLS = """
const controls=document.querySelector('nav')
const keys=new Set(),tabs=[]
let selected=0,eye,yaw,pitch,fov,distance,last=0,elapsed=0,hid=0,drag=null
let stopped=matchMedia('(prefers-reduced-motion:reduce)').matches,dirty=true,disposed=false
const dynamic=!!(world.motions.length||water?.wave||fx.hologram?.length||clouds.length)
const travels=world.motions.some(m=>m.travel.some(v=>v!==0))
function basis(){
  const cp=Math.cos(pitch)
  const forward=[Math.sin(yaw)*cp,Math.sin(pitch),-Math.cos(yaw)*cp]
  const right=[Math.cos(yaw),0,Math.sin(yaw)]
  return {eye,forward,right,up:cross(right,forward),fov,distance}
}
function wake(){
  dirty=true
  if(!hid&&!document.hidden&&!disposed)hid=requestAnimationFrame(tick)
}
function jump(i){
  const view=cameras[i].camera
  selected=i
  eye=view.eye.slice()
  const a=delta(view.target,eye)
  distance=Math.hypot(...a)
  yaw=Math.atan2(a[0],-a[2])
  pitch=Math.asin(clamp(a[1]/distance,-1,1))
  fov=view.fov
  elapsed=last=0
  tabs.forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)))
  wake()
}
function action(label,callback){
  const b=document.createElement('button')
  b.textContent=label;b.onclick=callback
  controls.append(b)
  return b
}
cameras.forEach(({name},i)=>tabs.push(action(name,()=>jump(i))))
function pause(){
  stopped=!stopped
  play.textContent=stopped?'播放':'暂停'
  wake()
}
const play=action(stopped?'播放':'暂停',pause)
play.hidden=!dynamic
action('复位',()=>jump(selected))
function walk(side,rise,ahead){
  const {forward,right}=basis()
  eye=eye.map((v,i)=>clamp(v+distance*(right[i]*side+(i===1?rise:0)+forward[i]*ahead),-1e6,1e6))
  wake()
}
function turn(x,y){
  yaw+=x
  pitch=clamp(pitch+y,-1.568,1.568)
  wake()
}
function tick(now){
  hid=0
  if(disposed||document.hidden)return
  const dt=last?clamp((now-last)/1000,0,.135):0
  last=now
  if(keys.size){
    const step=k=>Number(keys.has(k))*dt*(keys.has('shift')?.75:.24)
    walk(step('d')-step('a'),step('e')-step('q'),step('w')-step('s'))
    turn((step('arrowright')-step('arrowleft'))*4,(step('arrowup')-step('arrowdown'))*4)
  }
  if(!stopped&&dynamic)elapsed+=dt
  if(dirty||(!stopped&&dynamic)){
    const ratio=Math.min(devicePixelRatio||1,Math.sqrt(1650000/Math.max(1,innerWidth*innerHeight)),1920/Math.max(1,innerWidth),1440/Math.max(1,innerHeight))
    const w=Math.max(1,Math.round(innerWidth*ratio)),h=Math.max(1,Math.round(innerHeight*ratio))
    if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h}
    const t=scene.time+elapsed
    try {
      // 无限定长的漫游中，平移动作在已审片的路径区间平滑往返，水面与粒子保持正向。
      const motionTime=travels?scene.time+(71/48)*(1-Math.cos(elapsed*Math.PI/3)):t
      paint(basis(),t,motionTime)
      canvas.dataset.motionTime=String(motionTime)
      if(gl.getError()!==gl.NO_ERROR)throw Error('WebGL 帧绘制中断')
    }catch(error){
      fail(error);finish();return
    }
    canvas.dataset.view=String(selected)
    canvas.dataset.time=String(t)
    canvas.dataset.pose=JSON.stringify([...eye,yaw,pitch])
    canvas.dataset.triangles=String(world.triangles)
    dirty=false
  }
  if((!stopped&&dynamic)||keys.size)if(!hid)hid=requestAnimationFrame(tick)
}
canvas.addEventListener('pointerdown',e=>{
  drag={x:e.clientX,y:e.clientY,id:e.pointerId}
  canvas.setPointerCapture(e.pointerId)
})
canvas.addEventListener('pointermove',e=>{
  if(!drag||drag.id!==e.pointerId)return
  turn((drag.x-e.clientX)*.004,(e.clientY-drag.y)*.004)
  drag.x=e.clientX;drag.y=e.clientY
})
canvas.addEventListener('lostpointercapture',()=>{drag=null})
canvas.addEventListener('wheel',e=>{
  e.preventDefault();walk(0,0,-clamp(e.deltaY*.0006,-.18,.18))
},{passive:false})
addEventListener('keydown',e=>{
  if(e.altKey||e.ctrlKey||e.metaKey)return
  const k=e.key.toLowerCase()
  if(['w','a','s','d','q','e','arrowup','arrowdown','arrowleft','arrowright','shift'].includes(k)){
    e.preventDefault();keys.add(k);wake()
  }else if(!e.repeat){
    if(k==='r')jump(selected)
    if(k==='p'&&dynamic)pause()
    if(k==='h')document.body.classList.toggle('clean')
    if(/^[1-9]$/.test(k)&&Number(k)<=tabs.length)jump(Number(k)-1)
  }
})
addEventListener('keyup',e=>keys.delete(e.key.toLowerCase()))
function idle(){
  keys.clear();drag=null;cancelAnimationFrame(hid);last=hid=0
}
function finish(){
  idle()
  if(!disposed){disposed=true;dispose()}
}
document.addEventListener('visibilitychange',()=>document.hidden?idle():wake())
addEventListener('blur',()=>{keys.clear();drag=null})
addEventListener('resize',wake)
// 内嵌预览由父页面管理全屏，下载后由独立页面接管，切换时保留相机。
const fullscreenButton=document.getElementById('fullscreen')
if(window.top===window && document.fullscreenEnabled && document.documentElement.requestFullscreen){
  fullscreenButton.hidden=false
  fullscreenButton.onclick=async()=>{
    try{
      if(document.fullscreenElement)await document.exitFullscreen()
      else await document.documentElement.requestFullscreen()
    }catch{
      fullscreenButton.textContent='无法全屏 · 重试'
    }
  }
  document.addEventListener('fullscreenchange',()=>{
    fullscreenButton.textContent=document.fullscreenElement?'退出全屏':'全屏查看'
    wake()
  })
}
addEventListener('pagehide',e=>e.persisted?idle():finish())
addEventListener('pageshow',wake)
canvas.addEventListener('webglcontextlost',()=>{fail(Error('WebGL 上下文不可用'));finish()})
jump(0)
"""
