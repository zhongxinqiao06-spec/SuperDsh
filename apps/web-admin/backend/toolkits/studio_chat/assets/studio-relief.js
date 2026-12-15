// 局部 XZ 高度场。三档共享同一份侵蚀结果和顶点法线，避免随距离重新抽取山脊。
function studioRelief(options = {}) {
  const T = THREE
  const { min, max, abs, floor, sqrt, imul } = Math
  const clamp = (v) => max(0, min(1, v))
  const smooth = (lo, hi, v) => {
    const t = clamp((v - lo) / (hi - lo))
    return t * t * (3 - 2 * t)
  }
  const number = (x, fallback) => (Number.isFinite(x) ? x : fallback)
  const extent = (x, fallback) => (x > 0 && Number.isFinite(x) ? x : fallback)
  const width = extent(options.width, 240)
  const depth = extent(options.depth, 180)
  const height = extent(options.height, 72)
  const n = max(16, min(384, Math.ceil(number(options.segments, 144) / 4) * 4))
  const seed = number(options.seed, 1) | 0
  const detail = clamp(number(options.detail, 1))
  const strata = clamp(number(options.strata, 0.6))
  const erosion = clamp(number(options.erosion, 0.65))
  const snow = clamp(number(options.snow, 0))
  const base = typeof options.base === 'function' ? options.base : null
  const pigment = (color) =>
    color?.isColor ? color : new T.Color(color).convertSRGBToLinear()
  const low = pigment(options.low ?? '#486849')
  const high = pigment(options.high ?? '#bda88a')
  const rock = pigment(options.rock ?? '#736e65')
  const ice = pigment(options.ice ?? '#e5f4ff')
  const size = n + 1,
    count = size * size,
    dx = width / n,
    dz = depth / n
  const field = () => new Float32Array(count)
  const y = field(),
    bedding = field(),
    fissure = field(),
    grains = field(),
    wet = field()

  // 倾斜三角格上的紧支撑梯度场。整数散列只依赖格点和种子，不消耗作品的随机序列。
  function corner(i, j, x, z) {
    let w = 0.5 - x * x - z * z
    if (w <= 0) return 0
    let k = imul(i, 0x1f123bb5) ^ imul(j, 0x5f356495) ^ seed
    k = imul(k ^ (k >>> 16), 0x7feb352d)
    k = imul(k ^ (k >>> 15), 0x846ca68b)
    k ^= k >>> 16
    const a = k & 1 ? -x : x,
      b = k & 2 ? -z : z
    w *= w
    return w * w * (k & 4 ? (a + b) * Math.SQRT1_2 : k & 8 ? a : b)
  }
  function noise(u, v) {
    const skew = (u + v) * 0.3660254037844386
    const i = floor(u + skew),
      j = floor(v + skew)
    const g = 0.21132486540518713,
      shift = (i + j) * g
    const x = u - i + shift,
      z = v - j + shift
    const p = x > z ? 1 : 0,
      q = 1 - p
    return (
      86 *
      (corner(i, j, x, z) +
        corner(i + p, j + q, x - p + g, z - q + g) +
        corner(i + 1, j + 1, x - 1 + 2 * g, z - 1 + 2 * g))
    )
  }

  for (let j = 0; j <= n; j++) {
    for (let i = 0; i <= n; i++) {
      const idx = j * size + i,
        u = (2 * i) / n - 1,
        v = (2 * j) / n - 1
      const warp = noise(1.73 * u - 17, 1.61 * v + 4)
      const x = u + 0.145 * warp,
        z = v + 0.135 * noise(1.37 * u + 5, 1.8 * v - 19)
      const fold = noise(2.06 * x + 1, 2.3 * z + 3)
      const seam = noise(6 * x + 2.5 * z, 1.7 * z - x + 9) + fold * 0.24
      const crack = 1 - smooth(0, 0.145, abs(seam))
      const grain = noise(44 * x + 18, 40 * z)
      const coarse = noise(13 * x, 11 * z - 6)
      let a = x * 2.1 + 5,
        b = z * 2.65 - 8,
        gain = 0.49,
        ridges = 0
      for (let k = 0; k < 5; k++) {
        const r = max(0, 1 - abs(noise(a, b)) * 1.17)
        ridges += gain * r * r
        const prev = a
        a = 1.69 * prev - 1.19 * b + 6
        b = 1.19 * prev + 1.69 * b - 3
        gain *= 0.53
      }
      const radial = sqrt(x * x + z * z * 1.09)
      const edge =
        (1 - smooth(0.31, 1.04, radial + 0.06 * fold)) *
        (1 - smooth(0.87, 1, max(abs(u), abs(v))))
      const spine = Math.exp(-3.4 * abs(z + 0.18 * warp + x * 0.14))
      // base 返回实际局部高度。此时不强加岛岸、主脊或二次缩放，细节量级由 height 控制。
      const foundation = base
        ? base(width * u * 0.5, depth * v * 0.5)
        : height *
          (edge * (0.26 + 0.38 * spine + 0.47 * ridges + 0.14 * fold) - 0.084)
      if (!Number.isFinite(foundation))
        throw new RangeError('地形基面须返回有限高度')
      const band = (foundation / height) * 52 + 1.4 * x + 2.75 * z + 1.35 * fold
      const bed = Math.sin(band) + 0.38 * Math.sin(2 * band + 0.4)
      const fault = smooth(-0.085, 0.075, seam) - 0.5
      const chip =
        0.005 * grain +
        0.015 * coarse +
        strata * (0.006 * bed + 0.055 * fault - 0.022 * crack)
      y[idx] =
        foundation +
        detail * height * (base ? chip + 0.08 * (ridges - 0.42) : edge * chip)
      if (!Number.isFinite(y[idx]))
        throw new RangeError('地形高度超出网格浮点范围')
      bedding[idx] = bed
      fissure[idx] = crack
      grains[idx] = grain + 0.6 * coarse
    }
  }

  // 八邻域最陡降向构成无环河网。由分水岭向下游累积汇水量，携沙能力随坡降与流量改变。
  // 每轮更新高程再重新求流向。只作地貌近似，封闭洼地不模拟蓄水溢流。
  function erode() {
    const next = new Int32Array(count),
      queue = new Uint32Array(count)
    const upstream = new Uint8Array(count)
    const water = field(),
      silt = field(),
      grade = field()
    const diagonal = Math.hypot(dx, dz)
    const scale = (144 / n) ** 2
    const limit = height * 0.023 * detail * erosion
    for (let pass = 0; pass < 3; pass++) {
      upstream.fill(0)
      silt.fill(0)
      water.fill(scale)
      for (let i = 0; i < count; i++) {
        const col = i % size,
          row = floor(i / size)
        let best = 0,
          target = -1
        for (let v = row ? -1 : 0; v <= (row < n ? 1 : 0); v++) {
          for (let u = col ? -1 : 0; u <= (col < n ? 1 : 0); u++) {
            const k = i + v * size + u
            const slope = (y[i] - y[k]) / (u && v ? diagonal : u ? dx : dz)
            if (slope > best) {
              best = slope
              target = k
            }
          }
        }
        next[i] = target
        grade[i] = best
        if (target >= 0) upstream[target]++
      }
      let tail = 0
      for (let i = 0; i < count; i++) if (!upstream[i]) queue[tail++] = i
      for (let head = 0; head < tail; head++) {
        const i = queue[head],
          k = next[i]
        const flow = Math.log1p(water[i])
        wet[i] += clamp(flow / 5.5) / 3
        if (k < 0) {
          if (i % size && i % size !== n && i > n && i < count - size)
            y[i] += min(0.22 * limit, silt[i] * 0.18)
          continue
        }
        const drop = y[i] - y[k]
        const capacity = (limit * sqrt(water[i]) * grade[i]) / (0.36 + grade[i])
        const balance = capacity - silt[i]
        const cut =
          balance > 0
            ? min(drop * 0.34, balance * 0.29, limit * flow * 0.28)
            : max(-limit * 0.16, balance * 0.28)
        y[i] -= cut
        silt[k] += silt[i] + cut
        water[k] += water[i]
        if (!--upstream[k]) queue[tail++] = k
      }
      // 邻格间只搬移超过安息坡角的碎屑。同步结算且保留裂隙，减少孤立针峰。
      silt.fill(0)
      const looseness = 0.17 * detail * erosion
      function creep(i, k, spacing) {
        const diff = y[i] - y[k]
        const excess = abs(diff) - spacing * 0.8
        if (excess <= 0) return
        const shift =
          Math.sign(diff) *
          excess *
          looseness *
          (1 - 0.55 * strata * max(fissure[i], fissure[k]))
        silt[i] -= shift
        silt[k] += shift
      }
      for (let i = 0; i < count; i++) {
        if (i % size < n) creep(i, i + 1, dx)
        if (i + size < count) creep(i, i + size, dz)
      }
      for (let i = 0; i < count; i++) y[i] += silt[i]
    }
  }
  if (detail && erosion) erode()

  let minY = Infinity,
    maxY = -Infinity
  for (const h of y) {
    minY = min(minY, h)
    maxY = max(maxY, h)
  }
  // 自然基形以 height 为峰值。自定义地形始终保留自身坐标和高程单位。
  if (!base && maxY > 0) {
    const factor = height / maxY
    for (let i = 0; i < count; i++) y[i] *= factor
    minY = Math.fround(minY * factor)
    maxY = Math.fround(height)
  }
  const range = max(1e-6, maxY - minY)
  const normals = new Float32Array(count * 3),
    colors = new Float32Array(count * 3)
  const tint = new T.Color()
  for (let i = 0; i < count; i++) {
    const col = i % size,
      row = floor(i / size)
    const l = col ? i - 1 : i,
      r = col < n ? i + 1 : i
    const a = row ? i - size : i,
      b = row < n ? i + size : i
    const nx = (y[l] - y[r]) / (dx * (r - l))
    const nz = ((y[a] - y[b]) * size) / (dz * (b - a))
    const up = 1 / sqrt(1 + nx * nx + nz * nz)
    normals[3 * i] = nx * up
    normals[3 * i + 1] = up
    normals[3 * i + 2] = nz * up
    const alt = (y[i] - minY) / range,
      grain = grains[i]
    const band = strata * bedding[i],
      crack = strata * fissure[i]
    const bare = smooth(
      0.1,
      0.48,
      1 - up + alt * 0.18 + grain * 0.075 + crack * 0.12,
    )
    const cover = smooth(
      0.84,
      1.06,
      alt * 0.56 + snow * 0.88 + up * 0.31 + grain * 0.06 - 0.2 * crack,
    )
    const basin = clamp((y[l] + y[r] + y[a] + y[b] - 4 * y[i]) / (dx + dz))
    tint
      .copy(low)
      .lerp(high, smooth(0.18, 0.86, alt + 0.08 * grain))
      .lerp(rock, bare)
      .lerp(ice, snow ? cover * smooth(0, 0.54, up) : 0)
      .multiplyScalar(
        max(
          0.2,
          1.02 +
            grain * 0.14 +
            band * 0.076 -
            0.34 * crack -
            0.21 * basin -
            0.24 * wet[i],
        ),
      )
      .toArray(colors, i * 3)
  }
  function level(step) {
    const cells = n / step,
      row = cells + 1
    const positions = new Float32Array(row * row * 3)
    const normal = step === 1 ? normals : new Float32Array(positions.length),
      color = step === 1 ? colors : new Float32Array(positions.length)
    const uv = new Float32Array(row * row * 2)
    const indices =
      row * row > 65535
        ? new Uint32Array(cells * cells * 6)
        : new Uint16Array(cells * cells * 6)
    let index = 0
    for (let j = 0; j <= cells; j++) {
      for (let i = 0; i <= cells; i++) {
        const k = j * row + i,
          src = (j * size + i) * step
        const u = i / cells,
          v = j / cells
        positions[3 * k] = (u - 0.5) * width
        positions[3 * k + 1] = y[src]
        positions[3 * k + 2] = (v - 0.5) * depth
        if (step > 1) {
          for (let c = 0; c < 3; c++) {
            normal[3 * k + c] = normals[3 * src + c]
            color[3 * k + c] = colors[3 * src + c]
          }
        }
        uv[2 * k] = u
        uv[2 * k + 1] = 1 - v
        if (i < cells && j < cells) {
          indices[index++] = k
          indices[index++] = k + row
          indices[index++] = k + 1
          indices[index++] = k + 1
          indices[index++] = k + row
          indices[index++] = k + row + 1
        }
      }
    }
    const geometry = new T.BufferGeometry()
    geometry.setIndex(new T.BufferAttribute(indices, 1))
    for (const [name, array] of Object.entries({
      position: positions,
      normal,
      color,
      uv,
    }))
      geometry.setAttribute(
        name,
        new T.BufferAttribute(array, name === 'uv' ? 2 : 3),
      )
    return geometry
  }
  const levels = [level(1), level(2), level(4)]
  // 与索引使用同一条对角线。查询采用指定档位实际三角面，越界坐标夹到最近边缘。
  function heightAt(x, z, level = 0) {
    const lod = max(0, min(2, level | 0))
    const cells = n >> lod,
      row = cells + 1
    const u = clamp(x / width + 0.5) * cells,
      v = clamp(z / depth + 0.5) * cells
    const i = min(cells - 1, floor(u)),
      j = min(cells - 1, floor(v))
    const p = levels[lod].attributes.position.array
    const k = (j * row + i) * 3,
      s = row * 3
    const a = (x - p[k]) / (p[k + 3] - p[k]),
      b = (z - p[k + 2]) / (p[k + s + 2] - p[k + 2])
    const fu = clamp(a),
      fv = clamp(b)
    return fu + fv <= 1
      ? p[k + 1] * (1 - fu - fv) + p[k + 4] * fu + p[k + s + 1] * fv
      : p[k + s + 4] * (fu + fv - 1) +
          p[k + s + 1] * (1 - fu) +
          p[k + 4] * (1 - fv)
  }
  return { levels, heightAt, width, depth, height, segments: n, minY, maxY }
}
