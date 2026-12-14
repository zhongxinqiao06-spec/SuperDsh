"""普通 CPU 的自由视点大气和水体。使用主光方向、光程与世界空间行波。"""

MEDIUM = """
  // 水平线以下为均匀介质，向上按指数衰减。端点高度差过小时改用中点，避免相消。
  function airLength(y,length) {
    const k=fog.falloff
    let path=length
    if (k>1e-7) {
      const a=view.eye[1]-fog.height,b=y-fog.height
      const lo=Math.min(a,b),hi=Math.max(a,b),span=hi-lo
      if (hi>0) {
        if (span<1e-4) path*=Math.exp(-k*Math.max(0,(hi+lo)*.5))
        else path*=((Math.exp(-k*Math.max(0,lo))-Math.exp(-k*hi))/k-Math.min(0,lo))/span
      }
    }
    return 1-Math.exp(-fog.density*path)
  }
  function forwardPeak(cosine) {
    const k=1.49-1.4*clamp(cosine,-1,1)
    return (.75+.75*cosine*cosine+.24/(k*Math.sqrt(k)))*.31*scene.light.intensity
  }
  // 以球形光域和视线相交的弦近似积分。共用小块中心的弦长，仍逐像素裁剪遮挡深度。
  function lightMist(buffer) {
    const step=H<280?2:3
    for (const lamp of lights) {
      const v=delta(lamp.position,view.eye),z=dot(v,view.forward),radius=lamp.radius
      if (!lamp.intensity || z+radius<=near) continue
      const x=dot(v,view.right),y=dot(v,view.up),dist2=dot(v,v)
      const f=F/Math.max(z,near),span=z>radius?F*radius/(z-radius):Infinity
      const du=span*(1+Math.abs(x)*f/F),dv=span*(1+Math.abs(y)*f/F)
      const left=Math.max(0,Math.floor(W*.5+x*f-du)),right=Math.min(W,W*.5+x*f+du)
      const top=Math.max(0,Math.floor(H*.5-y*f-dv)),bottom=Math.min(H,H*.5-y*f+dv)
      for (let j=top;j<bottom;j+=step) for(let i=left;i<right;i+=step) {
        const dx=(i+step*.5-W*.5)/F,dy=(H*.5-j-step*.5)/F
        const norm=Math.sqrt(1+dx*dx+dy*dy)
        const center=(x*dx+y*dy+z)/norm
        const k=1-Math.max(0,dist2-center*center)/(radius*radius)
        if (k<=0) continue
        const half=radius*Math.sqrt(k),start=Math.max(near,center-half),end=center+half
        if (end<=start) continue
        const mid=(start+end)*.5
        const height=view.eye[1]+(view.forward[1]+dy*view.up[1])*mid/norm
        const density=fog.density*Math.exp(-fog.falloff*Math.max(0,height-fog.height))
        const energy=(1-airLength(height,mid))*.18*lamp.intensity/(1+8*(1-k))
        const scatter=energy*(1-Math.exp(-density*(end-start)*.457*k*k*k))
        if (scatter<.0002) continue
        for(let sy=j;sy<Math.min(H,j+step);sy++) for(let sx=i;sx<Math.min(W,i+step);sx++){
          const at=sy*W+sx
          if (depth[at]*start>=norm) continue
          const mix=depth[at] ? clamp((norm/depth[at]-start)/(end-start)) : 1
          const light=scatter*mix*(layers?layers.attenuate(at,norm/mid):1)
          for(let c=0;c<3;c++) buffer[4*at+c]=Math.sqrt(buffer[4*at+c]**2+light*lamp.rgb[c]**2)
        }
      }
    }
  }
  function skyLight(buffer) {
    for (let y=0;y<H;y++) {
      const dy=(H*.5-y-.5)/F,ry=view.forward[1]+dy*view.up[1]
      const q=clamp(.5-.5*ry),r=sky[0]*(1-q)+ground[0]*q
      const g=sky[1]*(1-q)+ground[1]*q,b=sky[2]*(1-q)+ground[2]*q
      const rx=view.forward[0]+dy*view.up[0],rz=view.forward[2]+dy*view.up[2]
      const mu=sun[0]*rx+sun[1]*ry+sun[2]*rz,horiz=dot(view.right,sun)
      for (let x=0;x<W;x++) {
        const index=y*W+x
        if (depth[index]) continue
        const j=index*4
        buffer[j+3]=255
        if (!fog?.density) {buffer[j]=r;buffer[j+1]=g;buffer[j+2]=b;continue}
        const dx=(x+.5-W*.5)/F,n=1/Math.sqrt(1+dx*dx+dy*dy)
        const height=ry*n,d=12/(.12+Math.max(0,height))
        const mix=airLength(view.eye[1]+height*d,d),lit=forwardPeak((mu+horiz*dx)*n)
        buffer[j]=r*(1-mix)+mist[0]*mix*Math.sqrt(1+lit*tint[0]/255)
        buffer[j+1]=g*(1-mix)+mist[1]*mix*Math.sqrt(1+lit*tint[1]/255)
        buffer[j+2]=b*(1-mix)+mist[2]*mix*Math.sqrt(1+lit*tint[2]/255)
      }
    }
  }
  // 基于水面投影足迹衰减高频波。频率固定在世界坐标，时间相位满足深水色散。
  const waves=[[1.37,1.9,.018],[.5,3.7,.014],[1.81,6.8,.026],[1.14,10.1,.023],
    [2.08,16.9,.019],[1.59,34.3,.014]].map(([a,k,s])=>({
    x:Math.cos(a),z:Math.sin(a),k,s,omega:Math.sqrt(9.81*k)
  }))
  function surface(buffer) {
    const p=water.bounds,dist=water.level-view.eye[1],side=dist>0?-1:1
    const ax=view.right[0],az=view.right[2]
    const energy=scene.light.intensity
    for (let y=0;y<H;y++) {
      const dy=(H*.5-y-.5)/F,ry=view.forward[1]+dy*view.up[1]
      if (dist*ry<=0) continue
      const d=dist/ry,inv=1/d
      if(d<near) continue
      const footprint=(d/F)/Math.sqrt(Math.max(.04,Math.abs(ry)))
      const spread=F*.96/(1+footprint*.35)
      const rough=water.wave*.34
      const haze=fog ? airLength(water.level,d*Math.sqrt(1+dy*dy)):0
      const vx=view.forward[0]+dy*view.up[0],vz=view.forward[2]+dy*view.up[2]
      for (let x=0;x<W;x++) {
        const i=y*W+x
        if (depth[i]>inv) continue
        const dx=(x+.5-W*.5)/F,rx=vx+dx*ax,rz=vz+dx*az
        const X=view.eye[0]+d*rx,Z=view.eye[2]+d*rz
        if (p && (X<p[0] || Z<p[1] || X>p[2] || Z>p[3])) continue
        depth[i]=inv
        let nx=0,nz=0
        if (water.wave) for (const wave of waves) {
          const slope=wave.s*water.wave*Math.cos(wave.k*(X*wave.x+Z*wave.z)-wave.omega*time)
            /(1+(footprint*wave.k*.32)**2)
          nx-=wave.x*slope;nz-=wave.z*slope
        }
        const ny=side/Math.sqrt(1+nx*nx+nz*nz)
        nx*=ny;nz*=ny
        const vd=1/Math.sqrt(1+dx*dx+dy*dy)
        const nv=clamp(-(nx*rx+ny*ry+nz*rz)*vd)
        const fresnel=.02+.98*(1-nv)**5,amount=water.reflectivity*(.12+.88*fresnel)
        const nl=clamp(nx*sun[0]+ny*sun[1]+nz*sun[2])
        const hx=sun[0]-rx*vd,hy=sun[1]-ry*vd,hz=sun[2]-rz*vd
        const nh=clamp((nx*hx+ny*hy+nz*hz)/Math.sqrt(hx*hx+hy*hy+hz*hz+1e-10))
        const shine=nl*energy*6*fresnel*(nh>.88?nh**(600/(1+water.wave)):0)
        const diffuse=.34+scene.ambient+.35*nl*energy
        // 反射坐标以水面斜率为偏移量。双线性采样与竖向低通滤波让光带保持连续。
        const sx=clamp(x+spread*nv*(nx*ax+nz*az),0,W-1)
        const sy=clamp(y-spread*(nx*rx+nz*rz)*vd,0,H-1)
        const x0=Math.floor(sx),y0=Math.floor(sy),u=sx-x0,v=sy-y0
        const j=(y0*W+x0)*4,a=x0<W-1?4:0,b=y0<H-1?4*W:0
        const range=Math.ceil(H*.006*water.wave)
        const up=Math.max(0,y0-range)*4*W+4*x0,down=Math.min(H-1,y0+range)*4*W+4*x0
        for (let k=0;k<3;k++) {
          const top=reflection[j+k]*(1-u)+reflection[j+a+k]*u
          const bottom=reflection[j+b+k]*(1-u)+reflection[j+b+a+k]*u
          const mirror=(top*(1-v)+bottom*v)*(1-rough)+rough*.5*(reflection[up+k]+reflection[down+k])
          const base=pool[k]**2*diffuse+tint[k]**2*shine
          const result=haze ? base*(1-haze)+mist[k]**2*haze : base
          buffer[4*i+k]=Math.sqrt(result*(1-amount)+amount*mirror**2)
        }
      }
    }
  }
"""
