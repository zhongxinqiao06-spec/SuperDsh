"""离线运动求值。与服务端共享已展开的实例绑定和限制后的角度。"""

MOTION = """
const radians = Math.PI / 180
const unit = a => {const k = Math.hypot(...a) || 1; return a.map(x => x / k)}
const dot = (a,b) => a[0]*b[0]+a[1]*b[1]+a[2]*b[2]
const cross = (a,b) => [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
const clamp = (v,lo=0,hi=1) => Math.max(lo,Math.min(hi,v))
const delta = (a,b) => a.map((x,i)=>x-b[i])
function rigMotion(m) {
  const wave = m.type === 'wave'
  const start = wave ? m.start : m.pivot
  const span = wave ? delta(m.end,m.start) : [0,0,1]
  const L = Math.hypot(...span), T = unit(span)
  const axis = unit(wave ? cross(T,m.direction) : m.axis), N = cross(axis,T)
  const [ax,ay,az] = axis, C = new Float64Array(129), S = new Float64Array(129)
  const offset = [0,0,0]
  let q = 0
  const turn = u => m.angle*radians*(wave ? u**m.ramp*Math.sin(q-2*Math.PI*m.cycles*u) : Math.sin(q))
  function tick(t) {
    q = 2*Math.PI*t/m.period+m.phase*radians
    for (let i=0;i<3;i++) offset[i]=m.offset[i]*Math.sin(q)+m.travel[i]*t
    if (offset.some(x=>Math.abs(x)>10000)) throw Error('travel')
    if (wave) for (let i=1;i<=128;i++) {
      const a = turn((i-.5)/128)
      C[i]=C[i-1]+Math.cos(a)/128
      S[i]=S[i-1]+Math.sin(a)/128
    }
  }
  // 按初始骨架的弧长定位。独立跟随件共用锚点的姿态，保留自身刚性。
  function bind(anchor) {
    return (src,out,j) => {
      const dx=src[j]-start[0], dy=src[j+1]-start[1], dz=src[j+2]-start[2]
      const u = wave ? clamp((anchor ? dot(delta(anchor,start),T) : dx*T[0]+dy*T[1]+dz*T[2])/L) : 0
      const k=Math.min(127,Math.floor(u*128)), f=u*128-k
      const c=L*(C[k]+f*(C[k+1]-C[k])), s=L*(S[k]+f*(S[k+1]-S[k]))
      const a=turn(u), co=Math.cos(a), sn=Math.sin(a)
      let x=dx-L*u*T[0], y=dy-L*u*T[1], z=dz-L*u*T[2]
      let r=(ax*x+ay*y+az*z)*(1-co)
      out[j]=start[0]+offset[0]+c*T[0]+s*N[0]+x*co+(ay*z-az*y)*sn+ax*r
      out[j+1]=start[1]+offset[1]+c*T[1]+s*N[1]+y*co+(az*x-ax*z)*sn+ay*r
      out[j+2]=start[2]+offset[2]+c*T[2]+s*N[2]+z*co+(ax*y-ay*x)*sn+az*r
      x=src[j+3]; y=src[j+4]; z=src[j+5]
      // 脊柱压缩改变法线，按服务端法线逆转置修正，刚性附件仅旋转。
      if (wave && !anchor && u>0 && u<1) {
        const omega=2*Math.PI*m.cycles
        const grad=m.ramp*Math.max(u,1e-12)**(m.ramp-1)
        const slope=m.angle*radians*(grad*Math.sin(q-omega*u)-omega*u**m.ramp*Math.cos(q-omega*u))/L
        const scale=1-slope*(dx*N[0]+dy*N[1]+dz*N[2])
        const nx=x*T[0]+y*T[1]+z*T[2]
        const add=nx/Math.max(scale,1e-6)-nx
        x+=add*T[0];y+=add*T[1];z+=add*T[2]
      }
      const inv=1/Math.max(1e-12,Math.hypot(x,y,z))
      x*=inv;y*=inv;z*=inv
      r=(ax*x+ay*y+az*z)*(1-co)
      out[j+3]=x*co+(ay*z-az*y)*sn+ax*r
      out[j+4]=y*co+(az*x-ax*z)*sn+ay*r
      out[j+5]=z*co+(ax*y-ay*x)*sn+az*r
    }
  }
  return {tick,bind}
}
function animator(data,source) {
  const active = source.slice(), bindings = new Map()
  const motors = data.motions.map(m => {
    const motor = rigMotion(m)
    const bind = motor.bind(null)
    for (const id of m.objects) bindings.set(id,bind)
    for (const x of m.followers || []) bindings.set(x.id,motor.bind(x.anchor))
    return motor
  })
  const joints = data.source.objects.map(obj=>bindings.get(obj.id))
  const moving = []
  for (let i=0;i<source.length;i+=9) if (joints[source[i+8]]) moving.push(i)
  return t => {
    for (const motor of motors) motor.tick(t)
    for (const j of moving) joints[source[j+8]](source,active,j)
    return active
  }
}
"""
