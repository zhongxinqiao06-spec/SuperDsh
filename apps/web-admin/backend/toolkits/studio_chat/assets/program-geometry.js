// 仅由隔离的试玩浏览器注入，离线作品的源码、运行库和 CSP 均保持原样。
;(() => {
  if (window === window.top || window.__studioGeometry) return
  const source = new WeakMap()
  const layers = new Map()
  const failures = new Map()
  let seen = 0,
    lights = 0
  const finite = Number.isFinite
  const label = (s) =>
    typeof s === 'string'
      ? s.slice(0, 42).replace(/[^\w\u3400-\u9fff .-]/g, '')
      : ''
  const roles = new Set([
    'primary',
    'solid',
    'terrain',
    'effect',
    'free',
    'anchor',
  ])
  const validId = (n) => Number.isSafeInteger(n) && n >= 0
  function remember(mesh) {
    if (mesh.isLight ? ++lights > 256 : ++seen > 4096) return
    // V8 的首个 srcdoc 帧通常是工厂方法，保留其调用点以定位同一工厂装配的不同部件。
    const lines = Array.from(
      String(new Error().stack).matchAll(/about:srcdoc:(\d+):\d+/g),
      (m) => +m[1],
    )
    if (lines.length) source.set(mesh, lines.slice(0, 3))
  }
  function install(T) {
    if (!T?.WebGLRenderer) return
    for (const key of [
      'Mesh',
      'InstancedMesh',
      'SkinnedMesh',
      'Line',
      'LineSegments',
      'Points',
      'AmbientLight',
      'DirectionalLight',
      'HemisphereLight',
      'PointLight',
      'SpotLight',
      'RectAreaLight',
    ]) {
      if (!T[key]) continue
      T[key] = new Proxy(T[key], {
        construct(target, args, ctor) {
          const item = Reflect.construct(target, args, ctor)
          try {
            remember(item)
          } catch {}
          return item
        },
      })
    }
    // r128 把 render 放在实例上。只记录已渲染到页面画布的场景，忽略水面镜像等离屏 pass。
    T.WebGLRenderer = new Proxy(T.WebGLRenderer, {
      construct(target, args, ctor) {
        const renderer = Reflect.construct(target, args, ctor)
        const render = renderer.render
        renderer.render = function (...args) {
          const [scene, camera] = args
          const primary =
            scene?.isScene &&
            camera?.isCamera &&
            !this.getRenderTarget() &&
            this.domElement.isConnected
          // 在调用前保留场景。内部材质异常可能已提交部分绘制，随后被作品捕获。
          if (primary) {
            layers.delete(scene)
            layers.set(scene, { camera, canvas: this.domElement })
            if (layers.size > 5) layers.delete(layers.keys().next().value)
          }
          try {
            return render.apply(this, args)
          } catch (error) {
            // 不改变调用方异常语义。仅提取发生阶段、简短类型和 srcdoc 行号。
            const pass = primary ? 'screen' : 'offscreen'
            if (!failures.has(pass)) {
              const fault = {
                pass,
                type: 'Error',
                at: '',
                message: '',
                lines: [],
              }
              failures.set(pass, fault)
              try {
                const stack = String(error?.stack).slice(0, 2400)
                fault.type = label(error?.name) || 'Error'
                fault.at = label(stack.match(/\n\s*at ([\w.$]+)/)?.[1])
                fault.message = String(error?.message || '')
                  .slice(0, 110)
                  .replace(/[^A-Za-z0-9 _.$:()'-]/g, '?')
                fault.lines = Array.from(
                  stack.matchAll(/about:srcdoc:(\d+):\d+/g),
                  (m) => +m[1],
                ).slice(0, 10)
              } catch {}
            }
            throw error
          }
        }
        return renderer
      },
    })
  }
  // Studio 赋值位于固定 Three 运行库加载之后、创作脚本之前。安装后恢复普通数据属性。
  if (window.Studio) install(window.THREE)
  else
    Object.defineProperty(window, 'Studio', {
      configurable: true,
      set(value) {
        Object.defineProperty(window, 'Studio', {
          value,
          writable: true,
          configurable: true,
          enumerable: true,
        })
        install(window.THREE)
      },
    })
  function snapshot() {
    const out = {
      scenes: 0,
      meshes: 0,
      vertices: 0,
      instances: 0,
      skipped: 0,
      unsupported: 0,
      truncated: false,
      invalid: [],
      renderFailures: Array.from(failures.values()),
      detail: [],
      environment: {
        tree: [0, 0, 0],
        rock: [0, 0, 0],
        terrain: [0, 0, 0],
        faces: 0,
      },
      surfaces: [],
      nodes: [],
    }
    let budget = 2500000,
      indexBudget = 9000000,
      left = 8192
    const walked = new Set()
    const rigid = new Map()
    const detail = new Map()
    // 顶点位置有效时，错误的颜色插值仍可能使整个物体变黑。只检查实际分量，
    // 不将 HDR 的大于 1、线性负值或全黑的合法材质作为错误。
    function badColor(attr, i) {
      return (
        !finite(attr.getX(i)) ||
        !finite(attr.getY(i)) ||
        !finite(attr.getZ(i)) ||
        (attr.itemSize === 4 && !finite(attr.getW(i)))
      )
    }
    // 单个可见光源的非法强度就能污染整个光照累加。不能根据黑色像素猜测病因。
    // 单独标记真实无效分量，零强度、HDR、高亮和有意的夜景均合法。
    function checkLight(item, group) {
      if (out.invalid.length >= 8) return
      const lines = source.get(item) || []
      const fail = (attribute, index = 0) => {
        out.invalid.push({
          id: item.id,
          parent: item.parent?.id ?? 0,
          group: group.isScene ? 0 : group.id,
          name: label(item.name),
          groupName: label(group.name),
          kind: label(item.type),
          line: lines[0] || 0,
          calls: lines.slice(1),
          attribute,
          index,
        })
      }
      if (!finite(item.intensity)) return fail('lightIntensity')
      for (const key of ['color', 'groundColor']) {
        if (key === 'groundColor' && !item.isHemisphereLight) continue
        const c = item[key]
        const channel = [c?.r, c?.g, c?.b].findIndex((v) => !finite(v))
        if (channel >= 0)
          return fail(
            key === 'color' ? 'lightColor' : 'lightGroundColor',
            channel,
          )
      }
      const position = item.matrixWorld.elements.findIndex((v) => !finite(v))
      if (position >= 0) return fail('lightMatrixWorld', position)
      if (item.isDirectionalLight || item.isSpotLight) {
        const target = item.target?.matrixWorld?.elements
        if (!target) return fail('lightTarget')
        const invalid = target.findIndex((v) => !finite(v))
        if (invalid >= 0) return fail('lightTarget', invalid)
      }
    }
    function check(item, group, inherited) {
      const geo = item.geometry,
        pos = geo?.attributes?.position
      out.meshes++
      if (!pos || !pos.count || pos.isGLBufferAttribute) {
        out.unsupported++
        return
      }
      const data = item.userData || {}
      const role = roles.has(data.studioRole) ? data.studioRole : inherited
      const lines = source.get(item) || []
      const entry = {
        id: item.id,
        parent: item.parent?.id ?? 0,
        group: group.isScene ? 0 : group.id,
        name: label(item.name),
        groupName: label(group.name),
        kind: label(geo.type),
        role,
        attachTo: validId(data.studioAttachTo) ? data.studioAttachTo : null,
        line: lines[0] || 0,
        calls: lines.slice(1),
        count: pos.count,
      }
      const fail = (attribute, index) => {
        if (out.invalid.length < 8)
          out.invalid.push({ ...entry, attribute, index })
      }
      const m = item.matrixWorld.elements
      if (m.length !== 16 || !m.every(finite))
        return fail(
          'matrixWorld',
          m.findIndex((v) => !finite(v)),
        )
      if (!validId(pos.count) || pos.itemSize < 3)
        return fail('positionLayout', 0)
      if (pos.count > budget) {
        out.skipped++
        out.truncated = true
        return
      }
      budget -= pos.count
      out.vertices += pos.count
      const index = geo.index
      if (item.isMesh && validId(pos.count) && validId(index?.count ?? 0)) {
        const faces = Math.floor((index?.count ?? pos.count) / 3)
        const copies =
          item.isInstancedMesh && validId(item.count) ? item.count : 1
        // 统计实际参与该机位的网格和实例。标记只作分类提示，不作为画质合格凭据。
        const meta = data.studioEnvironment
        if (
          meta &&
          ['tree', 'rock', 'terrain'].includes(meta.kind) &&
          validId(meta.level) &&
          meta.level < 3 &&
          copies <= 100000
        ) {
          out.environment[meta.kind][meta.level] += copies
          out.environment.faces += faces * copies
        }
        const previous = detail.get(geo)
        if (previous) previous.copies += copies
        else detail.set(geo, { ...entry, faces, copies })
      }
      if (index) {
        if (!validId(index.count) || index.itemSize !== 1)
          return fail('indexLayout', 0)
        if (index.count > indexBudget) out.truncated = true
        else {
          indexBudget -= index.count
          for (let i = 0; i < index.count; i++) {
            const v = index.getX(i)
            if (!validId(v) || v >= pos.count) return fail('index', i)
          }
        }
      }
      const normal = geo.attributes.normal,
        uv = geo.attributes.uv,
        color = geo.attributes.color
      const readable = (attr) =>
        attr &&
        !attr.isGLBufferAttribute &&
        (attr.itemSize === 3 || attr.itemSize === 4)
      // 自定义着色器可以把 color 定义成其他宽度，实例属性也不对应顶点序号。
      const perVertex =
        readable(color) &&
        !color.isInstancedBufferAttribute &&
        !color.data?.isInstancedInterleavedBuffer
      if (color && !perVertex) out.truncated = true
      let x0 = Infinity,
        y0 = Infinity,
        z0 = Infinity,
        x1 = -Infinity,
        y1 = -Infinity,
        z1 = -Infinity
      const axes = Array.from({ length: 12 }, (_, i) =>
        i % 2 ? -Infinity : Infinity,
      )
      function project(j, d) {
        if (d < axes[j]) axes[j] = d
        if (d > axes[j + 1]) axes[j + 1] = d
      }
      // 从点集直接求世界空间投影。局部包围盒旋转后再投影会隐藏细长零件的真实间距。
      for (let i = 0; i < pos.count; i++) {
        const a = pos.getX(i),
          b = pos.getY(i),
          c = pos.getZ(i)
        if (!finite(a) || !finite(b) || !finite(c)) return fail('position', i)
        if (
          normal &&
          i < normal.count &&
          !normal.isGLBufferAttribute &&
          (!finite(normal.getX(i)) ||
            !finite(normal.getY(i)) ||
            !finite(normal.getZ(i)))
        )
          return fail('normal', i)
        if (
          uv &&
          i < uv.count &&
          !uv.isGLBufferAttribute &&
          (!finite(uv.getX(i)) || !finite(uv.getY(i)))
        )
          return fail('uv', i)
        if (perVertex && i < color.count && badColor(color, i))
          return fail('color', i)
        const x = m[0] * a + m[4] * b + m[8] * c + m[12]
        const y = m[1] * a + m[5] * b + m[9] * c + m[13]
        const z = m[2] * a + m[6] * b + m[10] * c + m[14]
        if (!finite(x) || !finite(y) || !finite(z))
          return fail('worldPosition', i)
        x0 = Math.min(x0, x)
        y0 = Math.min(y0, y)
        z0 = Math.min(z0, z)
        x1 = Math.max(x1, x)
        y1 = Math.max(y1, y)
        z1 = Math.max(z1, z)
        project(0, x + y)
        project(2, x - y)
        project(4, x + z)
        project(6, x - z)
        project(8, y + z)
        project(10, y - z)
      }
      // 共享网格只核实一次基础属性和实际实例矩阵，不把未展开实例或顶点着色器变形误判成悬空。
      if (item.isInstancedMesh) {
        const attr = item.instanceMatrix,
          n = item.count
        if (!validId(n) || n > attr.count) return fail('instanceCount', 0)
        const take = Math.min(n, Math.floor(budget / 16))
        budget -= take * 16
        out.instances += take
        if (take < n) out.truncated = true
        for (let i = 0; i < take * 16; i++)
          if (!finite(attr.array[i]))
            return fail('instanceMatrix', Math.floor(i / 16))
        const colors = item.instanceColor
        if (readable(colors)) {
          if (colors.count < n) return fail('instanceColor', colors.count)
          for (let i = 0; i < take; i++)
            if (badColor(colors, i)) return fail('instanceColor', i)
        }
      }
      const mats = Array.isArray(item.material)
        ? item.material
        : [item.material]
      if (
        item.isInstancedMesh ||
        !item.isMesh ||
        item.isSkinnedMesh ||
        item.morphTargetInfluences?.some(Boolean) ||
        pos.normalized ||
        mats.some((mat) => mat?.isShaderMaterial || mat?.displacementMap)
      ) {
        out.unsupported++
        return
      }
      if (out.nodes.length >= 1024) {
        out.truncated = true
        return
      }
      rigid.set(item.id, item)
      out.nodes.push({
        ...entry,
        lo: [x0, y0, z0],
        hi: [x1, y1, z1],
        axes: axes.map((x) => x * Math.SQRT1_2),
      })
    }
    for (const [scene, { camera, canvas }] of Array.from(layers).reverse()) {
      if (!canvas.isConnected) continue
      out.scenes++
      const start = out.nodes.length
      const pending = [[scene, scene, 'solid']]
      while (pending.length) {
        if (--left < 0) {
          out.truncated = true
          break
        }
        const [item, parentGroup, role] = pending.pop()
        if (walked.has(item) || !item.visible) continue
        walked.add(item)
        const ownRole = item.userData?.studioRole
        const nextRole = roles.has(ownRole) ? ownRole : role
        const group =
          item !== scene &&
          item.children.length &&
          (item.name || parentGroup === scene)
            ? item
            : parentGroup
        if (item.isLight && item.layers.test(camera.layers)) {
          try {
            checkLight(item, parentGroup)
          } catch {
            out.skipped++
          }
        }
        if (
          (item.isMesh || item.isLine || item.isPoints) &&
          item.layers.test(camera.layers) &&
          item.material?.visible !== false
        ) {
          try {
            check(item, parentGroup, nextRole)
          } catch {
            out.skipped++
          }
        }
        const count = Math.min(
          item.children.length,
          Math.max(0, left - pending.length),
        )
        if (count < item.children.length) out.truncated = true
        for (let i = count - 1; i >= 0; i--)
          pending.push([item.children[i], group, nextRole])
      }
      // 只取所测场景的点。叠加层和反射场景不能与主相机混用。
      if (
        !out.sight &&
        (camera.isPerspectiveCamera || camera.isOrthographicCamera) &&
        out.nodes.length > start
      ) {
        try {
          out.sight = window.__studioSight(
            camera,
            out.nodes.slice(start),
            rigid,
          )
        } catch {
          out.truncated = true
        }
      }
    }
    // 面数只供分配细节参考，统计基础网格与复用次数，不推定屏幕质量。
    const large = Array.from(detail.values()).sort((a, b) => b.faces - a.faces)
    out.detail = large.slice(0, 3)
    const frequent = large
      .filter((v) => v.copies > 1)
      .sort((a, b) => b.copies - a.copies)[0]
    if (frequent && !out.detail.includes(frequent)) out.detail.push(frequent)

    // 仅将明确要求连接的小件的完整面片送交精查，永不以截断后的点云判分离。
    let quota = 1800
    const sent = new Set()
    for (const node of out.nodes) {
      if (node.attachTo === null || !rigid.has(node.attachTo)) continue
      for (const id of [node.id, node.attachTo]) {
        if (sent.has(id) || out.surfaces.length >= 12) continue
        const mesh = rigid.get(id)
        const { index, attributes } = mesh.geometry
        const length = index?.count ?? attributes.position.count
        if (!length || length % 3 || length > quota * 3) continue
        quota -= length / 3
        const points = [],
          v = new window.THREE.Vector3()
        for (let i = 0; i < length; i++) {
          v.fromBufferAttribute(
            attributes.position,
            index ? index.getX(i) : i,
          ).applyMatrix4(mesh.matrixWorld)
          points.push(v.x, v.y, v.z)
        }
        out.surfaces.push({ id, points })
        sent.add(id)
      }
    }
    return out
  }
  Object.defineProperty(window, '__studioGeometry', { value: snapshot })
})()
