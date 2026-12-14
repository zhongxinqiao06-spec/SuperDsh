"""WebGL2 固定着色程序。镜面反射与主视野使用同一几何和姿态，方向光阴影由深度贴图求得。"""

PROGRAMS = """
const vertex = `#version 300 es
precision highp float;
layout(location=0) in vec3 position;
layout(location=1) in vec3 normal;
layout(location=2) in vec2 uv;
layout(location=3) in float owner;
uniform mat4 uView, uLight;
out vec3 vPos,vNormal;
out vec2 vUV;
out vec4 vShadow;
flat out float vOwner;
void main(){
  vPos=position;vNormal=normal;vUV=uv;vOwner=owner;
  vShadow=uLight*vec4(position,1.);
  gl_Position=uView*vec4(position,1.);
}`
const screen = `#version 300 es
precision highp float;
out vec2 coord;
void main(){
  coord=vec2(gl_VertexID==1?2.:0.,gl_VertexID==2?2.:0.);
  gl_Position=vec4(coord*2.-1.,0.,1.);
}`
const common = `#version 300 es
precision highp float;
precision highp sampler2D;
uniform vec3 uEye;
uniform float uTime;
out vec4 result;
`
const surfaceFS=common+shading+`
in vec3 vPos,vNormal;
in vec2 vUV;
in vec4 vShadow;
flat in float vOwner;
uniform sampler2D uShadowMap;
uniform bool uShadows,uMirror;
uniform float uSurfaceY;
uniform vec3 uSun;
float visibility(vec3 norm) {
  if(!uShadows)return 1.;
  vec3 uvw=vShadow.xyz*.5+.5;
  if(any(lessThan(uvw,vec3(0.))) || any(greaterThan(uvw,vec3(1.))))return 1.;
  float visible=0.;
  float bias=.00015+.0011*(1.-abs(dot(norm,uSun)));
  vec2 pixel=1./vec2(textureSize(uShadowMap,0));
  for(int j=-1;j<=1;j++)for(int i=-1;i<=1;i++)
    visible+=step(uvw.z-bias,texture(uShadowMap,uvw.xy+pixel*vec2(i,j)).r);
  return visible/9.;
}
void main(){
  if(uMirror && vPos.y<uSurfaceY)discard;
  vec3 n=normalize(vNormal);
  if(dot(n,uEye-vPos)<0.)n=-n;
  result=shadeSurface(vPos,n,vUV,vOwner,visibility(n));
}`
const horizonFS=common+shading+`
in vec2 coord;
uniform bool uDrawWater,uClippedWater;
uniform float uSurfaceY;
uniform vec4 uBounds;
uniform mat3 uRay;
uniform mat4 uView;
uniform sampler2D uReflection;
void main(){
  vec3 ray=normalize(uRay*vec3(coord*2.-1.,1.));
  if(!uDrawWater){
    result=vec4(shadeSky(ray),1.);
    gl_FragDepth=1.;
    return;
  }
  if(abs(ray.y)<1e-7)discard;
  float t=(uSurfaceY-uEye.y)/ray.y;
  if(t<=0.)discard;
  vec3 pos=uEye+t*ray;
  if(uClippedWater && (any(lessThan(pos.xz,uBounds.xy))||any(greaterThan(pos.xz,uBounds.zw))))discard;
  vec4 h=uView*vec4(pos,1.);
  gl_FragDepth=.5+.5*h.z/h.w;
  result=vec4(shadeWater(pos,coord,uReflection),1.);
}`
const pointVS=`#version 300 es
precision highp float;
layout(location=0) in vec4 seed;
uniform mat4 uView;
uniform vec3 center,extent,velocity;
uniform int kind;
uniform float uTime,diameter,speed;
out float opacity;
out vec3 location;
void main(){
  vec3 f=fract(seed.xyz+uTime*velocity/extent)-.5;
  opacity=1.;
  if(kind!=0){
    float phase=6.2831853*fract(seed.x+uTime*speed*(.9+.2*seed.w));
    float u=phase/6.2831853,b=2.*seed.z-1.,q=2.*seed.y-1.,spread=.04+.07*b*b;
    opacity=(.97-.28*b*b)*(.85+.15*cos(phase*3.+5.*q));
    if(kind==1){
      f=vec3(.97*(u-.5),.62*(2.*u-1.)*(2.*u-1.)-.28+spread*q+.036*sin(phase*2.),.28*sin(phase-.65)+.15*b);
      opacity*=pow(min(1.,3.*sin(3.14159265*u)),2.);
    }else{
      float r=.366+.028*sin(3.*phase+.4)+.75*spread*q;
      f=vec3(r*cos(phase),r*sin(phase)+.02*sin(2.*phase),.24*sin(phase+.7)+.09*cos(2.*phase)+.13*b);
    }
  }
  location=center+extent*f;
  gl_Position=uView*vec4(location,1.);
  float d=diameter/max(.001,gl_Position.w)*(.65+.65*seed.w);
  gl_PointSize=clamp(d,1.,42.);
  opacity*=min(1.,d*d);
}`
const pointFS=common+`
in float opacity;
in vec3 location;
uniform vec3 tint;
uniform float density,uSurfaceY;
uniform bool uMirror;
void main(){
  if(uMirror && location.y<uSurfaceY)discard;
  vec2 q=gl_PointCoord*2.-1.;
  float r=dot(q,q);
  float a=opacity*(1.-smoothstep(.0,1.,r))*exp(-density*distance(location,uEye));
  result=vec4(tint*a,1.);
}`
const finalFS=common+`
in vec2 coord;
uniform sampler2D uScene;
uniform float uBloom;
uniform bool uGraded;
uniform vec3 uGrade[17];
vec3 highlight(vec3 v){return max(v-.62,vec3(0.));}
float luma(vec3 v){return dot(min(vec3(1.),v),vec3(.213,.715,.072));}
void main(){
  vec2 stepUV=1./vec2(textureSize(uScene,0));
  vec3 color=textureLod(uScene,coord,0.).rgb;
  // 仅在高反差边缘沿切向取样，平坦区域和窄发光线保持原色。
  float n=luma(textureLod(uScene,coord+vec2(0.,stepUV.y),0.).rgb);
  float s=luma(textureLod(uScene,coord-vec2(0.,stepUV.y),0.).rgb);
  float e=luma(textureLod(uScene,coord+vec2(stepUV.x,0.),0.).rgb);
  float w=luma(textureLod(uScene,coord-vec2(stepUV.x,0.),0.).rgb);
  vec2 edge=vec2(n-s,w-e);
  if(length(edge)>.13&&max(color.r,max(color.g,color.b))<1.){
    vec2 stepAlong=.65*normalize(edge)*stepUV;
    vec3 softer=.5*(textureLod(uScene,coord+stepAlong,0.).rgb+textureLod(uScene,coord-stepAlong,0.).rgb);
    color=mix(color,min(vec3(1.),softer),.52);
  }
  vec3 glow=vec3(0.);
  for(int level=1;level<=4;level++){
    float lod=float(level);
    vec2 off=.65*exp2(lod)*stepUV;
    vec3 a=textureLod(uScene,coord+off,lod).rgb;
    vec3 b=textureLod(uScene,coord-off,lod).rgb;
    vec3 c=textureLod(uScene,coord+off*vec2(-1,1),lod).rgb;
    vec3 d=textureLod(uScene,coord+off*vec2(1,-1),lod).rgb;
    glow+=.075*(highlight(a)+highlight(b)+highlight(c)+highlight(d));
  }
  color=max(vec3(0.),color+glow*uBloom);
  float peak=max(color.r,max(color.g,color.b));
  float shoulder=max(0.,peak-.55);
  if(peak>.55)color*=(.55+.45*shoulder/(.45+shoulder))/peak;
  color=pow(color,vec3(1./2.2));
  if(uGraded){
    for(int i=0;i<3;i++){
      float x=16.*color[i];
      int k=min(15,int(x));
      color[i]=mix(uGrade[k][i],uGrade[k+1][i],x-float(k));
    }
  }
  result=vec4(color,1.);
}`
"""
