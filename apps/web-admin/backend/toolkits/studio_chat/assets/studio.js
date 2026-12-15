// 可独立组合的材质、几何与渲染工具，不预置场景、角色、玩法或相机路线。
const Studio = ((T) => {
  const color = (value) => new T.Color(value)
  function stage({ fov = 57, far = 6000 } = {}) {
    const renderer = new T.WebGLRenderer({
      antialias: true,
      preserveDrawingBuffer: true,
    })
    renderer.outputEncoding = T.sRGBEncoding
    renderer.shadowMap.enabled = true
    renderer.shadowMap.type = T.PCFSoftShadowMap
    const camera = new T.PerspectiveCamera(fov, 1, 0.12, far)
    function fit() {
      const w = Math.max(1, innerWidth),
        h = Math.max(1, innerHeight)
      renderer.setPixelRatio(
        Math.min(devicePixelRatio, 1.55, Math.sqrt(2400000 / (w * h))),
      )
      renderer.setSize(w, h)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    fit()
    addEventListener('resize', fit)
    root.prepend(renderer.domElement)
    return { renderer, scene: new T.Scene(), camera }
  }
  function bevel(w, h, d, r = 0.05) {
    // 将细分集中于倒角，较长的面只留一个区间，薄板和细杆保持圆滑边缘。
    r = Math.max(0, Math.min(r, w * 0.49, h * 0.49, d * 0.49))
    if (!r) return new T.BoxGeometry(w, h, d)
    const geo = new T.BoxGeometry(w, h, d, 5, 5, 5)
    const p = geo.attributes.position,
      n = geo.attributes.normal
    const hi = new T.Vector3(w * 0.5 - r, h * 0.5 - r, d * 0.5 - r),
      lo = hi.clone().negate()
    const edge = (v, size) =>
      Math.sign(v) *
      (size / 2 - r + (r * Math.round((Math.abs(v) / size - 0.1) * 5)) / 2)
    for (let i = 0; i < p.count; i++) {
      const v = new T.Vector3().fromBufferAttribute(p, i)
      v.set(edge(v.x, w), edge(v.y, h), edge(v.z, d))
      const core = v.clone().clamp(lo, hi)
      const normal = v.sub(core).normalize()
      core.addScaledVector(normal, r)
      p.setXYZ(i, core.x, core.y, core.z)
      n.setXYZ(i, normal.x, normal.y, normal.z)
    }
    return geo
  }
  function glow(tint, size) {
    const c = document.createElement('canvas')
    c.width = c.height = 128
    const ctx = c.getContext('2d'),
      g = ctx.createRadialGradient(64, 64, 0, 64, 64, 64)
    for (const [p, a] of [
      [0, 1],
      [0.06, 0.92],
      [0.17, 0.37],
      [0.44, 0.1],
      [1, 0],
    ])
      g.addColorStop(p, 'rgba(255,255,255,' + a + ')')
    ctx.fillStyle = g
    ctx.fillRect(0, 0, 128, 128)
    const sprite = new T.Sprite(
      new T.SpriteMaterial({
        map: new T.CanvasTexture(c),
        color: tint,
        blending: T.AdditiveBlending,
        depthWrite: false,
        transparent: true,
      }),
    )
    sprite.scale.set(size, size, 1)
    return sprite
  }
  function hash(x, z) {
    const v = Math.sin(x * 127.1 + z * 311.7) * 43758.5453
    return v - Math.floor(v)
  }
  function noise(x, z) {
    const i = Math.floor(x),
      j = Math.floor(z)
    let a = x - i,
      b = z - j
    a = a * a * (3 - 2 * a)
    b = b * b * (3 - 2 * b)
    return (
      (1 - b) * ((1 - a) * hash(i, j) + a * hash(i + 1, j)) +
      b * ((1 - a) * hash(i, j + 1) + a * hash(i + 1, j + 1))
    )
  }
  function ridge(
    scene,
    {
      radius = 900,
      height = 330,
      base = -12,
      color: tint = '#daeafa',
      seed = 3,
    } = {},
  ) {
    const geo = new T.PlaneGeometry(1, 1, 360, 34),
      p = geo.attributes.position,
      shades = []
    for (let i = 0; i < p.count; i++) {
      const u = i % 361,
        v = Math.floor(i / 361) / 34,
        a = (2 * Math.PI * u) / 360
      const x = Math.cos(a),
        z = Math.sin(a)
      let s = 0
      for (let j = 1; j <= 32; j *= 2) {
        const f = 7 * j
        s += Math.abs(noise(x * f + seed + v * 3 * j, z * f + v * j) - 0.5) / j
      }
      const peak = 0.12 + 0.4 * noise(4 * x + seed, 4 * z) + s * 1.24
      const dist =
        radius * (0.72 + 0.7 * v + 0.05 * s + 0.11 * noise(x * 6 + seed, z * 6))
      const crest = 0.39 + 0.23 * noise(x * 5, z * 5 + seed)
      const slope = Math.max(
        0,
        1 - Math.abs(v - crest) / (v < crest ? crest : 1 - crest),
      )
      const y = base + height * peak * Math.pow(slope, 1.27)
      p.setXYZ(i, x * dist, y, z * dist)
    }
    geo.computeVertexNormals()
    for (let i = 0; i < p.count; i++) {
      const slope = Math.abs(geo.attributes.normal.getY(i))
      const altitude = Math.min(1, Math.max(0, (p.getY(i) - base) / height))
      const snow = T.MathUtils.smoothstep(
        slope +
          0.25 * noise(p.getX(i) * 0.1, p.getZ(i) * 0.1) +
          0.18 * altitude,
        0.61,
        0.98,
      )
      const c = color(tint).multiplyScalar(
        (0.11 + 0.89 * snow) * (0.32 + 0.68 * altitude),
      )
      c.lerp(new T.Color(0.08, 0.16, 0.28), 0.36 * (1 - altitude))
      shades.push(c.r, c.g, c.b)
    }
    geo.setAttribute('color', new T.Float32BufferAttribute(shades, 3))
    const mesh = new T.Mesh(
      geo,
      new T.MeshLambertMaterial({ vertexColors: true, side: T.DoubleSide }),
    )
    scene.add(mesh)
    return mesh
  }
  const field = `
    float hash(vec2 p){ vec3 a=fract(vec3(p.xyx)*vec3(.1031,.11369,.13787));a+=dot(a,a.yzx+19.19);return fract((a.x+a.y)*a.z); }
    float noise2(vec2 p){
      vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
      return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+1.),f.x),f.y);
    }
    float fb(vec2 p){
      float k=0., a=.56;
      for(int i=0;i<4;i++){ k+=a*noise2(p);p=mat2(1.7,1.1,-1.1,1.7)*p;a*=.48; }
      return k;
    }`
  const vertex = `varying vec3 loc;
    void main(){vec4 w=modelMatrix*vec4(position,1.);loc=w.xyz;gl_Position=projectionMatrix*viewMatrix*w;}`
  function sky(
    scene,
    { top = '#020619', horizon = '#526887', stars = 1, aurora = 0 } = {},
  ) {
    const uniforms = {
      zen: { value: color(top) },
      rim: { value: color(horizon) },
      star: { value: +stars },
      arc: { value: +aurora },
      tm: { value: 0 },
      day: { value: 0 },
    }
    const mat = new T.ShaderMaterial({
      uniforms,
      depthWrite: false,
      side: T.BackSide,
      vertexShader: vertex,
      fragmentShader:
        field +
        `
    varying vec3 loc;uniform vec3 zen,rim;uniform float tm,day,star,arc;
    void main(){
      vec3 d=normalize(loc-cameraPosition);
      float y=max(.0,d.y);
      vec3 c=mix(zen,rim,exp(-6.*y));
      vec2 uv=d.xz/(.25+y);
      vec2 s=uv*182.;
      float st=step(.991,hash(floor(s)))*exp(-25.*dot(fract(s)-.5,fract(s)-.5));
      c+=st*star*smoothstep(.02,.3,y);
      float moon=length(d-normalize(vec3(-.37,.28,-1.)));
      c+=vec3(.72,.91,1.)*(1.-smoothstep(.034,.036,moon)+.15*exp(-moon*8.)+.35*exp(-moon*30.));
      float a=atan(d.z,d.x);
      for(int i=0;i<3;i++){
        float k=float(i);
        float f=a*3.+tm*.09+k*2.3;
        float h=.13+.1*k+.055*sin(f)+.044*sin(f*2.6+.2*tm)+.016*sin(f*6.);
        float t=y-h;
        float streak=.44+.56*fb(vec2(f*27.+tm*.4,y*3.+k));
        c+=mix(vec3(.04,.94,.65),vec3(.38,.25,.9),smoothstep(0.,.21,t))*streak*arc*
             smoothstep(-.045,.01,t)*exp(-max(t,0.)*10.)*(.6+.4*sin(f*1.8));
      }
      c=mix(c,mix(vec3(.87,.94,1.),vec3(.16,.49,.85),sqrt(y)),day);
      gl_FragColor=vec4(c,1.);
    }`,
    })
    const sphere = new T.Mesh(new T.SphereGeometry(1, 48, 24), mat)
    sphere.frustumCulled = false
    sphere.renderOrder = -100
    scene.add(sphere)
    return (camera, time, day = 0) => {
      sphere.position.copy(camera.position)
      sphere.scale.setScalar(camera.far * 0.86)
      uniforms.tm.value = time
      uniforms.day.value = day
    }
  }
  function surface(
    scene,
    {
      size = 5000,
      y = 0,
      color: tint = '#335979',
      ice = 0,
      reflect = 0.65,
    } = {},
  ) {
    const target = new T.WebGLRenderTarget(640, 360, {
      minFilter: T.LinearFilter,
      magFilter: T.LinearFilter,
    })
    const mirror = new T.PerspectiveCamera(),
      matrix = new T.Matrix4()
    const rotation = new T.Quaternion(),
      front = new T.Vector3()
    const uniforms = {
      base: { value: color(tint) },
      tex: { value: target.texture },
      proj: { value: matrix },
      tm: { value: 0 },
      ice: { value: +ice },
      strength: { value: reflect },
    }
    const mat = new T.ShaderMaterial({
      uniforms,
      vertexShader: vertex,
      fragmentShader:
        field +
        `
    uniform vec3 base;uniform sampler2D tex;uniform mat4 proj;uniform float tm,ice,strength;
    varying vec3 loc;
    void main(){
      vec2 p=loc.xz;
      vec3 v=cameraPosition-loc;
      float dist=length(v);
      float fres=pow(1.-abs(normalize(v).y),3.);
      float n=fb(p*.37);
      vec2 wave=vec2(n-.5,noise2(p*vec2(.35,1.8)+tm*.55*(1.-ice))-.5);
      vec4 q=proj*vec4(loc,1.);
      vec2 uv=.5+.5*q.xy/max(q.w,.0001)+wave*mix(.065,.012,ice);
      vec3 refl=texture2D(tex,clamp(uv,.002,.998)).rgb;
      float snow=smoothstep(.51,.78,fb(p*.067)+.2*(n-.5))*ice;
      vec2 g=p*.29+wave*.095;
      float a=1.5,b=1.5;
      for(int i=-1;i<=1;i++) for(int j=-1;j<=1;j++){
        vec2 o=vec2(float(i),float(j));
        vec2 h=floor(g)+o;
        vec2 r=o+vec2(hash(h),hash(h+91.))-fract(g);
        float l=dot(r,r);
        b=min(b,max(l,a)); a=min(a,l);
      }
      float crack=(1.-smoothstep(.001,.017,b-a))*ice*exp(-.023*dist)*smoothstep(.26,.65,n);
      vec3 c=mix(base*(.78+.37*n),refl,clamp(strength*(.62+.56*fres),0.,1.));
      c=mix(c,vec3(.79,.89,1.)*(.45+.45*n),snow*.77);
      c+=vec3(.32,.65,.86)*crack*.7;
      c+=vec3(.12,.24,.32)*pow(n,6.);
      gl_FragColor=vec4(c,1.);
    }`,
    })
    const mesh = new T.Mesh(new T.PlaneGeometry(size, size), mat)
    mesh.rotation.x = -Math.PI / 2
    mesh.position.y = y
    scene.add(mesh)
    let rendering = false
    function update(renderer, camera, time) {
      if (rendering) return
      rendering = true
      const old = renderer.getRenderTarget(),
        visible = mesh.visible,
        shadows = renderer.shadowMap.autoUpdate
      try {
        mesh.visible = false
        uniforms.tm.value = time
        camera.updateMatrixWorld()
        camera.getWorldDirection(front)
        front.y *= -1
        camera.getWorldPosition(mirror.position)
        mirror.position.y = 2 * y - mirror.position.y
        mirror.up
          .set(0, 1, 0)
          .applyQuaternion(camera.getWorldQuaternion(rotation))
        mirror.up.y *= -1
        mirror.lookAt(front.add(mirror.position))
        mirror.near = camera.near
        mirror.far = camera.far
        mirror.layers.mask = camera.layers.mask
        mirror.projectionMatrix.copy(camera.projectionMatrix)
        mirror.projectionMatrixInverse.copy(camera.projectionMatrixInverse)
        mirror.updateMatrixWorld()
        matrix.multiplyMatrices(
          mirror.projectionMatrix,
          mirror.matrixWorldInverse,
        )
        renderer.shadowMap.autoUpdate = false
        renderer.setRenderTarget(target)
        renderer.clear()
        renderer.render(scene, mirror)
      } finally {
        renderer.setRenderTarget(old)
        renderer.shadowMap.autoUpdate = shadows
        mesh.visible = visible
        rendering = false
      }
    }
    return { mesh, update }
  }
  return Object.freeze({
    stage,
    bevel,
    glow,
    noise,
    sky,
    ridge,
    surface,
    ...studioEnvironment(T, noise),
  })
})(THREE)
