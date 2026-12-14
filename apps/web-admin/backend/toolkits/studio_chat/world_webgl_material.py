"""离线查看器的固定材质库。GLSL 和函数均由产品提供，工程只能提供数值、颜色和纯文本。"""

from toolkits.studio_chat.celestial_light import SKY_GLSL

MATERIAL_JS = (
    r"""
  // 光照一律在线性空间计算，HDR 泛光、色调映射和显示编码交给最后的全屏 pass。
  const shading = `
precision highp int;
uniform vec3 uMatSun, uMatSunRGB, uMatTop, uMatHorizon, uMatMist, uMatFog;
uniform vec4 uMatPool, uMatPoint[8], uMatInk, uMatColor, uMatPBR, uMatPattern, uMatMask;
uniform vec3 uMatPower[8];
uniform int uMatLights, uMatType;
uniform float uMatAmbient, uMatWave, uMatHoloScale;
uniform vec2 uMatMirror;
uniform sampler2D uMatLetters;

float matUnit(float x) { return clamp(x, 0., 1.); }
vec3 matSafe(vec3 v) { return v * inversesqrt(max(1e-12, dot(v,v))); }

// 使用两端高度积分，视线横跨雾顶时不发生亮度跳变。
vec3 matAir(vec3 color, vec3 pos) {
    if (uMatFog.x <= 0.) return color;
    // 镜像观察点位于水下，其到反射点的一段已在主视图计算，不应再次穿越浓雾。
    vec3 eye=uEye;
    if(uMatMirror.x>.5){
        float along=(uMatMirror.y-eye.y)/max(.00001,pos.y-eye.y);
        eye=mix(eye,pos,matUnit(along));
    }
    vec3 ray = pos - eye;
    float extent = length(ray), path = extent;
    vec3 direction = matSafe(ray);
    float k = uMatFog.z;
    if (k > 1e-5) {
        float lo = min(pos.y,eye.y) - uMatFog.y;
        float hi = max(pos.y,eye.y) - uMatFog.y;
        float a = max(0.,lo), b = max(0.,hi);
        float amount = min(0.,hi)-min(0.,lo)+(exp(-k*a)-exp(-k*b))/k;
        path *= k*(hi-lo) > 0.0002 ? matUnit(amount/(hi-lo)) : exp(-k*0.5*(a+b));
    }
    float mu = matUnit(dot(direction,uMatSun));
    vec3 ambient = uMatMist*(1.+uMatSunRGB*(.12+.14*mu*mu+.28*pow(mu,16.)));
    vec3 haze = mix(ambient,color,exp(-uMatFog.x*path));
    // 球形光域裁到眼点和可见表面之间。用弦中点的分层密度估计一次散射，避免逐步光线步进。
    for(int i=0;i<8;i++) {
        if(i>=uMatLights) break;
        vec3 delta=uMatPoint[i].xyz-eye;
        float t=dot(direction,delta), invR2=uMatPoint[i].w;
        vec3 side=delta-direction*t;
        float r2=dot(side,side)*invR2;
        if(r2>=1.)continue;
        float span=sqrt((1.-r2)/invR2);
        float start=max(0.,t-span), stop=min(extent,t+span);
        if(stop<=start)continue;
        float mid=.5*(start+stop);
        float height=max(0.,eye.y+direction.y*mid-uMatFog.y);
        float optical=uMatFog.x*exp(-height*k)*(stop-start);
        float d2=r2+(mid-t)*(mid-t)*invR2;
        float source=.115*(1.-d2)*(1.-d2)/(1.+7.*d2);
        haze+=uMatPower[i]*(1.-exp(-optical))*source*exp(-uMatFog.x*path*mid/max(extent,.0001));
    }
    return haze;
}

"""
    + SKY_GLSL
    + r"""
vec3 shadeSky(vec3 ray) {
    vec3 d=matSafe(ray);
    if (uMatDome.x>=0.) return matAir(starDome(d),uEye+d*(12./(.12+max(d.y,0.))));
    float peak=matUnit(dot(d,uMatSun));
    float altitude=matUnit(max(d.y,0.)*1.35);
    vec3 sky=mix(uMatHorizon,uMatTop,sqrt(altitude));
    sky+=uMatSunRGB*(.09*pow(peak,48.)+2.1*pow(peak,3200.));
    return matAir(sky,uEye+d*(12./(.12+max(d.y,0.))));
}

float matCell(vec2 cell, float id) {
    uvec2 xy = uvec2(ivec2(floor(cell)));
    uint h=xy.x*7919u+xy.y*104729u+uint(id)*1009u+uint(uMatMask.x)*31u;
    h=(h^(h>>16u))*0x45d9f3bu;
    return float(((h^(h>>16u))*2654435761u)&65535u)/65536.;
}

float matShape(float distanceToEdge,float blur) {
    return 1.-smoothstep(-blur,blur,distanceToEdge);
}

float matSurface(vec2 uv, float id) {
    if (uMatType == 0) return 0.;
    vec2 tile=uv*uMatPattern.xy, footprint=max(fwidth(tile),vec2(.0001));
    vec2 edge=abs(fract(tile)-.5);
    float fill=.5*uMatPattern.z, density=uMatPattern.w;
    if (uMatType==1) {
        float t=matUnit(uv.y);
        return t*t*(3.-2.*t);
    }
    if (uMatType==2) {
        return matShape(max(uMatMask.z-uv.y,uv.y-uMatMask.w),max(.0001,.5*fwidth(uv.y)));
    }
    if (uMatType==3) {
        float phase=atan(uv.y,uv.x+1e-8)*uMatPattern.x/6.2831853;
        float blur=max(.001,length(footprint)/max(.001,12.566*length(uv)));
        return mix(matShape(abs(fract(phase)-.5)-fill,blur),2.*fill,smoothstep(.22,.8,blur));
    }
    if (uMatType==4) {
        float glyph=texture(uMatLetters,vec2(uv.x,1.-uv.y)).a;
        return max(glyph,.55*step(.5,max(abs(uv.x-.5)+.018,abs(uv.y-.5)+.012)));
    }
    if (uMatType==5) {
        return density*mix(matShape(edge.y-fill,footprint.y*.5),2.*fill,smoothstep(.4,1.3,footprint.y));
    }
    float code=matCell(tile,id);
    float blur=max(footprint.x,footprint.y);
    float mixdown=smoothstep(.5,1.5,blur);
    if (uMatType==6) return density*mix(code,.5,mixdown);
    float ink=uMatType==7 ? matShape(length(edge)-fill,.5*blur) :
              matShape(edge.x-fill,.5*footprint.x)*matShape(edge.y-.88*fill,.5*footprint.y);
    float lit = code < density ? .35+.65*code/max(.0001,density) : 0.;
    float mean=(uMatType==7?3.14159:3.52)*fill*fill*density*.675;
    return mix(lit*ink,mean,mixdown);
}

// 点灯半径外没有贡献。高光瓣随粗糙度展宽，并按归一化能量衰减。
vec3 matLocal(vec3 pos,vec3 n,vec3 v,vec3 diffuse,vec3 f0,float rough) {
    vec3 result=vec3(0.);
    for(int i=0;i<8;i++){
        if(i>=uMatLights) break;
        vec3 delta=uMatPoint[i].xyz-pos;
        float ratio=dot(delta,delta)*uMatPoint[i].w;
        if (ratio >= 1.) continue;
        vec3 l=matSafe(delta);
        float power=2.+2./(rough*rough+.013);
        float nh=matUnit(dot(n,matSafe(l+v)));
        vec3 spec=f0*pow(nh,power)*(power+2.)*.125;
        result+=uMatPower[i]*(1.-ratio)*(1.-ratio)/(1.+7.*ratio)*matUnit(dot(l,n))*(diffuse+spec);
    }
    return result;
}

vec4 shadeSurface(vec3 pos,vec3 normal,vec2 uv,float objectId,float shadow) {
    vec3 v=matSafe(uEye-pos), n=matSafe(normal);
    if(dot(n,v)<0.) n=-n;
    float mask=matSurface(uv,objectId);
    bool planet=uMatDome.x>=0.&&abs(objectId-uMatDome.y)<.25;
    bool annulus=uMatDome.x>=0.&&abs(objectId-uMatDome.z)<.25;
    if(planet){
        vec3 k=(pos-uMatPlanet.xyz)/uMatPlanet.w;
        float band=dot(k,normalize(vec3(.32,1.,.12)));
        float vapor=mist(vec2(2.*dot(k,vec3(.8,.25,.4)),14.*band));
        mask=.3+.4*vapor+.12*sin(band*38.+vapor*4.);
    }
    vec3 pigment=mix(uMatColor.rgb,uMatInk.rgb,mask);
    float emission=mix(uMatPBR.z,uMatInk.w,mask);
    float rough=max(.16,uMatPBR.x), metallic=uMatPBR.y;
    float nv=max(.001,matUnit(dot(n,v)));
    vec3 h=matSafe(v+uMatSun);
    float nl=matUnit(dot(n,uMatSun)), nh=matUnit(dot(n,h)), vh=matUnit(dot(v,h));
    float a2=pow(rough,4.);
    float denom=nh*nh*(a2-1.)+1.;
    float d=a2/(3.141593*denom*denom);
    float k=(rough+1.)*(rough+1.)*.125;
    vec3 f0=mix(vec3(.04),pigment,metallic);
    vec3 fresnel=f0+(1.-f0)*pow(1.-vh,5.);
    vec3 spec=fresnel*d/(4.*(nv*(1.-k)+k)*(nl*(1.-k)+k));
    vec3 diffuse=pigment*(1.-metallic);
    vec3 reflection=mix(uMatHorizon,uMatTop,matUnit(.5+.5*reflect(-v,n).y));
    vec3 color=uMatSunRGB*nl*shadow*(diffuse*(1.-fresnel)+spec);
    color+=uMatAmbient*(diffuse*(.64+.36*matUnit(n.y))+
        (vec3(.16)+reflection)*(.4+1.-rough)*(f0+(1.-f0)*pow(1.-nv,5.)));
    color+=matLocal(pos,n,v,diffuse,f0,rough);
    if(uMatDome.x>=0.){
        if(abs(objectId-uMatGround)<.25){
            float occ=0.;
            for(int i=0;i<24;i++){
                if(i>=uMatFeet) break;
                vec2 r=(pos.xz-uMatFoot[i].xy)/uMatFoot[i].zw;
                occ+=exp(-dot(r,r)*.87);
            }
            color*=.22+.78*exp(-occ*1.73);
        }
        // 轮廓光受观察角与天穹色影响，表面高光保持可见。
        float rim=pow(1.-nv,3.);
        color+=rim*(.55+.45*n.y)*(uMatNebula*1.5+uMatSunRGB*.27);
        if(planet){
            color+=rim*(uMatInk.rgb+.06)*1.45;
        }
        if(annulus){
            float radial=length(pos-uMatPlanet.xyz)/max(.01,uMatOrbitalRadius);
            color*=.76+.24*cos(radial*550.);
        }
    }
    if (uMatMask.y>.5) {
        // 点阵锁在模型静止纹理坐标，形变时跟随表面，远处按采样带宽退化为均值。
        vec2 local=(uv-.5)*uMatHoloScale;
        vec2 tile=local*84., dist=fract(tile)-.5;
        float contrast=1.-smoothstep(.22,.72,length(fwidth(tile)));
        float code=max(0.,matCell(tile,objectId)-.25);
        float spots=mix(.045,3.4*code*code*exp(-32.*dot(dist,dist)),contrast);
        float band=pow(.5+.5*cos(6.2831853*(local.y*5.-uTime*.8)),9.);
        float line=.5+.5*sin(402.124*local.y+5.*uTime)*contrast;
        float edge=pow(1.-nv,2.25);
        float body=.014+.19*pow(matUnit(.5+.5*n.y),2.)+.035*line+.034*band;
        vec3 rim=mix(pigment,vec3(1.,.51,.21),pow(matUnit(n.x*.86+.14*band),4.));
        color*=.36/(1.+max(color.r,max(color.g,color.b)));
        color+=(.58+.64*emission/(1.+emission))*(body*pigment*vec3(.44,.57,1.)+
            1.45*edge*rim+spots*(1.48*pigment+.24))+.25*edge*edge;
    } else {
        // 光滑发光涂层以视线厚度估计出光量，降低均匀过曝对法线和曲率的遮蔽。
        float thin=1.-exp(-.46/max(.1,nv));
        float coat=(1.-rough)*uMatPBR.z/(.24+uMatPBR.z);
        color+=pigment*emission*mix(1.,thin,coat);
    }
    return vec4(matAir(color*uMatPBR.w,pos),uMatColor.w);
}

vec3 shadeWater(vec3 pos,vec2 screenUV,sampler2D reflection) {
    vec3 v=matSafe(uEye-pos);
    vec2 p=pos.xz, dx=dFdx(p), dy=dFdy(p), slope=vec2(0.);
    if(uMatWave>0.){
        float group=sin(dot(p,vec2(.73,.93))-3.40*uTime);
        float swell=cos(dot(p,vec2(.46,-.64))-2.78*uTime);
        p+=uMatWave*(vec2(.106,.091)*group+vec2(.064,-.083)*swell);
        // 与离线光栅器相同的色散关系，利用世界空间像素导数按实际投影方向消除远处高频混叠。
        const vec3 waves[10]=vec3[10](
            vec3(1.37,1.9,.018),vec3(.5,3.7,.014),vec3(1.81,6.8,.026),vec3(1.14,10.1,.023),
            vec3(2.08,16.9,.019),vec3(1.59,34.3,.014),vec3(2.62,47.7,.013),vec3(.87,65.5,.012),
            vec3(1.98,83.6,.014),vec3(1.33,121.2,.022));
        for(int i=0;i<10;i++){
            vec3 w=waves[i];
            vec2 d=vec2(cos(w.x),sin(w.x));
            float phase=w.y*dot(d,p)-sqrt(w.y*(9.81+.000073*w.y*w.y))*uTime;
            vec2 footprint=.30*w.y*vec2(dot(dx,d),dot(dy,d));
            slope-=d*w.z*cos(phase)/(1.+dot(footprint,footprint));
        }
        slope*=uMatWave*(1.+.23*(group+swell));
    }
    vec3 n=matSafe(vec3(slope.x,1.,slope.y));
    if(v.y<0.)n=-n;
    float nv=matUnit(dot(v,n));
    float fresnel=.02+.98*pow(1.-nv,5.);
    vec2 edge=min(screenUV,1.-screenUV);
    float fade=smoothstep(0.,.04,min(edge.x,edge.y));
    vec2 offset=vec2(.12*dot(slope,dx)/max(length(dx),1e-6),-.58*dot(slope,v.xz));
    vec2 uv=screenUV+fade*offset;
    vec3 reflected=textureLod(reflection,uv,0.).rgb;
    if(uMatWave>0.){
        vec2 tap=vec2(0.,.010*uMatWave*fade);
        vec3 blur=textureLod(reflection,uv+tap,0.).rgb+textureLod(reflection,uv-tap,0.).rgb;
        reflected=mix(reflected,.5*blur,.42*sqrt(uMatWave));
    }
    vec3 diffuse=uMatPool.rgb;
    vec3 color=diffuse*(uMatAmbient+.38*uMatSunRGB*matUnit(dot(n,uMatSun)));
    color=mix(color,reflected,uMatPool.w*(.12+.88*fresnel));
    float nh=matUnit(dot(n,matSafe(v+uMatSun)));
    color+=uMatSunRGB*uMatPool.w*pow(nh,750./(1.+uMatWave))*matUnit(dot(n,uMatSun))*2.;
    color+=matLocal(pos,n,v,diffuse,vec3(.085*uMatPool.w),.052+.11*uMatWave);
    return matAir(color,pos);
}
`
  const matUniforms = new WeakMap(), matGlyphs = new Map(), matCache = new WeakMap()
  const matKinds = ['', 'gradient', 'band', 'radial', 'label', 'stripes', 'grain', 'dots', 'grid']
  const matLinear = (hex, gain = 1) => rgb(hex).map(c => c ** 2.2 * gain)
  // 放样曲面的局部 UV 可能跨越多倍单位长度。每个材质使用其所有实例跨度中位数，
  // 仅扫描一次静止姿态，支持同材质批量绘制和漫游期间稳定的扫描线密度。
  let matScales
  function matHolograms() {
    const scales = new Map(), selected = new Set(fx.hologram)
    if (!selected.size || typeof source === 'undefined') return scales
    const spans = scene.objects.map(o => selected.has(o.material)
      ? [Infinity, Infinity, -Infinity, -Infinity] : null)
    for (let i = 0; i < source.length; i += 9) {
      const span = spans[source[i + 8]]
      if (!span) continue
      const u = source[i + 6], v = source[i + 7]
      span[0] = Math.min(span[0], u)
      span[1] = Math.min(span[1], v)
      span[2] = Math.max(span[2], u)
      span[3] = Math.max(span[3], v)
    }
    const sizes = new Map()
    spans.forEach((span, i) => {
      if (!span) return
      const id = scene.objects[i].material
      const extent = Math.max(span[2] - span[0], span[3] - span[1])
      if (!(extent > 1e-6)) return
      if (!sizes.has(id)) sizes.set(id, [])
      sizes.get(id).push(extent)
    })
    for (const [id, values] of sizes) {
      values.sort((a, b) => a - b)
      scales.set(id, 1 / values[Math.floor(values.length / 2)])
    }
    return scales
  }
  function matLocation(program) {
    if (!matUniforms.has(program)) {
      const locations = new Map()
      matUniforms.set(program, key => {
        if (!locations.has(key)) locations.set(key, gl.getUniformLocation(program, 'uMat' + key))
        return locations.get(key)
      })
    }
    return matUniforms.get(program)
  }
  // 所有文字只作离屏栅格输入，纹理跟随模型运动。按字序与朝向缓存并显式回收。
  function matGlyph(text, vertical) {
    gl.activeTexture(gl.TEXTURE3)
    const key = (vertical ? 'v' : 'h') + text
    if (matGlyphs.has(key)) {
      gl.bindTexture(gl.TEXTURE_2D, matGlyphs.get(key))
      return
    }
    const texture = gl.createTexture()
    gl.bindTexture(gl.TEXTURE_2D, texture)
    if (text) {
      const chars = Array.from(text)
      const canvas = document.createElement('canvas')
      canvas.width = vertical ? 64 : chars.length * 48 + 16
      canvas.height = vertical ? chars.length * 48 + 16 : 64
      const ctx = canvas.getContext('2d')
      ctx.font = 'bold 42px "Microsoft YaHei", sans-serif'
      ctx.fillStyle = 'white'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      chars.forEach((c, i) => ctx.fillText(c, 32 + (vertical ? 0 : i * 48), 32 + (vertical ? i * 48 : 0)))
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, canvas)
    } else {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4))
    }
    for (const key of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T])
      gl.texParameteri(gl.TEXTURE_2D, key, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR)
    gl.generateMipmap(gl.TEXTURE_2D)
    matGlyphs.set(key, texture)
  }
  function releaseMaterials() {
    for (const texture of matGlyphs.values()) gl.deleteTexture(texture)
    matGlyphs.clear()
  }
  function bindLighting(program, reflect = false, sky = null) {
    const loc = matLocation(program), fog = fx.fog, pool = fx.water, lights = fx.pointLights || []
    const d = scene.light.direction, length = Math.hypot(...d)
    gl.uniform3fv(loc('Sun'), d.map(c => c / length))
    gl.uniform3fv(loc('SunRGB'), matLinear(scene.light.color, scene.light.intensity))
    gl.uniform1f(loc('Ambient'), scene.ambient)
    gl.uniform3f(loc('Dome'),sky?.density??-1,sky?.globe??-1,sky?.annulus??-1)
    if(sky){
      gl.uniform1f(loc('Ground'),sky.ground)
      gl.uniform1i(loc('Feet'),sky.contacts.length)
      sky.contacts.forEach((id,i)=>{
        const foot=scene.objects[id]
        gl.uniform4f(loc('Foot['+i+']'),foot.position[0],foot.position[2],foot.scale[0]*.72,foot.scale[2]*.72)
      })
      const globe=scene.objects[sky.globe],ring=scene.objects[sky.annulus]
      gl.uniform4fv(loc('Planet'), [...globe.position,Math.max(...globe.scale)*.5])
      gl.uniform1f(loc('OrbitalRadius'),Math.max(...ring.scale)*.5)
      gl.uniform3fv(loc('Nebula'),matLinear(sky.nebula))
      gl.uniform3fv(loc('Dust'),matLinear(sky.dust))
    }
    gl.uniform3fv(loc('Top'), matLinear(scene.background))
    gl.uniform3fv(loc('Horizon'), matLinear(scene.horizon))
    gl.uniform3fv(loc('Mist'), matLinear(fog?.color || '#000000'))
    gl.uniform3f(loc('Fog'), fog?.density || 0, fog?.height || 0, fog?.falloff || 0)
    gl.uniform4fv(loc('Pool'), [...matLinear(pool?.color || '#000000'), pool?.reflectivity || 0])
    gl.uniform1f(loc('Wave'), pool?.wave || 0)
    gl.uniform2f(loc('Mirror'), Number(reflect && !!pool), pool?.level || 0)
    gl.uniform1i(loc('Lights'), lights.length)
    lights.forEach((light, index) => {
      gl.uniform4fv(loc('Point[' + index + ']'), [...light.position, 1 / light.radius ** 2])
      gl.uniform3fv(loc('Power[' + index + ']'), matLinear(light.color, light.intensity))
    })
    if (loc('Letters') !== null) {
      gl.uniform1i(loc('Letters'), 3)
      matGlyph('', false)
    }
  }
  function bindMaterial(program, material, object) {
    const loc = matLocation(program), m = material, s = m.surface
    if (!matCache.has(m)) {
      matCache.set(m, {
        type: matKinds.indexOf(s?.kind || ''),
        Color: [...matLinear(m.color), m.opacity],
        PBR: [m.roughness, m.metallic, m.emission, m.gain],
        Ink: [...matLinear(s?.color || '#000000'), s?.emission || 0],
        Mask: [s?.seed || 0, Number(!!fx.hologram?.includes(m.id)), ...(s?.span || [0, 0])],
        Pattern: [...(s?.repeat || [1, 1]), s?.fill || 0, s?.density || 0]
      })
    }
    const params = matCache.get(m)
    gl.uniform1i(loc('Type'), params.type)
    if (params.Mask[1]) {
      matScales ??= matHolograms()
      gl.uniform1f(loc('HoloScale'), matScales.get(m.id) || 1)
    }
    for (const key of ['Color', 'PBR', 'Ink', 'Mask', 'Pattern'])
      gl.uniform4fv(loc(key), params[key])
    if (s?.kind === 'label') matGlyph(s.text, object.scale[1] > object.scale[0])
  }
"""
)
