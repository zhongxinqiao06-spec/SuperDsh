"""静态天穹。采样方向绑定世界空间，切换相机与自由行走时不随屏幕漂移。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Tint = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class CelestialLight(BaseModel):
    """数值经验证后进入工程数据，着色程序和光照运算不接受模型代码。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    zenith: Tint
    horizon: Tint
    nebula: Tint
    dust: Tint
    density: float = Field(ge=0, le=1)
    globe: int = Field(ge=0, lt=512)
    annulus: int = Field(ge=0, lt=512)
    ground: int = Field(ge=0, lt=512)
    contacts: list[Annotated[int, Field(ge=0, lt=512)]] = Field(max_length=24)


SKY_GLSL = r"""
uniform vec3 uMatNebula, uMatDust, uMatDome;
uniform vec4 uMatPlanet;
uniform float uMatOrbitalRadius;
uniform vec4 uMatFoot[24];
uniform int uMatFeet;
uniform float uMatGround;
float starHash(vec2 p){
  vec3 q=fract(vec3(p.xyx)*vec3(.1031,.1030,.0973));
  q+=dot(q,q.yzx+33.33);
  return fract((q.x+q.y)*q.z);
}
float gas(vec2 p){
  vec2 a=floor(p),t=fract(p);
  t=t*t*(3.-2.*t);
  return mix(mix(starHash(a),starHash(a+vec2(1,0)),t.x),
             mix(starHash(a+vec2(0,1)),starHash(a+1.),t.x),t.y);
}
float mist(vec2 p){
  float a=.52,f=0.;
  for(int j=0;j<5;j++){
    f+=a*gas(p);
    p=mat2(1.66,-1.27,1.27,1.66)*p+vec2(17.,4.);
    a*=.5;
  }
  return f;
}
vec3 sparks(vec2 p,float freq,float brightness){
  vec2 q=p*freq;
  vec2 cell=floor(q);
  float seed=starHash(cell);
  vec2 v=fract(q)-.15-.7*vec2(starHash(cell+1.83),starHash(cell+7.3));
  vec2 px=max(fwidth(q),vec2(.001));
  vec2 dir=abs(v)/px;
  float size=.32+.58*pow(seed,18.);
  float r=length(dir);
  float star=exp(-r*r/(size*size))+.09*exp(-r*.36);
  float gleam=exp(-min(dir.x,dir.y)*2.3-.39*r);
  star+=step(.978,seed)*gleam;
  return mix(vec3(.55,.71,1.),vec3(1.,.76,.43),starHash(cell+3.))*
        star*brightness*seed*seed*step(1.-uMatDome.x,seed);
}
vec3 starDome(vec3 d){
  vec2 uv=vec2(atan(d.x,-d.z),asin(clamp(d.y,-1.,1.)));
  float height=smoothstep(-.46,.22,d.y);
  vec3 sky=mix(uMatHorizon,uMatTop,height);
  float warp=mist(uv*3.8);
  float strand=mist(uv*8.+warp*1.8);
  float ridge=d.y-.36*d.x+.25*warp-.15;
  float gasBand=exp(-abs(ridge)*6.)*smoothstep(.2,.85,strand);
  sky+=uMatNebula*gasBand*1.72+uMatDust*pow(strand,4.)*.74;
  sky+=sparks(uv,67.,1.2)+sparks(uv+12.,29.,2.1)+sparks(uv+5.,15.,2.7);
  return sky;
}
"""
