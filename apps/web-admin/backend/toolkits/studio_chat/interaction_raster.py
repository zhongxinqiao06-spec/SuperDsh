"""Canvas 2D 软件光栅器。数据只来自经过审计的本地场景，运动期间自动降低采样密度。"""

from toolkits.studio_chat.interaction_layers import LAYERS
from toolkits.studio_chat.interaction_medium import MEDIUM

BAND_MASK = "    if (s.kind==='band') return v>=s.span[0] && v<=s.span[1]?1:0\n"

RASTER = (
    LAYERS
    + """
function makeRaster(canvas,data) {
  const scene=data.source, fx=scene.effects || {}, water=fx.water
  const ctx=canvas.getContext('2d',{alpha:false,willReadFrequently:true})
  const decode=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0)).buffer
  const indices=new Uint32Array(decode(data.indices))
  const source=new Float32Array(decode(data.vertices)), move=animator(data,source)
  const rgb=s=>[1,3,5].map(i=>parseInt(s.slice(i,i+2),16))
  const sky=rgb(scene.background), ground=rgb(scene.horizon), sun=unit(scene.light.direction)
  const tint=rgb(scene.light.color), fog=fx.fog, mist=fog && rgb(fog.color)
  const pool=water && rgb(water.color)
  const lights=(fx.pointLights || []).map(l=>({...l,rgb:rgb(l.color)}))
  function label(text,vertical) {
    const img=document.createElement('canvas')
    const w=img.width=vertical ? 36 : 36*text.length
    const h=img.height=vertical ? 36*text.length : 36
    const pen=img.getContext('2d')
    pen.font='bold 31px sans-serif'
    pen.textAlign='center'
    pen.textBaseline='middle'
    Array.from(text).forEach((ch,i)=>pen.fillText(ch,vertical?18:18+i*36,vertical?18+i*36:18))
    const alpha=pen.getImageData(0,0,w,h).data
    return (u,v) => alpha[(Math.floor((v-Math.floor(v))*h)*w+Math.floor((u-Math.floor(u))*w))*4+3]/255
  }
  const materials=new Map(scene.materials.map(m=>{
    const s=m.surface
    const masks=s?.kind==='label' ? [label(s.text,false),label(s.text,true)] : null
    return [m.id,{...m,rgb:rgb(m.color),ink:s && rgb(s.color),masks,holo:fx.hologram?.includes(m.id)}]
  }))
  const objects=scene.objects.map(o=>materials.get(o.material))
  // 不透明面先写深度，随后处理水面、透明材质和粒子。两次投影共用同一块透明缓存。
  const solid=[],glass=[]
  for(let j=0;j<indices.length;j+=3){
    const id=source[indices[j]*9+8]
    const batch=objects[id].opacity<1?glass:solid
    batch.push(j)
  }
  const lengths=new Float64Array(objects.length)
  const minima=new Float64Array(objects.length*3).fill(Infinity)
  const maxima=new Float64Array(objects.length*3).fill(-Infinity)
  for(let j=0;j<source.length;j+=9) {
    const id=source[j+8]
    if(!objects[id].holo) continue
    for(let k=0;k<3;k++){
      const index=3*id+k
      minima[index]=Math.min(minima[index],source[j+k])
      maxima[index]=Math.max(maxima[index],source[j+k])
      lengths[id]=Math.max(lengths[id],maxima[index]-minima[index])
    }
  }
  const glyphs=scene.objects.map((o,i)=>objects[i].masks?.[Number(o.scale[1]>o.scale[0])])
  const particles=(fx.particles || []).map((p,i)=>({
    ...p,rgb:rgb(p.color),values:new Float32Array(decode(data.particleSamples[i]))
  }))
  function mask(s,u,v,id) {
"""
    + BAND_MASK
    + """\
    if (s.kind==='gradient') {const t=clamp(v);return t*t*(3-2*t)}
    if (s.kind==='radial') {
      const t=Math.atan2(v,u)*s.repeat[0]/(2*Math.PI)
      return clamp(.5+(.5*s.fill-Math.abs(t-Math.floor(t)-.5))*28)
    }
    if (glyphs[id]) return (Math.abs(u-.5)>.48 || Math.abs(v-.5)>.488) ? .55 : glyphs[id](u,1-v)
    const x=u*s.repeat[0],y=v*s.repeat[1],ix=Math.floor(x),iy=Math.floor(y)
    const dx=Math.abs(x-ix-.5),dy=Math.abs(y-iy-.5)
    if (s.kind==='stripes') return dy<s.fill*.5?s.density:0
    let h=ix*7919+iy*104729+id*1009+s.seed*31
    h=Math.imul(h^(h>>>16),0x45d9f3b)
    const n=(Math.imul(h^(h>>>16),2654435761)&65535)/65536
    if (s.kind==='grain') return n*s.density
    const inside=s.kind==='dots'?dx*dx+dy*dy<s.fill*s.fill*.25:dx<s.fill*.5 && dy<s.fill*.44
    return inside && n<s.density ? .35+.65*n/s.density:0
  }
  let W,H,F,image,depth,reflection,view,time,budget,near,vertices,layers
  const projected=new Float64Array(source.length)
  function vertex(j) {
    const x=vertices[j]-view.eye[0],y=vertices[j+1]-view.eye[1],z=vertices[j+2]-view.eye[2]
    const a=view.right,b=view.up,c=view.forward
    projected[j]=x*a[0]+y*a[1]+z*a[2]
    projected[j+1]=x*b[0]+y*b[1]+z*b[2]
    projected[j+2]=x*c[0]+y*c[1]+z*c[2]
    for (let k=3;k<9;k++) projected[j+k]=vertices[j+k]
  }
  // 近裁面处生成真实截点，保留法向和纹理属性，避免进入物体时整面突然消失。
  function clipped(a,b,c,buffer) {
    const points=[]
    let prev=c
    for (const j of [a,b,c]) {
      const x=projected[prev+2],y=projected[j+2]
      if ((x<near)!==(y<near)) {
        const t=(near-x)/(y-x)
        const p=Array.from({length:9},(_,k)=>projected[prev+k]+(projected[j+k]-projected[prev+k])*t)
        p[2]=near
        p[8]=projected[j+8]
        points.push(p)
      }
      if (y>=near) points.push(projected.subarray(j,j+9))
      prev=j
    }
    for (let i=2;i<points.length;i++) {
      const temp=new Float64Array(27)
      temp.set(points[0]);temp.set(points[i-1],9);temp.set(points[i],18)
      face(temp,0,9,18,buffer)
    }
  }
  function face(p,a,b,c,buffer) {
    const ia=1/p[a+2],ib=1/p[b+2],ic=1/p[c+2]
    const ax=W*.5+F*ia*p[a],ay=H*.5-F*ia*p[a+1]
    const bx=W*.5+F*ib*p[b],by=H*.5-F*ib*p[b+1]
    const cx=W*.5+F*ic*p[c],cy=H*.5-F*ic*p[c+1]
    const x0=Math.max(0,Math.floor(Math.min(ax,bx,cx))),x1=Math.min(W-1,Math.ceil(Math.max(ax,bx,cx)))
    const y0=Math.max(0,Math.floor(Math.min(ay,by,cy))),y1=Math.min(H-1,Math.ceil(Math.max(ay,by,cy)))
    if (x1<x0 || y1<y0) return
    const det=(bx-ax)*(cy-ay)-(by-ay)*(cx-ax)
    if (Math.abs(det)<1e-6) return
    const id=p[a+8],m=objects[id]
    const translucent=m.opacity<1
    const outPixels=translucent?layers.pixels:buffer
    const bu=(cy-ay)/det,bv=(ax-cx)/det,cu=(ay-by)/det,cv=(bx-ax)/det
    const du=bu+cu
    // 对三个重心半平面逐行裁剪。斜长三角形只计实际覆盖区，保留每行固定开销上限。
    for (let y=y0;y<=y1;y++) {
      const start=(.5-ax)*bu+(y+.5-ay)*bv,other=(.5-ax)*cu+(y+.5-ay)*cv
      let lo=x0,hi=x1
      if (bu>0) lo=Math.max(lo,(-1e-6-start)/bu)
      if (bu<0) hi=Math.min(hi,(-1e-6-start)/bu)
      if (cu>0) lo=Math.max(lo,(-1e-6-other)/cu)
      if (cu<0) hi=Math.min(hi,(-1e-6-other)/cu)
      if (du>0) hi=Math.min(hi,(1.000001-start-other)/du)
      if (du<0) lo=Math.max(lo,(1.000001-start-other)/du)
      lo=Math.ceil(lo);hi=Math.floor(hi)
      budget-=4+Math.max(0,hi-lo+1)
      if (budget<0) throw Error('overdraw')
      let u=start+lo*bu,v=other+lo*cu
      for (let x=lo;x<=hi;x++,u+=bu,v+=cu) {
        if (u< -1e-6 || v< -1e-6 || u+v>1.000001) continue
        const i=y*W+x,A=(1-u-v)*ia,B=u*ib,C=v*ic,z=A+B+C
        if (z<=depth[i]) continue
        const d=1/z,dx=(x+.5-W*.5)/F,dy=(H*.5-y-.5)/F
        const rx=view.forward[0]+dx*view.right[0]+dy*view.up[0]
        const ry=view.forward[1]+dx*view.right[1]+dy*view.up[1]
        const rz=view.forward[2]+dx*view.right[2]+dy*view.up[2]
        const X=view.eye[0]+rx*d,Y=view.eye[1]+ry*d,Z=view.eye[2]+rz*d
        if (view.mirror && (Y-water.level)*(view.eye[1]-water.level)>0) continue
        const writeAt=translucent ? layers.insert(i,z,id) : i*4
        if (writeAt<0) continue
        if (!translucent) depth[i]=z
        let nx=(A*p[a+3]+B*p[b+3]+C*p[c+3])*d,ny=(A*p[a+4]+B*p[b+4]+C*p[c+4])*d
        let nz=(A*p[a+5]+B*p[b+5]+C*p[c+5])*d
        const nd=1/Math.sqrt(nx*nx+ny*ny+nz*nz+1e-9)
        nx*=nd;ny*=nd;nz*=nd
        const nl=Math.max(0,nx*sun[0]+ny*sun[1]+nz*sun[2])
        const vd=1/Math.sqrt(1+dx*dx+dy*dy),nv=clamp(-(rx*nx+ry*ny+rz*nz)*vd)
        const rv=2*nl*nv+(sun[0]*rx+sun[1]*ry+sun[2]*rz)*vd
        const spec=clamp(rv)**(3+80*(1-m.roughness)**2)*(.13+m.metallic)*scene.light.intensity
        const amount=m.surface ? mask(m.surface,(A*p[a+6]+B*p[b+6]+C*p[c+6])*d,(A*p[a+7]+B*p[b+7]+C*p[c+7])*d,id) : 0
        const emission=m.emission+(amount ? amount*(m.surface.emission-m.emission):0)
        const ambient=scene.ambient*(.67+.33*ny)+emission+.17*m.metallic
        const sunpower=nl*scene.light.intensity*(1-.6*m.metallic)
        // 全息点阵固定在物体原始表面。保留掠射角高光，同时抑制远景频闪和曝光溢出。
        let halo=1,spark=0
        if (m.holo) {
          const span=Math.max(1e-6,lengths[id])
          const u=(A*p[a+6]+B*p[b+6]+C*p[c+6])*d*84*scene.objects[id].scale[0]/span
          const v=(A*p[a+7]+B*p[b+7]+C*p[c+7])*d*24
          const fx=u-Math.floor(u)-.5,fy=v-Math.floor(v)-.5
          const seed=Math.imul(Math.floor(u)*7919+Math.floor(v)*104729,2654435761)
          const q=clamp(F*z*span/84-1)
          spark=q*clamp(1-10*(fx*fx+fy*fy))**2*(.25+.75*(seed&65535)/65536)
          halo=(.36+.19*ny+.62*(1-nv)**2+.03*Math.sin(v*1.3-time*5))/(1+.15*emission)
        }
        const haze=fog?.density ? airLength(Y,d/vd):0
        const scatter=haze ? forwardPeak((rx*sun[0]+ry*sun[1]+rz*sun[2])*vd) : 0
        let r=0,g=0,bvLight=0
        for (const light of lights) {
          const lx=light.position[0]-X,ly=light.position[1]-Y,lz=light.position[2]-Z
          const len=Math.sqrt(lx*lx+ly*ly+lz*lz+1e-8)
          if (len>light.radius) continue
          const strength=light.intensity*(1-len/light.radius)**2*Math.max(0,(lx*nx+ly*ny+lz*nz)/len)/255
          r+=strength*light.rgb[0];g+=strength*light.rgb[1];bvLight+=strength*light.rgb[2]
        }
        for (let k=0;k<3;k++) {
          const base=m.rgb[k]
          const color=amount ? Math.sqrt(base*base*(1-amount)+m.ink[k]*m.ink[k]*amount) : base
          const lit=ambient+sunpower*tint[k]/255+(k===0?r:k===1?g:bvLight)
          const out=(color*Math.sqrt(lit)*halo+spec*tint[k]+(1-nv)**3*(m.metallic+.1)*sky[k])*Math.sqrt(m.gain??1)
          const value=out+210*spark
          const toned=value>184 ? 184+71*(value-184)/(value-113) : value
          outPixels[writeAt+k]=haze ? Math.sqrt(toned*toned*(1-haze)+mist[k]**2*haze*(1+scatter*tint[k]/255)) : toned
        }
      }
    }
  }
"""
    + MEDIUM
    + """
  function dust(buffer) {
    for (const p of particles) {
      const a=p.values
      const ribbon=p.kind==='ribbon'
      const speed=p.velocity.reduce((x,y)=>Math.abs(x)>=Math.abs(y)?x:y)
      const length=Math.hypot(p.size[0],p.size[1])*(ribbon?1:2.2)
      const cycle=speed*time/Math.max(length,1e-6)
      for (let j=0;j<a.length;j+=4) {
        const v=[]
        let opacity=1
        if (ribbon || p.kind==='halo') {
          const f=a[j]+cycle*(.9+.2*a[j+3]),u=f-Math.floor(f),phase=2*Math.PI*u
          const b=2*a[j+2]-1,q=2*a[j+1]-1,spread=.04+.07*b*b
          opacity=(.97-.28*b*b)*(.85+.15*Math.cos(phase*3+5*q))
          if (ribbon) {
            v.push(.97*(u-.5),.62*(2*u-1)**2-.28+spread*q+.036*Math.sin(phase*2),.28*Math.sin(phase-.65)+.15*b)
            opacity*=Math.min(1,3*Math.sin(Math.PI*u))**2
          } else {
            const r=.366+.028*Math.sin(3*phase+.4)+.75*spread*q
            v.push(r*Math.cos(phase),r*Math.sin(phase)+.02*Math.sin(2*phase),.24*Math.sin(phase+.7)+.09*Math.cos(2*phase)+.13*b)
          }
          for (let k=0;k<3;k++) v[k]=p.center[k]+v[k]*p.size[k]-view.eye[k]
        } else {
          for (let k=0;k<3;k++) {
            const f=a[j+k]+time*p.velocity[k]/p.size[k]
            v.push(p.center[k]+(f-Math.floor(f)-.5)*p.size[k]-view.eye[k])
          }
        }
        if (view.mirror && (v[1]+view.eye[1]-water.level)*(view.eye[1]-water.level)>0) continue
        const d=dot(v,view.forward)
        if (d<near) continue
        const cx=W*.5+F*dot(v,view.right)/d,cy=H*.5-F*dot(v,view.up)/d
        const exact=F*p.radius*(.52+.78*a[j+3])/d,r=clamp(exact,1,8)
        const strength=opacity*clamp(exact/.75,.08,1)*p.intensity*(fog?Math.exp(-fog.density*d):1)
        const x0=Math.max(0,Math.floor(cx-r)),x1=Math.min(W-1,Math.ceil(cx+r))
        const y0=Math.max(0,Math.floor(cy-r)),y1=Math.min(H-1,Math.ceil(cy+r))
        for (let y=y0;y<=y1;y++) for (let x=x0;x<=x1;x++) {
          const i=y*W+x
          if (depth[i]*d>1) continue
          const f=((x+.5-cx)**2+(y+.5-cy)**2)/(r*r)
          const weight=f<1 ? (1-f)**3*strength*.65*(layers?layers.attenuate(i,1/d):1):0
          for (let k=0;k<3;k++) buffer[i*4+k]+=weight*p.rgb[k]
        }
      }
    }
  }
  function drawBatch(batch,buffer) {
    for (let k=0;k<batch.length;k++) {
      const j=batch[k],a=indices[j]*9,b=indices[j+1]*9,c=indices[j+2]*9
      const x=projected[a+2],y=projected[b+2],z=projected[c+2]
      if (x>=near && y>=near && z>=near) face(projected,a,b,c,buffer)
      else if (x>=near || y>=near || z>=near) clipped(a,b,c,buffer)
    }
  }
  function pass(buffer,camera,mirror) {
    const flip = a=>[a[0],-a[1],a[2]]
    view=mirror ? {eye:[camera.eye[0],2*water.level-camera.eye[1],camera.eye[2]],
      right:camera.right,forward:flip(camera.forward),up:flip(camera.up),mirror:true} : camera
    depth.fill(0)
    for (let i=0;i<vertices.length;i+=9) vertex(i)
    drawBatch(solid,buffer)
    if (!mirror && water) surface(buffer)
    skyLight(buffer)
    if (layers) {
      layers.clear()
      drawBatch(glass,buffer)
      layers.resolve(buffer)
    }
    if (fog?.density && lights.length) lightMist(buffer)
    if (particles.length) dust(buffer)
  }
  // 在四分之一宽高的缓冲区对高光做两次可分离滤波，叠回时使用线性插值。
  function glow(buffer) {
    const w=Math.ceil(W/4),h=Math.ceil(H/4),stride=w*3
    const bright=new Float32Array(w*h*3),temp=new Float32Array(bright.length)
    for (let y=0;y<H;y++) for (let x=0;x<W;x++) {
      const i=4*(y*W+x),j=3*((y>>2)*w+(x>>2))
      const l=Math.max(0,Math.max(buffer[i],buffer[i+1],buffer[i+2])-176)/1264
      for (let k=0;k<3;k++) bright[j+k]+=l*buffer[i+k]
    }
    for (let pass=0;pass<2;pass++) {
      for (let j=0;j<bright.length;j++) {
        const x=j%stride
        temp[j]=.5*bright[j]+.25*(bright[x<3?j:j-3]+bright[x>=stride-3?j:j+3])
      }
      for (let j=0;j<bright.length;j++) {
        bright[j]=.5*temp[j]+.25*(temp[j<stride?j:j-stride]+temp[j+stride>=temp.length?j:j+stride])
      }
    }
    const intensity=fx.bloom*.64
    for (let y=0;y<H;y++) for (let x=0;x<W;x++) {
      const i=4*(y*W+x),a=3*((y>>2)*w+(x>>2)),b=(x>>2)<w-1?3:0,c=(y>>2)<h-1?stride:0
      const u=(x%4)/4,v=(y%4)/4
      for (let k=0;k<3;k++) {
        const j=a+k
        const d=bright[j]*(1-u)+bright[j+b]*u,e=bright[j+c]*(1-u)+bright[j+b+c]*u
        buffer[i+k]+=intensity*(d*(1-v)+e*v)
      }
    }
  }
  return (camera,t,w,h) => {
    if (W!==w || H!==h) {
      canvas.width=W=w;canvas.height=H=h
      image=ctx.createImageData(w,h)
      for (let j=3;j<image.data.length;j+=4) image.data[j]=255
      depth=new Float32Array(w*h)
      reflection=new Uint8ClampedArray(w*h*4)
      layers=glass.length ? layerBuffer(w*h,objects) : null
    }
    F=H/(2*Math.tan(scene.camera.fov*radians*.5))
    time=t
    near=camera.near
    vertices=move(time)
    budget=Math.min(24000000,Math.max(12000000,32*w*h))
    if (water?.reflectivity) pass(reflection,camera,true)
    else if (water) reflection.fill(0)
    pass(image.data,camera,false)
    // 镜像采样结束后复用缓冲，限制高清定格时的内存峰值。
    soften(image.data,depth,layers,w,h,reflection)
    if (fx.bloom) glow(image.data)
    if (fx.grade) {
      const tables=fx.grade.map(points=>Uint8Array.from({length:256},(_,i)=>{
        const t=i*16/255, j=Math.min(15,Math.floor(t))
        return Math.round(points[j]+(points[j+1]-points[j])*(t-j))
      }))
      for(let i=0;i<image.data.length;i+=4)
        for(let c=0;c<3;c++) image.data[i+c]=tables[c][image.data[i+c]]
    }
    ctx.putImageData(image,0,0)
  }
}
"""
)
