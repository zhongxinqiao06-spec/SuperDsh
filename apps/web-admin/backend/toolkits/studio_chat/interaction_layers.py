"""漫游的透明片元缓存与深度边缘处理。仅由固定可信脚本拼接。"""

LAYERS = """
// 每条视线收集最近四个透明面。上一轮保留的字节不参与下一轮计算，
// 只重置写过的像素。透明片元稀疏时无需扫描整张画布。
function layerBuffer(size,objects) {
  const count=new Uint8Array(size), dirty=new Uint32Array(size)
  const z=new Float32Array(4*size), owner=new Uint16Array(4*size)
  const pixels=new Uint8ClampedArray(size*16), packed=new Uint32Array(pixels.buffer)
  let length=0
  function clear() {
    while (length) count[dirty[--length]]=0
  }
  function insert(i,d,id) {
    const base=4*i,n=count[i]
    // 同一几何体的相邻三角形可能覆盖同一个采样点。只合并深度相同的共边。
    let pos=0
    for (;pos<n;pos++) {
      const j=base+pos
      if (owner[j]===id && Math.abs(z[j]-d)<=d*1e-6) return -1
      if (z[j]<d) break
    }
    if (pos===4) return -1
    if (!n) dirty[length++]=i
    for (let j=base+Math.min(n,3);j>base+pos;j--) {
      z[j]=z[j-1];owner[j]=owner[j-1];packed[j]=packed[j-1]
    }
    z[base+pos]=d
    owner[base+pos]=id
    count[i]=Math.min(4,n+1)
    return (base+pos)*4
  }
  function resolve(buffer) {
    for (let j=0;j<length;j++) {
      const i=dirty[j],b=4*i
      let transmission=1,r=0,g=0,blue=0
      for (let k=b;k<b+count[i];k++) {
        const opacity=objects[owner[k]].opacity,weight=opacity*transmission
        r+=pixels[k*4]**2*weight
        g+=pixels[k*4+1]**2*weight
        blue+=pixels[k*4+2]**2*weight
        transmission*=1-opacity
      }
      buffer[b]=Math.sqrt(r+transmission*buffer[b]**2)
      buffer[b+1]=Math.sqrt(g+transmission*buffer[b+1]**2)
      buffer[b+2]=Math.sqrt(blue+transmission*buffer[b+2]**2)
    }
  }
  // 发光粒子受前方透明层衰减，水面和实体对粒子的深度测试仍在主缓冲中。
  function attenuate(i,d) {
    const b=4*i
    let weight=1
    for (let j=b;j<b+count[i] && z[j]>d;j++) weight*=1-objects[owner[j]].opacity
    return weight
  }
  function nearest(depth) {
    for (let j=0;j<length;j++) depth[dirty[j]]=z[4*dirty[j]]
  }
  return {clear,insert,resolve,attenuate,nearest,pixels}
}

// 仅对深度断层两侧做边缘平滑，防止漫游时将文字贴图与高频材质一起模糊。
function soften(buffer,depth,layers,w,h,scratch) {
  if (layers) layers.nearest(depth)
  scratch.set(buffer)
  for (let y=1;y<h-1;y++) for (let i=y*w+1;i<(y+1)*w-1;i++) {
    const z=depth[i],e=Math.max(1e-8,z*.024)
    const l=Math.abs(depth[i-1]-z)>e,r=Math.abs(depth[i+1]-z)>e
    const u=Math.abs(depth[i-w]-z)>e,d=Math.abs(depth[i+w]-z)>e
    if (!(l || r || u || d)) continue
    const weight=(l!==r && u!==d) ? .14 : .056
    const p=4*i
    for (let j=p;j<p+3;j++) {
      const c=scratch[j]
      const change=(l?scratch[j-4]-c:0)+(r?scratch[j+4]-c:0)
        +(u?scratch[j-w*4]-c:0)+(d?scratch[j+w*4]-c:0)
      buffer[j]=c+weight*change
    }
  }
}
"""
