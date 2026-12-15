/**
 * 生成根部位于局部原点、Y 向上、高度为 1 的单株几何。需使用顶点色材质。
 * level 为 0 近、1 中、2 远。数字和十六进制颜色为 sRGB，THREE.Color 为线性值。
 * seed 决定枝序，crownScale 调整冠幅，lean 控制倾斜，snow 是向上表面的积雪覆盖率。
 */
function studioTreeGeometry(options = {}, level = 0) {
  options ??= {}
  const T = THREE
  const V = T.Vector3
  const { cos, sin, PI } = Math
  const clamp = (x, lo, hi, fallback) =>
    Number.isFinite(x) ? Math.min(hi, Math.max(lo, x)) : fallback
  const lod = Math.round(clamp(level, 0, 2, 0))
  const palm = options.form === 'palm'
  const conifer = options.form === 'conifer'
  const seed = clamp(options.seed, -2147483648, 4294967295, 1)
  const key = (seed | 0) ^ Math.imul((seed % 1) * 65536, 0x68bc21eb)
  // 按枝条编号取样，增加近景叶片不会改变中远景树形。
  function jitter(i) {
    let v = Math.imul(key ^ Math.imul(i + 1, 0x9e3779b1), 0x21f0aaad)
    v = Math.imul(v ^ (v >>> 16), 0x735a2d97)
    return ((v ^ (v >>> 15)) >>> 0) / 4294967296
  }
  const lean = clamp(
    options.lean,
    0,
    0.22,
    (palm ? 0.14 : conifer ? 0.035 : 0.078) * jitter(6),
  )
  const crown =
    clamp(options.crownScale, 0.7, 1.35, 1) * (0.9 + 0.19 * jitter(2))
  const snow = clamp(options.snow, 0, 1, 0)
  const azimuth = jitter(1) * PI * 2
  const golden = PI * (3 - Math.sqrt(5))
  function tint(value, fallback) {
    if (value?.isColor && [value.r, value.g, value.b].every(Number.isFinite))
      return new T.Color().copy(value)
    const valid =
      Number.isInteger(value) ||
      (typeof value === 'string' && /^#(?:[\da-f]{3}|[\da-f]{6})$/i.test(value))
    return new T.Color(valid ? value : fallback).convertSRGBToLinear()
  }
  const bark = tint(options.bark, palm ? 0x987150 : 0x72513a)
  const leaf = tint(
    options.leaf,
    conifer ? 0x1d5145 : palm ? 0x246134 : 0x325b2d,
  )
  const tip = tint(options.tip, conifer ? 0x76a568 : palm ? 0xafd553 : 0x99b84f)
  const frost = tint(0xe7f3ff)
  const xyz = [],
    rgb = [],
    indices = []
  const polar = (a, r, y) => new V(cos(a) * r, y, sin(a) * r)
  const offset = (p, a, r, y) => polar(a, r * crown, y).add(p)
  function vertex(p, c, light = 1, cover = 0) {
    xyz.push(p.x, Math.max(0, p.y), p.z)
    const w = light * (1 - cover)
    rgb.push(
      Math.min(1, Math.max(0, c.r * w + frost.r * cover)),
      Math.min(1, Math.max(0, c.g * w + frost.g * cover)),
      Math.min(1, Math.max(0, c.b * w + frost.b * cover)),
    )
    return xyz.length / 3 - 1
  }
  // 顺序连接相邻截面，木质枝条和叶簇均有厚度。尖端收束到单顶点以避免零面积三角形。
  function join(a, b, n) {
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n
      indices.push(a + i, a + j, b + i, b + i, a + j, b + j)
    }
  }
  function wood(path, r0, r1, sides, id) {
    let last, radial
    for (let i = 0; i < path.length; i++) {
      const t = i / (path.length - 1)
      const axis = path[Math.min(path.length - 1, i + 1)]
        .clone()
        .sub(path[Math.max(0, i - 1)])
        .normalize()
      // 沿弯曲枝干平移局部标架，避免主轴越过竖直方向时截面翻转。
      if (!radial)
        radial = Math.abs(axis.x) < 0.8 ? new V(1, 0, 0) : new V(0, 0, 1)
      radial.addScaledVector(axis, -radial.dot(axis)).normalize()
      const other = new V().crossVectors(axis, radial)
      const row = xyz.length / 3
      const base = path === stem && i === 0
      const radius = (r0 + (r1 - r0) * t) * (base ? 1.42 : 1)
      for (let j = 0; j < sides; j++) {
        const a = (2 * PI * j) / sides
        const grain = jitter(id + j)
        const d = radial
          .clone()
          .multiplyScalar(cos(a))
          .addScaledVector(other, sin(a))
        const p = path[i]
          .clone()
          .addScaledVector(d, radius * (0.92 + 0.17 * grain))
        if (base) p.y = 0
        const band = palm && path === stem && i % 2 ? 0.79 : 1
        vertex(
          p,
          bark,
          band * (0.66 + 0.42 * grain + 0.17 * t),
          snow * 0.68 * Math.max(0, d.y),
        )
      }
      if (i) join(last, row, sides)
      last = row
    }
  }
  // 叶轴沿弧线展开，左右缘交错、上脊隆起、背面下折。远景以同方向的完整枝簇代替小叶。
  function spray(base, end, width, arch, depth, rings, id, tone) {
    const dir = end.clone().sub(base)
    const side = new V(dir.z, 0, -dir.x).normalize()
    const normal = new V().crossVectors(dir, side).normalize()
    const shade = leaf
      .clone()
      .lerp(tip, Math.min(0.92, tone + 0.22 * jitter(id)))
    const snowPatch = clamp(3 * (snow - jitter(id + 1) * 0.67), 0, 1, 0)
    const start = vertex(base, leaf, 0.55)
    let prev
    for (let i = 1; i <= rings; i++) {
      const f = i / (rings + 1)
      const shape = sin(f * PI)
      const center = base.clone().lerp(end, f)
      center.y += arch * shape
      const row = xyz.length / 3
      const w = width * shape ** 0.65
      const scale = 0.72 + 0.27 * f + 0.18 * jitter(id + 4 * i)
      const roll = (jitter(id + 2) - 0.5) * w * 0.6
      const left = center
        .clone()
        .addScaledVector(side, w * (0.79 + jitter(id + 4 * i + 1) * 0.37))
      const right = center
        .clone()
        .addScaledVector(side, -w * (0.82 + jitter(id + 4 * i + 2) * 0.35))
      left.y += roll
      right.y -= roll
      vertex(left, shade, scale * 0.93, snowPatch * 0.65)
      vertex(
        center.clone().addScaledVector(normal, depth * shape),
        shade,
        scale * 1.26,
        snowPatch,
      )
      vertex(right, shade, scale, snowPatch * 0.73)
      vertex(
        center.clone().addScaledVector(normal, -depth * shape * 0.72),
        leaf,
        0.63,
      )
      if (prev !== undefined) join(prev, row, 4)
      else
        for (let j = 0; j < 4; j++)
          indices.push(start, row + ((j + 1) % 4), row + j)
      prev = row
    }
    const point = vertex(end, shade, 1.21, snowPatch * 0.68)
    for (let j = 0; j < 4; j++)
      indices.push(prev + j, prev + ((j + 1) % 4), point)
  }
  const stemHeight = palm ? 0.84 : conifer ? 0.982 : 0.87
  const stemCurve = (t) =>
    polar(azimuth, lean * (t * t + 0.21 * sin(t * PI)), stemHeight * t).add(
      polar(azimuth + PI / 2, (palm ? 0.026 : 0.011) * sin(t * PI * 1.65), 0),
    )
  const count = [palm ? 18 : 9, 5, 2][lod]
  const stem = Array.from({ length: count + 1 }, (_, i) => stemCurve(i / count))
  // 枝根落在当前细分的实际干轴上，尤其要避免远景用少量直段近似弯干时枝条脱开。
  function stemAt(t) {
    const i = Math.min(count - 1, Math.floor(t * count))
    return stem[i].clone().lerp(stem[i + 1], t * count - i)
  }
  const thickness =
    (palm ? 0.022 : conifer ? 0.018 : 0.031) * (0.86 + 0.28 * jitter(3))
  wood(stem, thickness, palm ? 0.015 : 0.005, [9, 5, 3][lod], 503)
  // 板根从干基外展，向地面逐渐变细。
  for (let i = 0; i < [7, 3, 0][lod]; i++) {
    const a = azimuth + i * golden
    const foot = polar(a, thickness * (2.3 + 2 * jitter(i + 111)), 0.004)
    const path = [stemAt(0.075), polar(a, thickness * 1.05, 0.025), foot]
    wood(
      lod ? [path[0], foot] : path,
      thickness * 0.57,
      0.002,
      lod ? 3 : 4,
      517 + i * 11,
    )
  }
  function broad(t, a, id) {
    const start = stemAt(0.32 + t * 0.65)
    const span = (0.245 + 0.066 * jitter(id)) * (1 - 0.82 * t ** 3)
    const elbow = offset(
      start,
      a + 0.35 * (jitter(id + 1) - 0.5),
      span * 0.52,
      0.11 + 0.04 * jitter(id + 2),
    )
    const end = offset(
      start,
      a,
      span,
      0.14 + 0.11 * (1 - t) + 0.06 * jitter(id + 3),
    )
    if (lod === 2) {
      spray(
        start,
        offset(end, a, 0.173, 0.06),
        0.16 * crown,
        0.04,
        0.114,
        1,
        id,
        0.18 + t * 0.31,
      )
      return
    }
    wood(
      [start, elbow, end],
      thickness * (0.54 - 0.21 * t),
      0.004,
      lod ? 3 : 5,
      id + 50,
    )
    for (let j = 0; j < 3; j++) {
      const k = id + 100 + j * 200
      const angle = a + (j - 1) * (0.92 + 0.44 * jitter(k))
      const fork = elbow
        .clone()
        .lerp(end, j === 1 ? 1 : 0.16 + 0.28 * jitter(k + 1))
      const center = offset(
        fork,
        angle,
        0.078 + 0.034 * jitter(k + 2),
        0.044 + 0.05 * jitter(k + 3),
      )
      const tone = 0.085 + 0.25 * t + 0.11 * jitter(k + 4)
      wood([fork, center], 0.007, 0.0025, lod ? 3 : 4, k + 8)
      if (lod) {
        spray(
          offset(center, angle, -0.082, -0.055),
          offset(center, angle, 0.115, 0.065),
          0.112 * crown,
          0.013,
          0.085,
          1,
          k,
          tone,
        )
        if (j === 1)
          spray(
            fork,
            offset(center, angle + 1.1, 0.092, 0.1),
            0.085 * crown,
            0.024,
            0.066,
            1,
            k + 50,
            tone,
          )
        continue
      }
      for (let q = 0; q < 9; q++) {
        const m = k + 20 + q * 16,
          az = angle + q * golden
        const r = (0.091 + 0.048 * jitter(m)) * (1 - (0.36 * q) / 9)
        const to = offset(
          center,
          az,
          r,
          -0.062 + q * 0.019 + 0.035 * jitter(m + 1),
        )
        spray(
          center,
          to,
          r * crown * 0.62,
          0.027,
          0.021,
          2,
          m + 2,
          tone + q * 0.026,
        )
        if (q % 3 === 0) {
          const twig = center.clone().lerp(to, 0.64)
          twig.y += 0.022
          spray(
            twig,
            offset(twig, az + 0.84, 0.057, 0.019),
            0.027 * crown,
            0.01,
            0.009,
            1,
            m + 8,
            tone + 0.25,
          )
        }
      }
    }
  }
  function evergreen(t, a, id) {
    const base = stemAt(0.21 + 0.775 * t)
    const span =
      (0.22 + 0.055 * jitter(id)) * (1 - 0.92 * t) * [1, 1.11, 1.13][lod]
    const reach = offset(base, a, span, 0.032 - 0.124 * (1 - t))
    const w = (0.044 + 0.082 * (1 - t)) * crown
    if (lod === 2) {
      spray(
        base,
        reach,
        w * 1.28,
        -0.013,
        0.043 + 0.043 * (1 - t),
        1,
        id,
        0.18 + 0.23 * t,
      )
      return
    }
    const elbow = base.clone().lerp(reach, 0.61)
    elbow.y -= 0.025 * (1 - t)
    wood(
      lod ? [base, reach] : [base, elbow, reach],
      0.009 - 0.005 * t,
      0.0017,
      lod ? 3 : 4,
      id + 30,
    )
    const pairs = lod ? 2 : 6
    for (let j = 0; j < pairs; j++) {
      const f = 0.12 + (0.75 * j) / pairs
      const origin = base.clone().lerp(reach, f)
      if (!lod) origin.y -= 0.025 * (1 - t) * Math.min(f / 0.61, (1 - f) / 0.39)
      for (let sign of [-1, 1]) {
        const k = id + 50 + j * 36 + (sign + 1) * 9
        const angle = a + sign * (0.67 + 0.37 * jitter(k))
        const length = (w / crown) * (1.18 - 0.58 * f)
        const to = offset(
          origin,
          angle,
          length,
          0.022 + 0.024 * jitter(k + 2) - 0.057 * (1 - t),
        )
        spray(
          origin,
          to,
          w * (lod ? 0.65 : 0.37),
          -0.012,
          0.019 + 0.01 * (1 - t),
          lod ? 1 : 2,
          k + 3,
          0.11 + 0.25 * t,
        )
        if (!lod)
          spray(
            origin,
            offset(origin, angle - 0.52 * sign, length * 0.88, 0.052),
            w * 0.22,
            0.015,
            0.012,
            1,
            k + 5,
            0.23 + 0.25 * t,
          )
      }
    }
    if (!lod)
      spray(
        elbow,
        offset(reach, a, 0.025, 0.029),
        w * 0.26,
        0.003,
        0.013,
        2,
        id + 300,
        0.28,
      )
  }
  function frond(t, a, id) {
    const base = stemAt(1)
    const length =
      (0.32 - 0.144 * t) * (0.89 + 0.21 * jitter(id)) * [1, 1.05, 1.07][lod]
    const bow = 0.092 + 0.043 * jitter(id + 2)
    const delta = -0.18 + 0.3 * t
    const at = (f) => offset(base, a, length * f, delta * f + bow * sin(f * PI))
    if (lod) {
      spray(
        base,
        at(1),
        0.071 * crown,
        bow,
        0.019,
        lod === 1 ? 5 : 1,
        id,
        0.12 + 0.29 * t,
      )
      return
    }
    const path = Array.from({ length: 8 }, (_, j) => at(j / 7))
    wood(path, 0.006, 0.001, 4, id + 10)
    for (let j = 0; j < 12; j++) {
      for (let sign of [-1, 1]) {
        const k = id + 50 + j * 36 + (sign + 1) * 9
        const f = 0.09 + (0.83 * (j + 0.24 * sign)) / 12
        const origin = at(f)
        const edge = 0.085 * sin(PI * (0.13 + 0.85 * f)) ** 0.66
        const end = offset(
          at(Math.min(1, f + 0.15)),
          a + (sign * PI) / 2,
          edge,
          0.01 - 0.048 * jitter(k),
        )
        spray(
          origin,
          end,
          0.014 * crown,
          0.008,
          0.004,
          2,
          k + 2,
          0.05 + 0.2 * t + 0.21 * f,
        )
      }
    }
  }
  const branches = palm ? 12 : conifer ? 15 : 9
  for (let i = 0; i < branches; i++) {
    const id = 1000 + i * 1000
    const t = i / (branches - 1)
    const a = azimuth + golden * i + (jitter(id + 9) - 0.5) * 0.44
    // 优先保留冠缘最长的一圈新梢，内层才疏枝，减轻切换机位时轮廓突变。
    if (
      lod === 2 &&
      ((palm && [5, 8, 10].includes(i)) || (conifer && i >= 5 && i % 2 === 1))
    )
      continue
    if (palm) frond(t, a, id)
    else if (conifer) evergreen(t, a, id)
    else broad(t, a, id)
  }
  // 各档统一根平面和高度，防止实例替换时树根或树梢跳动。
  let height = 0
  for (let i = 1; i < xyz.length; i += 3) height = Math.max(height, xyz[i])
  const positions = new Float32Array(xyz.length)
  for (let i = 0; i < xyz.length; i++) positions[i] = xyz[i] / height
  const geometry = new T.BufferGeometry()
  geometry.setAttribute('position', new T.BufferAttribute(positions, 3))
  geometry.setAttribute('color', new T.Float32BufferAttribute(rgb, 3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  geometry.computeBoundingBox()
  geometry.computeBoundingSphere()
  return geometry
}
