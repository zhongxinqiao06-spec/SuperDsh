// 与场景主题和相机路径无关。各档在构造时生成，运行中只换可见网格和实例矩阵。
function studioEnvironment(T, noise) {
  const finite = (v, fallback) => (Number.isFinite(v) ? v : fallback)
  const bounded = (n, lo, hi) => Math.min(hi, Math.max(n, lo))
  const seedOf = (o) => finite(o.seed, 1) | 0
  const palette = (c) =>
    c?.isColor ? c.clone() : new T.Color(c).convertSRGBToLinear()
  function random(seed) {
    let n = seed >>> 0
    return () => {
      n = (Math.imul(n, 1664525) + 1013904223) >>> 0
      return n / 4294967296
    }
  }

  // 分层岩石的同源闭合表面。投影到不同倾角的节理，沿层面形成软硬交错的台阶。
  function rockGeometry(o = {}, level = 0) {
    const rand = random(seedOf(o)),
      k = rand() * 73
    const strata = bounded(finite(o.strata, 0.68), 0, 1)
    const erosion = bounded(finite(o.erosion, 0.58), 0, 1)
    const snow = bounded(finite(o.snow, 0), 0, 1)
    const low = palette(o.rock ?? 0x72685f),
      high = palette(o.high ?? 0xb8a795)
    const cap = palette(o.snowColor ?? 0xeff9ff)
    const tilt = rand() * 0.65 - 0.32,
      angle = rand() * 6.283
    const ca = Math.cos(angle),
      sa = Math.sin(angle)
    const geo = new T.IcosahedronGeometry(1, [10, 4, 1][level] ?? 10)
    const pos = geo.attributes.position
    const colors = new T.BufferAttribute(new Float32Array(pos.count * 3), 3)
    const v = new T.Vector3(),
      color = new T.Color()
    const profile = bounded(finite(o.aspect, 0.8), 0.18, 4)
    for (let i = 0; i < pos.count; i++) {
      v.fromBufferAttribute(pos, i).normalize()
      const { x, y, z } = v
      const u = x * ca + z * sa,
        w = -x * sa + z * ca
      const grain = noise(k + u * 6 + y, w * 6 - y * 3)
      const height = y + u * tilt + 0.075 * noise(u * 4 + k, w * 3)
      const bed = height * 5.6 + k
      const layer = Math.sin(bed * 6.283)
      const cleft =
        1 - Math.abs(Math.sin((w * 0.92 + u * 0.32 + height * 0.18) * 6 + k))
      const block = Math.pow(
        Math.abs(u) ** 4 + Math.abs(w) ** 4 + Math.abs(y) ** 4,
        -0.25,
      )
      const rough = 0.27 * noise(k + u * 1.6 + w, y * 1.7 + w) - 0.14
      const r =
        block *
        (0.94 +
          rough +
          0.047 * strata * layer -
          erosion * 0.16 * cleft ** 5 +
          0.067 * erosion * (grain - 0.5))
      const dy = y * r - 0.022 * strata * layer
      pos.setXYZ(i, x * r + 0.11 * dy, dy * profile, z * r * 0.83)
      const tone = bounded(
        0.38 +
          0.22 * strata * layer +
          0.44 * (grain - 0.5) +
          0.23 * y -
          0.2 * cleft,
        0,
        1,
      )
      color
        .copy(low)
        .lerp(high, tone)
        .multiplyScalar(0.78 + 0.24 * y + 0.21 * grain)
      color.lerp(
        cap,
        bounded((height + 0.16 * grain - 1.15 + snow * 1.5) * 9, 0, 1) *
          snow ** 0.3,
      )
      colors.setXYZ(i, color.r, color.g, color.b)
    }
    geo.setAttribute('color', colors)
    geo.computeVertexNormals()
    return geo
  }

  // 使用投影尺寸而非固定米数，兼顾窄视角、正交镜头、世界缩放与镜头内外反复移动。
  const eye = new T.Vector3(),
    origin = new T.Vector3(),
    pivot = new T.Vector3()
  const viewport = () =>
    Math.max(1, typeof innerHeight === 'number' ? innerHeight : 720)
  function projection(camera) {
    eye.setFromMatrixPosition(camera.matrixWorld)
    return Math.abs(camera.projectionMatrix.elements[5]) * viewport() * 0.5
  }
  function rank(pixels, before, near, mid) {
    // 双向迟滞，镜头停在分界线时不交替闪烁。
    if (pixels > near * (before === 0 ? 0.84 : 1)) return 0
    return pixels > mid * (before <= 1 ? 0.84 : 1) ? 1 : 2
  }
  let grainMap
  function beddingMap() {
    // 水平层面与不连续裂隙叠加。周期采样和多级纹理使细节在远处自然消退。
    if (grainMap) return grainMap
    const n = 256,
      data = new Uint8Array(n * n * 4)
    function tile(x, y, k) {
      const u = x * k,
        v = y * k
      return (
        (1 - y) * ((1 - x) * noise(u, v) + x * noise(u - k, v)) +
        y * ((1 - x) * noise(u, v - k) + x * noise(u - k, v - k))
      )
    }
    for (let i = 0; i < n * n; i++) {
      const u = (i % n) / n,
        v = Math.floor(i / n) / n
      const coarse = tile(u, v, 5),
        sand = tile(u, v, 93),
        vein = tile(u, v, 17)
      const band = v * 17 + coarse * 1.45 + vein * 0.28
      const seam = Math.exp(-Math.abs(Math.sin(band * 3.14159)) * 9)
      const grain =
        0.54 + 0.34 * (coarse - 0.5) + 0.48 * (vein - 0.5) + 0.45 * (sand - 0.5)
      data[i * 4] = bounded(255 * grain, 0, 255)
      data[i * 4 + 1] = bounded(
        255 * (0.58 + 0.14 * Math.sin(band * 6.28318) - 0.47 * seam),
        0,
        255,
      )
      data[i * 4 + 2] = bounded(255 * sand, 0, 255)
      data[i * 4 + 3] = 255
    }
    grainMap = new T.DataTexture(data, n, n, T.RGBAFormat)
    grainMap.wrapS = grainMap.wrapT = T.RepeatWrapping
    grainMap.generateMipmaps = true
    grainMap.minFilter = T.LinearMipmapLinearFilter
    grainMap.magFilter = T.LinearFilter
    grainMap.needsUpdate = true
    return grainMap
  }
  function makeMaterial(o, foliage, span = 6) {
    if (o.material) return o.material
    const mat = new T.MeshStandardMaterial({
      vertexColors: true,
      roughness: 0.9,
      side: foliage ? T.DoubleSide : T.FrontSide,
    })
    if (foliage || o.detail === 0) return mat
    const texture = beddingMap()
    mat.onBeforeCompile = (s) => {
      s.uniforms.uBed = { value: texture }
      s.uniforms.uScale = { value: 6 / Math.max(0.001, span) }
      s.uniforms.uSeam = { value: bounded(finite(o.strata, 0.6), 0, 1) }
      s.vertexShader =
        'varying vec3 vBed; uniform float uScale;\n' +
        s.vertexShader.replace(
          '#include <begin_vertex>',
          '#include <begin_vertex>\nvBed=position*uScale;',
        )
      s.fragmentShader =
        'varying vec3 vBed; uniform sampler2D uBed; uniform float uSeam;\n' +
        s.fragmentShader.replace(
          '#include <color_fragment>',
          `#include <color_fragment>
        vec3 grit=texture2D(uBed,vBed.xz+vBed.y*vec2(.37,.23)).rgb;
        vec2 axis=vec2(dot(vBed.xz,vec2(.73,-.47)),vBed.y+.11*vBed.x-.08*vBed.z+.04*grit.x);
        vec3 seam=texture2D(uBed,axis).rgb;
        diffuseColor.rgb*=max(.25,1.+.49*(grit.r-.53)+.33*(seam.r-.53)+.24*(grit.b-.5)+uSeam*(seam.g-.54));`,
        )
    }
    return mat
  }
  function tag(mesh, kind, level, o) {
    mesh.name = (o.name || kind) + ' L' + level
    mesh.userData.studioRole = 'terrain'
    mesh.userData.studioEnvironment = { kind, level }
    mesh.receiveShadow = o.receiveShadow !== false
    mesh.castShadow =
      level < 2 && (o.castShadow ?? (kind !== 'terrain' && level === 0))
  }

  // 三档整体物件。地形按相机与地块最近点估算；飞越边缘时仍保留脚下的细分。
  function single(levels, o, kind, size) {
    const lod = new T.LOD(),
      mat = makeMaterial(o, kind === 'tree', size)
    lod.position.set(finite(o.x, 0), finite(o.y, 0), finite(o.z, 0))
    lod.rotation.y = finite(o.yaw, 0)
    if (kind !== 'terrain')
      lod.scale.setScalar(Math.max(0.001, finite(o.height ?? o.size, 1)))
    lod.name = o.name || kind
    lod.level = 0
    levels.forEach((g, i) => {
      g.computeBoundingSphere()
      const mesh = new T.Mesh(g, mat)
      tag(mesh, kind, i, o)
      mesh.visible = i === 0
      lod.addLevel(mesh, i * size)
    })
    const bounds = new T.Box3()
    levels[0].computeBoundingBox()
    lod.update = function (camera) {
      const factor = projection(camera)
      const scale = this.matrixWorld.getMaxScaleOnAxis()
      bounds.copy(levels[0].boundingBox).applyMatrix4(this.matrixWorld)
      const distance = camera.isOrthographicCamera
        ? 1
        : Math.max(0.001, bounds.distanceToPoint(eye))
      const px =
        ((factor * scale * size) / distance) *
        bounded(finite(o.quality, 1), 0.1, 4)
      const n =
        kind === 'terrain'
          ? rank(px, this.level, 330, 88)
          : rank(px, this.level, 86, 18)
      this.level = n
      this.levels.forEach(({ object }, i) => {
        object.visible = i === n
      })
    }
    lod.getCurrentLevel = () => lod.level
    return lod
  }

  function terrain(scene, options = {}) {
    const data = studioRelief(options)
    const land = single(
      data.levels,
      options,
      'terrain',
      Math.max(data.width, data.depth),
    )
    const local = new T.Vector3()
    // heightAt 使用世界坐标，支持平移、缩放和绕 Y 轴旋转。局部高度另行提供给建模者。
    land.heightAt = (x, z, level = land.level) => {
      land.updateWorldMatrix(true, false)
      local.set(x, 0, z).applyMatrix4(inverse.copy(land.matrixWorld).invert())
      local.y = data.heightAt(local.x, local.z, level)
      return local.applyMatrix4(land.matrixWorld).y
    }
    const inverse = new T.Matrix4()
    land.relief = data
    scene.add(land)
    return land
  }
  function tree(o = {}) {
    return single(
      [0, 1, 2].map((i) => studioTreeGeometry(o, i)),
      o,
      'tree',
      1,
    )
  }

  // 每个物种变体每档一个批次，单体按屏幕大小独立分档。相机外的实例不占绘制预算。
  function scatter(scene, options, kind) {
    const o = options || {},
      points = o.points || []
    if (!Array.isArray(points) || points.length > 100000)
      throw new RangeError('expected points array (up to 100000)')
    const count = points.length,
      rand = random(seedOf(o))
    const variants = Math.min(
      count,
      bounded(Math.round(finite(o.variants, 3)), 1, 8),
    )
    const mat = makeMaterial(o, kind === 'tree')
    const batch = new T.LOD()
    batch.name = o.name || kind + ' scatter'
    const groups = Array.from({ length: variants }, () => ({
      items: [],
      meshes: [],
    }))
    const ground =
      typeof o.ground === 'function' ? { heightAt: o.ground } : o.ground
    let needsGround = false
    for (let i = 0; i < count; i++) {
      const p = points[i]
      const [x, y, z, h, yaw] = Array.isArray(p)
        ? p
        : [p.x, p.y, p.z, p.height ?? p.size, p.yaw]
      if (!Number.isFinite(x) || !Number.isFinite(z))
        throw new TypeError('point requires finite x,z')
      const scale = Math.max(0.001, finite(h, finite(o.height ?? o.size, 1)))
      const follow = y == null && !!ground
      if (y != null && !Number.isFinite(y))
        throw new TypeError('point requires finite y or null')
      if (follow) {
        if (typeof ground.heightAt !== 'function')
          throw new TypeError('ground requires heightAt(x,z)')
        needsGround = true
      }
      groups[i % variants].items.push({
        x,
        y: finite(y, 0),
        z,
        scale,
        yaw: finite(yaw, rand() * 2 * Math.PI),
        shade: 0.8 + rand() * 0.36,
        follow,
        level: 3,
      })
    }
    const make = kind === 'tree' ? studioTreeGeometry : rockGeometry
    groups.forEach(({ items, meshes }, j) => {
      const recipe = { ...o, seed: seedOf(o) + j * 7919 }
      for (let i = 0; i < 3; i++) {
        const mesh = new T.InstancedMesh(make(recipe, i), mat, items.length)
        tag(mesh, kind, i, o)
        mesh.frustumCulled = false
        // r128 首次 setColorAt 按当前 count 分配，裁到零实例之前先按完整容量分配。
        mesh.instanceColor = new T.InstancedBufferAttribute(
          new Float32Array(items.length * 3),
          3,
        )
        mesh.instanceColor.setUsage(T.DynamicDrawUsage)
        mesh.count = 0
        mesh.visible = false
        mesh.instanceMatrix.setUsage(T.DynamicDrawUsage)
        batch.add(mesh)
        meshes.push(mesh)
      }
    })
    const frustum = new T.Frustum(),
      sphere = new T.Sphere()
    const tmp = new T.Matrix4(),
      shade = new T.Color(),
      inverse = new T.Matrix4()
    const quality = bounded(finite(o.quality, 1), 0.1, 4)
    let sampled = false,
      lastLevel,
      lastVersion,
      lastTransform
    const lastGround = new T.Matrix4(),
      lastBatch = new T.Matrix4()
    batch.update = function (camera) {
      const factor = projection(camera) * quality
      const scale = this.matrixWorld.getMaxScaleOnAxis()
      inverse.copy(this.matrixWorld).invert()
      frustum.setFromProjectionMatrix(
        tmp.multiplyMatrices(
          camera.projectionMatrix,
          camera.matrixWorldInverse,
        ),
      )
      // 自定义高度场只须提供 heightAt。矩阵仅对 Three.js 对象存在。
      // 固定高度不读地形，动态高度场可递增 version 刷新，无需每帧重采整片森林。
      const transform =
        needsGround && ground.matrixWorld?.isMatrix4 ? ground.matrixWorld : null
      const follow =
        needsGround &&
        (!sampled ||
          lastLevel !== ground.level ||
          lastVersion !== ground.version ||
          lastTransform !== transform ||
          (transform && !lastGround.equals(transform)) ||
          !lastBatch.equals(this.matrixWorld))
      for (const { meshes, items } of groups) {
        for (const mesh of meshes) mesh.count = 0
        for (const item of items) {
          const { x, z, yaw } = item,
            h = item.scale
          origin.set(x, item.y, z).applyMatrix4(this.matrixWorld)
          if (item.follow && follow) {
            origin.y = ground.heightAt(origin.x, origin.z)
            if (!Number.isFinite(origin.y))
              throw new RangeError(
                'ground.heightAt must return a finite height',
              )
            item.y = pivot.copy(origin).applyMatrix4(inverse).y
          }
          const height = h * scale
          sphere.center.copy(origin)
          sphere.radius =
            height *
            (kind === 'tree' ? 1.45 : Math.max(2, finite(o.aspect, 1) * 1.6))
          if (!frustum.intersectsSphere(sphere)) continue
          const dist = camera.isOrthographicCamera
            ? 1
            : Math.max(eye.distanceTo(origin), 0.001)
          const px = (height * factor) / dist
          if (px < 0.65) continue
          item.level = rank(px, item.level, 92, 21)
          const mesh = meshes[item.level]
          tmp
            .makeRotationY(yaw)
            .scale(pivot.setScalar(h))
            .setPosition(x, item.y, z)
          mesh.setMatrixAt(mesh.count, tmp)
          mesh.setColorAt(mesh.count, shade.setScalar(item.shade))
          mesh.count++
        }
        for (const mesh of meshes) {
          mesh.visible = mesh.count > 0
          if (mesh.visible) {
            mesh.instanceMatrix.needsUpdate = true
            mesh.instanceColor.needsUpdate = true
          }
        }
      }
      // 采样完整成功后才写缓存，异常后下次渲染仍可重试。
      if (follow) {
        lastLevel = ground.level
        lastVersion = ground.version
        lastTransform = transform
        if (transform) lastGround.copy(transform)
        lastBatch.copy(this.matrixWorld)
        sampled = true
      }
    }
    scene.add(batch)
    return batch
  }
  return {
    terrain,
    tree,
    rockGeometry,
    treeGeometry: studioTreeGeometry,
    relief: studioRelief,
    forest: (scene, o) => scatter(scene, o, 'tree'),
    rocks: (scene, o) => scatter(scene, o, 'rock'),
  }
}
