// 仅供隔离试玩页取证。固定网格上的最近命中不是整屏面积，也不单独证明穿模。
;(() => {
  if (window.__studioSight) return

  function sampleRays(T, camera) {
    const projection = new T.Matrix4().copy(camera.projectionMatrix).invert()
    const world = camera.matrixWorld
    const view = new T.Matrix4().copy(world).invert().elements
    const rays = []
    // 从中心向两侧抽样，覆盖中央约六成视野。反投影保留镜头偏移、宽高比与缩放。
    for (const y of [0, -0.32, 0.32, -0.64, 0.64]) {
      for (const x of [0, -0.3, 0.3, -0.6, 0.6]) {
        const p = new T.Vector3(x, y, 0).applyMatrix4(projection)
        if (![p.x, p.y, p.z].every(Number.isFinite)) return null
        const origin = camera.isPerspectiveCamera
          ? new T.Vector3()
          : new T.Vector3(p.x, p.y, 0)
        const direction = camera.isPerspectiveCamera
          ? p
          : new T.Vector3(0, 0, -1)
        origin.applyMatrix4(world)
        direction.transformDirection(world)
        // near/far 是相机前向深度。斜射线沿单位世界距离推进的深度更小。
        const rate = -(
          view[2] * direction.x +
          view[6] * direction.y +
          view[10] * direction.z
        )
        if (!Number.isFinite(rate) || rate <= 0) return null
        const ray = new T.Ray(origin, direction)
        const near = Math.max(0, camera.near / rate)
        rays.push({
          ray,
          near,
          start: ray.at(near, new T.Vector3()),
          far: camera.far / rate,
          id: null,
          distance: Infinity,
        })
      }
    }
    return rays
  }

  // 只统计可确认的不透明填充面。裁切、透明、深度覆盖及着色器变形不能由本地三角形可靠推断。
  function opaque(T, mat) {
    return (
      mat?.visible &&
      mat.colorWrite &&
      mat.depthTest &&
      mat.depthWrite &&
      (mat.depthFunc === T.LessEqualDepth || mat.depthFunc === T.LessDepth) &&
      !mat.transparent &&
      mat.opacity === 1 &&
      !mat.alphaTest &&
      !mat.alphaMap &&
      !mat.wireframe &&
      !mat.stencilWrite &&
      !mat.clippingPlanes?.length &&
      !mat.isShadowMaterial &&
      !mat.isShaderMaterial &&
      !mat.displacementMap
    )
  }

  function measure(camera, nodes, rigid) {
    const T = window.THREE
    if (
      !T ||
      (!camera?.isPerspectiveCamera && !camera?.isOrthographicCamera) ||
      !(camera.far > camera.near) ||
      !Number.isFinite(camera.near)
    )
      return null
    const rays = sampleRays(T, camera)
    if (!rays) return null
    const box = new T.Box3()
    const point = new T.Vector3()
    const candidates = []
    let limited = nodes.length > 1024
    for (const node of nodes.slice(0, 1024)) {
      if (node.role === 'effect') continue
      const mesh = rigid.get(node.id)
      if (!mesh || mesh.visible === false) continue
      // 使用本次采集的世界包围盒做粗筛，不读取或生成作品自己的包围体。
      box.min.fromArray(node.lo)
      box.max.fromArray(node.hi)
      const active = []
      let depth = Infinity
      for (const item of rays) {
        let entry = item.near
        if (!box.containsPoint(item.start)) {
          if (!item.ray.intersectBox(box, point)) continue
          entry = item.ray.origin.distanceTo(point)
          if (entry < item.near || entry > item.far) continue
        }
        active.push({ item, entry })
        depth = Math.min(depth, entry)
      }
      if (active.length)
        candidates.push({
          mesh,
          active,
          depth,
          size: box.getSize(point).lengthSq(),
        })
    }
    // 先验证眼点附近的小构件，避免地表等覆盖相机的大包围盒耗尽预算。
    candidates.sort((a, b) => a.depth - b.depth || a.size - b.size)
    const a = new T.Vector3(),
      b = new T.Vector3(),
      c = new T.Vector3()
    const inverse = new T.Matrix4(),
      local = new T.Ray()
    let budget = 480000
    for (const { mesh, active } of candidates) {
      const geo = mesh.geometry
      const pos = geo.attributes.position
      const index = geo.index
      const length = index?.count ?? pos.count
      const first = geo.drawRange.start
      const end = Math.min(length, first + geo.drawRange.count)
      const multi = Array.isArray(mesh.material)
      const groups = multi ? geo.groups : [{ start: 0, count: length }]
      if (groups.length > 64) limited = true
      inverse.copy(mesh.matrixWorld)
      if (!inverse.determinant()) {
        limited = true
        continue
      }
      inverse.invert()
      for (const group of groups.slice(0, 64)) {
        const mat = multi ? mesh.material[group.materialIndex] : mesh.material
        if (!opaque(T, mat)) continue
        const start = Math.max(first, group.start)
        const stop = Math.min(end, group.start + group.count)
        if (stop - start < 3) continue
        if (!Number.isSafeInteger(start) || !Number.isSafeInteger(stop)) {
          limited = true
          continue
        }
        const back = mat.side === T.BackSide
        const cull = mat.side !== T.DoubleSide
        for (const { item, entry } of active) {
          if (entry >= item.distance) continue
          const count = Math.floor((stop - start) / 3)
          if (count > budget) {
            limited = true
            continue
          }
          budget -= count
          // 逆变换射线使绕序与局部材质一致，兼容镜像缩放。命中点变回世界坐标再比较深度。
          local.copy(item.ray).applyMatrix4(inverse)
          for (let i = start; i + 2 < stop; i += 3) {
            a.fromBufferAttribute(pos, index ? index.getX(i) : i)
            b.fromBufferAttribute(pos, index ? index.getX(i + 1) : i + 1)
            c.fromBufferAttribute(pos, index ? index.getX(i + 2) : i + 2)
            if (
              !local.intersectTriangle(
                back ? c : a,
                b,
                back ? a : c,
                cull,
                point,
              )
            )
              continue
            const d = point
              .applyMatrix4(mesh.matrixWorld)
              .distanceTo(item.ray.origin)
            if (d >= item.near && d <= item.far && d < item.distance) {
              item.id = mesh.id
              item.distance = d
            }
          }
        }
      }
    }
    const nearest = new Map()
    let hits = 0
    for (const { id, distance } of rays) {
      if (id === null) continue
      hits++
      const row = nearest.get(id) ?? { id, distance, count: 0 }
      row.distance = Math.min(row.distance, distance)
      row.count++
      nearest.set(id, row)
    }
    const center = rays[0].id
    const top = Array.from(nearest.values())
      .sort(
        (a, b) =>
          Number(b.id === center) - Number(a.id === center) ||
          b.count - a.count ||
          a.distance - b.distance,
      )
      .slice(0, 3)
    return { hits, rays: rays.length, limited, center, nearest: top }
  }

  Object.defineProperty(window, '__studioSight', {
    value(camera, nodes, rigid) {
      try {
        return measure(camera, nodes, rigid)
      } catch {
        // 无法采样与视线内无命中必须分开，取证异常也不能打断作品运行。
        return null
      }
    },
  })
})()
