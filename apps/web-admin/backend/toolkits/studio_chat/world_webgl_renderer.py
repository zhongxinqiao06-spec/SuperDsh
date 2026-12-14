"""固定绘制循环。重用静止网格，在同一时刻更新骨架、阴影、倒影、可见面与粒子。"""

RENDERER = """
const decode=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0)).buffer
const source=new Float32Array(decode(world.vertices)),indices=new Uint32Array(decode(world.indices))
const move=animator(world,source)
const cleaners=[]
function own(value,remove) {
  if(!value)throw Error('无法分配绘图资源')
  cleaners.push(()=>remove.call(gl,value))
  return value
}
function shader(type,source) {
  const s=gl.createShader(type)
  gl.shaderSource(s,source); gl.compileShader(s)
  if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s))
  return s
}
function program(v,f) {
  const p=own(gl.createProgram(),gl.deleteProgram)
  for(const s of [shader(gl.VERTEX_SHADER,v),shader(gl.FRAGMENT_SHADER,f)]){
    gl.attachShader(p,s);gl.deleteShader(s)
  }
  gl.linkProgram(p)
  if(!gl.getProgramParameter(p,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(p))
  return p
}
const surface=program(vertex,surfaceFS),horizon=program(screen,horizonFS)
const shadow=program(vertex,common+'void main(){result=vec4(1.);}')
const points=program(pointVS,pointFS),post=program(screen,finalFS)
const locations=new WeakMap()
function uni(p,n) {
  if(!locations.has(p))locations.set(p,new Map())
  const cached=locations.get(p)
  if(!cached.has(n))cached.set(n,gl.getUniformLocation(p,n))
  return cached.get(n)
}
function bindTexture(p,name,slot,id) {
  gl.activeTexture(gl.TEXTURE0+slot);gl.bindTexture(gl.TEXTURE_2D,id)
  gl.uniform1i(uni(p,name),slot)
}
function buffer(data,kind=gl.ARRAY_BUFFER,usage=gl.STATIC_DRAW) {
  const b=own(gl.createBuffer(),gl.deleteBuffer)
  gl.bindBuffer(kind,b);gl.bufferData(kind,data,usage)
  return b
}
function attribute(i,n,s=0,o=0) {
  gl.enableVertexAttribArray(i);gl.vertexAttribPointer(i,n,gl.FLOAT,false,s*4,o*4)
}
function array() {
  const vao=own(gl.createVertexArray(),gl.deleteVertexArray)
  gl.bindVertexArray(vao);return vao
}
const mesh=array(),vbo=buffer(source,gl.ARRAY_BUFFER,gl.DYNAMIC_DRAW)
attribute(0,3,9,0);attribute(1,3,9,3);attribute(2,2,9,6);attribute(3,1,9,8)
buffer(indices,gl.ELEMENT_ARRAY_BUFFER)
const mats=new Map(scene.materials.map(m=>[m.id,m]))
const opaque=[],glass=[]
for(let a=0,b;a<indices.length;a=b){
  const id=source[indices[a]*9+8]
  for(b=a+3;b<indices.length && source[indices[b]*9+8]===id;b+=3){}
  const o=scene.objects[id],m=mats.get(o.material)
  // 对齐原始面序，只合并相邻且材质相同的不透明批次。文字朝向、透明排序仍按物件处理。
  const previous=opaque.at(-1)
  if(m.opacity===1&&m.surface?.kind!=='label'&&previous?.m===m&&previous.start+previous.count*4===a){
    previous.count+=b-a
  }else{
    const list=m.opacity<1?glass:opaque
    list.push({o,m,start:a*4,count:b-a})
  }
}
const clouds=(fx.particles||[]).map((field,i)=>{
  const vao=array()
  buffer(new Float32Array(decode(world.particleSamples[i])));attribute(0,4)
  return {field,vao}
})
gl.bindVertexArray(null)
const sun=unit(scene.light.direction),water=fx.water
const hdr=gl.getExtension('EXT_color_buffer_float')?gl.RGBA16F:gl.RGBA8
function target(depthOnly=false){
  const fbo=own(gl.createFramebuffer(),gl.deleteFramebuffer)
  const tex=own(gl.createTexture(),gl.deleteTexture)
  const z=depthOnly?null:own(gl.createRenderbuffer(),gl.deleteRenderbuffer)
  let width=0,height=0
  function begin(w,h){
    gl.bindFramebuffer(gl.FRAMEBUFFER,fbo)
    gl.viewport(0,0,w,h)
    if(w===width&&h===height)return
    width=w;height=h
    gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,tex)
    gl.texImage2D(gl.TEXTURE_2D,0,depthOnly?gl.DEPTH_COMPONENT24:hdr,w,h,0,
      depthOnly?gl.DEPTH_COMPONENT:gl.RGBA,depthOnly?gl.UNSIGNED_INT:hdr===gl.RGBA8?gl.UNSIGNED_BYTE:gl.HALF_FLOAT,null)
    for(const key of [gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T])gl.texParameteri(gl.TEXTURE_2D,key,gl.CLAMP_TO_EDGE)
    for(const key of [gl.TEXTURE_MIN_FILTER,gl.TEXTURE_MAG_FILTER])gl.texParameteri(gl.TEXTURE_2D,key,depthOnly?gl.NEAREST:gl.LINEAR)
    gl.framebufferTexture2D(gl.FRAMEBUFFER,depthOnly?gl.DEPTH_ATTACHMENT:gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,tex,0)
    if(depthOnly){
      gl.drawBuffers([gl.NONE]);gl.readBuffer(gl.NONE)
    }else{
      gl.bindRenderbuffer(gl.RENDERBUFFER,z)
      gl.renderbufferStorage(gl.RENDERBUFFER,gl.DEPTH_COMPONENT24,w,h)
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER,gl.DEPTH_ATTACHMENT,gl.RENDERBUFFER,z)
    }
    if(gl.checkFramebufferStatus(gl.FRAMEBUFFER)!==gl.FRAMEBUFFER_COMPLETE)throw Error('绘制缓冲区不完整')
    gl.bindTexture(gl.TEXTURE_2D,null)
  }
  return {tex,begin}
}
const depth=target(true),mirror=target(),color=target()
function matrix(rows) {
  return new Float32Array([0,1,2,3].flatMap(i=>rows.map(r=>r[i])))
}
function lightView(){
  const f=sun.map(x=>-x),x=unit(cross(f,Math.abs(f[1])>.96?[1,0,0]:[0,1,0])),y=cross(x,f)
  const row=axis=>{
    let lo=Infinity,hi=-Infinity
    for(let j=0;j<source.length;j+=9){
      const v=axis[0]*source[j]+axis[1]*source[j+1]+axis[2]*source[j+2]
      lo=Math.min(lo,v);hi=Math.max(hi,v)
    }
    const scale=1.8/Math.max(.01,hi-lo)
    return [...axis.map(v=>v*scale),-(lo+hi)*.5*scale]
  }
  return matrix([row(x),row(y),row(f),[0,0,0,1]])
}
const lightMat=lightView()
function viewOf(camera,reflect) {
  const {eye,right,up,forward,fov}=camera
  const flip=a=>reflect?[a[0],-a[1],a[2]]:a
  const e=reflect?[eye[0],2*water.level-eye[1],eye[2]]:eye
  const k=Math.tan(fov*radians*.5),aspect=canvas.width/canvas.height
  const near=Math.max(.002,camera.distance*.001),far=60000
  const row=(axis,v)=>{const n=flip(axis).map(x=>x*v);return [...n,-dot(n,e)]}
  const z=row(forward,(far+near)/(far-near))
  z[3]-=2*far*near/(far-near)
  return {eye:e,matrix:matrix([row(right,1/(k*aspect)),row(up,1/k),z,row(forward,1)]),
    ray:[...flip(right).map(x=>x*k*aspect),...flip(up).map(x=>x*k),...flip(forward)],
    focal:canvas.height/(2*k)}
}
function drawList(rows,p) {
  for(const entry of rows){
    if(p===surface)bindMaterial(p,entry.m,entry.o)
    gl.drawElements(gl.TRIANGLES,entry.count,gl.UNSIGNED_INT,entry.start)
  }
}
function pass(camera,t,reflect){
  const view=viewOf(camera,reflect)
  function use(p){
    gl.useProgram(p)
    gl.uniform3fv(uni(p,'uEye'),view.eye)
    gl.uniform1f(uni(p,'uTime'),t)
    gl.uniformMatrix4fv(uni(p,'uView'),false,view.matrix)
    gl.uniform1i(uni(p,'uMirror'),Number(reflect))
    gl.uniform1f(uni(p,'uSurfaceY'),water?.level||0)
  }
  function environment(wet){
    gl.bindVertexArray(null)
    use(horizon)
    bindLighting(horizon,reflect,world.sky)
    gl.uniformMatrix3fv(uni(horizon,'uRay'),false,view.ray)
    gl.uniform1i(uni(horizon,'uDrawWater'),Number(wet))
    gl.uniform1i(uni(horizon,'uClippedWater'),Number(!!water?.bounds))
    gl.uniform4fv(uni(horizon,'uBounds'),water?.bounds||[0,0,0,0])
    bindTexture(horizon,'uReflection',1,wet?mirror.tex:null)
    gl.drawArrays(gl.TRIANGLES,0,3)
  }
  function geometry(rows){
    gl.bindVertexArray(mesh);use(surface)
    gl.uniformMatrix4fv(uni(surface,'uLight'),false,lightMat)
    gl.uniform1i(uni(surface,'uShadows'),Number(scene.light.shadows))
    gl.uniform3fv(uni(surface,'uSun'),sun)
    bindTexture(surface,'uShadowMap',2,depth.tex)
    bindLighting(surface,reflect,world.sky)
    drawList(rows,surface)
  }
  gl.depthMask(true)
  gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT)
  gl.disable(gl.DEPTH_TEST);gl.disable(gl.BLEND)
  environment(false)
  gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LESS)
  geometry(opaque)
  if(water&&!reflect)environment(true)
  gl.depthMask(false)
  gl.enable(gl.BLEND)
  gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA)
  if(glass.length){
    const range=a=>Math.hypot(...delta(a.o.position,view.eye))
    geometry(glass.sort((a,b)=>range(b)-range(a)))
  }
  if(clouds.length){
    gl.blendFunc(gl.ONE,gl.ONE)
    use(points)
    gl.uniform1f(uni(points,'density'),fx.fog?.density||0)
    for(const {field,vao} of clouds){
      gl.bindVertexArray(vao)
      const v=field.velocity.reduce((a,b)=>Math.abs(a)>=Math.abs(b)?a:b)
      const size=Math.hypot(...field.size.slice(0,2))*(field.kind==='ribbon'?1:2.2)
      gl.uniform1f(uni(points,'speed'),v/Math.max(size,1e-6))
      gl.uniform3fv(uni(points,'center'),field.center)
      gl.uniform3fv(uni(points,'velocity'),field.velocity)
      gl.uniform3fv(uni(points,'extent'),field.size)
      gl.uniform3fv(uni(points,'tint'),rgb(field.color).map(c=>c**2.2*field.intensity))
      gl.uniform1i(uni(points,'kind'),['mist','ribbon','halo'].indexOf(field.kind))
      gl.uniform1f(uni(points,'diameter'),field.radius*view.focal*(reflect?1:2))
      gl.drawArrays(gl.POINTS,0,field.count)
    }
  }
  gl.disable(gl.BLEND);gl.depthMask(true)
  gl.bindVertexArray(null)
}
let shadowReady=false
function paint(camera,t,motionTime=t){
  if(world.motions.length){
    gl.bindBuffer(gl.ARRAY_BUFFER,vbo)
    gl.bufferSubData(gl.ARRAY_BUFFER,0,move(motionTime))
  }
  if(!shadowReady || (scene.light.shadows&&world.motions.length)){
    const d=scene.light.shadows?1536:1
    depth.begin(d,d)
    gl.enable(gl.DEPTH_TEST)
    gl.clear(gl.DEPTH_BUFFER_BIT)
    if(scene.light.shadows){
      gl.useProgram(shadow)
      gl.uniformMatrix4fv(uni(shadow,'uView'),false,lightMat)
      gl.bindVertexArray(mesh)
      drawList(opaque,shadow)
      gl.bindVertexArray(null)
    }
    shadowReady=true
  }
  const w=canvas.width,h=canvas.height
  if(water){
    mirror.begin(Math.ceil(w/2),Math.ceil(h/2))
    pass(camera,t,true)
  }
  color.begin(w,h)
  pass(camera,t,false)
  gl.bindFramebuffer(gl.FRAMEBUFFER,null)
  gl.disable(gl.DEPTH_TEST);gl.useProgram(post)
  bindMip(color.tex)
  gl.uniform1i(uni(post,'uScene'),0)
  gl.uniform1f(uni(post,'uBloom'),fx.bloom||0)
  gl.uniform1i(uni(post,'uGraded'),Number(!!fx.grade))
  if(fx.grade){
    const values=fx.grade[0].flatMap((_,i)=>fx.grade.map(channel=>channel[i]/255))
    gl.uniform3fv(uni(post,'uGrade[0]'),values)
  }
  gl.drawArrays(gl.TRIANGLES,0,3)
}
function bindMip(tex){
  gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,tex)
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR)
  gl.generateMipmap(gl.TEXTURE_2D)
}
function dispose(){
  releaseMaterials()
  for(const remove of cleaners.splice(0).reverse())remove()
}
"""
