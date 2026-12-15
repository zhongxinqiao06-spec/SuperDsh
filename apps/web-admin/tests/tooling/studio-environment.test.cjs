const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { test } = require('node:test')
const { createHash } = require('node:crypto')
const vm = require('node:vm')

// 按实际封包清单加载本地运行库。测试只构造几何与调用相机更新，不模拟渲染器。
const toolkit = join(__dirname, '../../backend/toolkits/studio_chat')
const source = (name) => readFileSync(join(toolkit, 'assets', name), 'utf8')
const packed = readFileSync(join(toolkit, 'program_pack.py'), 'utf8')
const list = packed.match(/^_HELPERS\s*=\s*\(([^)]*)\)/m)[1]
const helpers = Array.from(list.matchAll(/["']([\w-]+\.js)["']/g), (m) =>
  source(m[1]),
)
const runtime = vm.createContext({ innerHeight: 720 })
vm.runInContext(source('three-r128.min.js'), runtime)
const T = runtime.THREE
const Studio = vm.runInContext(
  '(function(root){\n' + helpers.join('\n;\n') + '\n;return Studio\n})(null)',
  runtime,
)

function close(actual, expected, tolerance = 1e-5) {
  assert.ok(
    Math.abs(actual - expected) <= tolerance,
    actual + ' 与 ' + expected + ' 不符',
  )
}

function digest(geometry, key = 'position') {
  return createHash('sha256')
    .update(geometry.getAttribute(key).array)
    .digest('hex')
}

// 包围体、索引和属性均来自实际 Three.js。空网格或无有效法线的退化网格不能视作通过。
function checkMesh(g) {
  assert.ok(g.isBufferGeometry)
  const { position, normal, color } = g.attributes
  assert.ok(position.count > 3)
  for (const attr of [position, normal, color]) {
    assert.equal(attr.itemSize, 3)
    assert.equal(attr.count, position.count)
    assert.ok(attr.array.every(Number.isFinite))
  }
  if (g.index)
    assert.ok(g.index.array.every((k) => k >= 0 && k < position.count))
  const vertices = g.index?.count ?? position.count
  assert.equal(vertices % 3, 0)
  const v = new T.Vector3()
  for (let i = 0; i < normal.count; i++)
    close(v.fromBufferAttribute(normal, i).lengthSq(), 1)
  g.computeBoundingBox()
  g.computeBoundingSphere()
  assert.ok(
    Number.isFinite(g.boundingSphere.radius) && g.boundingSphere.radius > 0,
  )
  return vertices / 3
}

function decreasing(counts) {
  assert.equal(counts.length, 3)
  assert.ok(counts[0] > counts[1] && counts[1] > counts[2] && counts[2] > 0)
}

test('加载封包指定的 Three.js 及全套工具，无需 DOM 或外部资源', () => {
  assert.equal(T.REVISION, '128')
  for (const name of [
    'treeGeometry',
    'tree',
    'terrain',
    'forest',
    'relief',
    'rocks',
    'rockGeometry',
  ])
    assert.equal(typeof Studio[name], 'function')
})

test('三种树形均有分层枝冠，三档根部、高度与冠幅一致，同种子可复现', () => {
  const crown = {}
  for (const form of ['broadleaf', 'conifer', 'palm']) {
    const opts = { seed: 777, form }
    const widths = [],
      counts = []
    crown[form] = []
    for (let lod = 0; lod < 3; lod++) {
      const g = Studio.treeGeometry(opts, lod),
        copy = Studio.treeGeometry(opts, lod)
      counts.push(checkMesh(g))
      assert.equal(digest(g), digest(copy))
      assert.equal(digest(g, 'color'), digest(copy, 'color'))
      assert.notEqual(
        digest(g),
        digest(Studio.treeGeometry({ ...opts, seed: 778 }, lod)),
      )
      close(g.boundingBox.min.y, 0)
      close(g.boundingBox.max.y, 1)
      widths.push(g.boundingBox.max.x - g.boundingBox.min.x)
      // 以偏离主轴的第一层宽枝高度区分低枝针叶、阔叶和高冠棕榈，防止物种只换色。
      const p = g.attributes.position
      let first = 1
      for (let i = 0; i < p.count; i++)
        if (Math.hypot(p.getX(i), p.getZ(i)) > 0.15)
          first = Math.min(first, p.getY(i))
      crown[form].push(first)
    }
    decreasing(counts)
    assert.ok(Math.min(...widths) > 0.72 * Math.max(...widths))
  }
  for (let i = 0; i < 3; i++) {
    assert.ok(crown.conifer[i] < crown.broadleaf[i])
    assert.ok(crown.broadleaf[i] < crown.palm[i] && crown.palm[i] < 1)
  }
})

test('地貌侵蚀改变几何，积雪改变顶点色，三个细分等级共用地貌坐标', () => {
  const opts = { seed: 9, width: 80, depth: 95, height: 29, segments: 49 }
  const land = Studio.relief(opts)
  const top = land.levels[0]
  decreasing(land.levels.map(checkMesh))
  assert.equal(digest(top), digest(Studio.relief(opts).levels[0]))
  assert.notEqual(
    digest(top),
    digest(Studio.relief({ ...opts, erosion: 0 }).levels[0]),
  )
  assert.notEqual(
    digest(top),
    digest(Studio.relief({ ...opts, strata: 0 }).levels[0]),
  )
  const white = Studio.relief({ ...opts, snow: 1 }).levels[0]
  assert.equal(digest(white), digest(top))
  assert.notEqual(digest(white, 'color'), digest(top, 'color'))
  close(land.maxY, opts.height)
  assert.ok(land.minY < 0)
  const n = land.segments
  for (const lod of [1, 2]) {
    const stride = 2 ** lod,
      cells = n / stride
    const p = land.levels[lod].attributes.position
    for (let z = 0; z <= cells; z++)
      for (let x = 0; x <= cells; x++) {
        const i = z * (cells + 1) + x
        const j = (z * (n + 1) + x) * stride
        assert.equal(p.getY(i), top.attributes.position.getY(j))
        if (x === 0 || x === cells || z === 0 || z === cells)
          assert.ok(p.getY(i) < 0)
      }
  }
})

// 用真实网格独立求交，同时核对三角形绕序和世界坐标。只取内部点，避免边界共边精度歧义。
function surfaceY(land, x, z, lod = land.level) {
  const ray = new T.Raycaster(
    new T.Vector3(x, 1000, z),
    new T.Vector3(0, -1, 0),
  )
  const [hit] = ray.intersectObject(land.levels[lod].object)
  assert.ok(hit, '应命中地形正面')
  return hit.point.y
}

test('基面接收局部实际坐标，世界高度查询与各档实际三角形在两侧都吻合', () => {
  const scene = new T.Scene()
  const base = (x, z) => 3 + 0.07 * x * z + 0.1 * x
  const land = Studio.terrain(scene, {
    x: 7,
    y: -4,
    z: -12,
    yaw: 0.41,
    width: 40,
    depth: 32,
    segments: 32,
    base,
    detail: 0,
  })
  land.scale.set(1.3, 2, 0.8)
  scene.updateMatrixWorld()
  const data = land.relief
  close(data.heightAt(0, 0), base(0, 0))
  close(data.heightAt(-90, 50), base(-20, 16))
  for (let lod = 0; lod < 3; lod++) {
    const step = 2 ** lod
    for (const t of [0.17, 0.82]) {
      const x = step * 1.25 * (1 + t),
        z = step * (-2 + t)
      const point = new T.Vector3(x, data.heightAt(x, z, lod), z).applyMatrix4(
        land.matrixWorld,
      )
      const hit = surfaceY(land, point.x, point.z, lod)
      close(point.y, hit)
      close(land.heightAt(point.x, point.z, lod), hit)
      // 双线性插值在这个非平面格子上与三角面存在可量测的偏差。
      assert.ok(Math.abs(data.heightAt(x, z, lod) - base(x, z)) > 1e-4)
    }
  }
})

test('散布物在远近切换、地块变换和进出视锥后保持贴地及实例容量', () => {
  const scene = new T.Scene()
  const land = Studio.terrain(scene, {
    width: 80,
    depth: 72,
    segments: 40,
    detail: 0,
    base: (x, z) => 2 * Math.sin(0.3 * x) * Math.cos(0.5 * z),
  })
  const batch = Studio.forest(scene, {
    form: 'conifer',
    ground: land,
    variants: 1,
    points: [[0.3, null, -4.7, 8], { x: 2, y: 0, z: -3, height: 8 }],
  })
  const cam = new T.PerspectiveCamera(55, 1.6, 0.1, 5000)
  const matrix = new T.Matrix4()
  function sample(distance, level) {
    cam.position.z = distance
    cam.updateMatrixWorld()
    scene.updateMatrixWorld()
    land.update(cam)
    batch.update(cam)
    const visible = batch.children.filter((m) => m.visible)
    if (level === null) {
      assert.equal(visible.length, 0)
      return
    }
    assert.equal(visible.length, 1)
    const mesh = visible[0]
    assert.equal(mesh.userData.studioEnvironment.level, level)
    assert.equal(mesh.count, 2)
    assert.ok(mesh.instanceColor.count >= mesh.count)
    for (const a of [mesh.instanceMatrix, mesh.instanceColor])
      assert.ok(a.array.every(Number.isFinite))
    mesh.getMatrixAt(0, matrix)
    const p = new T.Vector3().setFromMatrixPosition(matrix)
    close(p.y, surfaceY(land, p.x, p.z))
    mesh.getMatrixAt(1, matrix)
    close(matrix.elements[13], 0)
    return p.y
  }
  const y = sample(25, 0)
  assert.equal(land.level, 0)
  sample(130, 1)
  const far = sample(1300, 2)
  assert.equal(land.level, 2)
  assert.ok(Math.abs(y - far) > 0.01)
  land.position.y += 3
  close(sample(1300, 2), far + 3)
  cam.rotation.y = Math.PI
  sample(25, null)
  cam.rotation.y = 0
  close(sample(25, 0), y + 3)
})

test('透视镜头缩放时同批实例分别选档，阈值附近有迟滞且不重复绘制', () => {
  const scene = new T.Scene()
  const rocks = Studio.rocks(scene, {
    variants: 1,
    points: [
      [0, 0, -35, 8],
      [0, 0, -145, 8],
      [0, 0, -650, 8],
    ],
  })
  const cam = new T.PerspectiveCamera(60, 1, 0.1, 2000)
  cam.updateMatrixWorld()
  scene.updateMatrixWorld()
  const transform = new T.Matrix4()
  function distances(zoom) {
    cam.zoom = zoom
    cam.updateProjectionMatrix()
    rocks.update(cam)
    return Array.from(rocks.children, (mesh) => {
      assert.equal(mesh.visible, mesh.count > 0)
      return Array.from({ length: mesh.count }, (_, i) => {
        mesh.getMatrixAt(i, transform)
        return -transform.elements[14]
      })
    })
  }
  assert.deepEqual(distances(1), [[35], [145], [650]])
  assert.deepEqual(distances(4), [[35, 145], [650], []])
  // 最近实例的投影约为 84 像素。从精细档和中档靠近分界时各保留原档。
  assert.deepEqual(distances(0.59)[0], [35])
  assert.deepEqual(distances(0.48)[0], [])
  assert.deepEqual(distances(0.59)[0], [])
  assert.deepEqual(distances(1), [[35], [145], [650]])
})

test('正交相机改变缩放或继承世界缩放后重新选档，远移相机不改变投影尺寸', () => {
  const pivot = new T.Group(),
    tree = Studio.tree({ height: 3, form: 'palm' })
  pivot.add(tree)
  const cam = new T.OrthographicCamera(-80, 80, 80, -80, 0.1, 3000)
  for (const [zoom, z, scale, rank] of [
    [1, 10, 1, 2],
    [3, 10, 1, 1],
    [9, 10, 1, 0],
    [9, 1000, 1, 0],
    [9, 1000, 0.1, 2],
  ]) {
    pivot.scale.setScalar(scale)
    pivot.updateMatrixWorld()
    cam.position.z = z
    cam.zoom = zoom
    cam.updateProjectionMatrix()
    cam.updateMatrixWorld()
    tree.update(cam)
    assert.equal(tree.getCurrentLevel(), rank)
    assert.equal(tree.children.filter((m) => m.visible).length, 1)
    assert.ok(tree.levels[rank].object.visible)
  }
})

test('分层岩石为闭合不透明曲面，三档避免出现开边或重复面', () => {
  const scene = new T.Scene()
  const rocks = Studio.rocks(scene, {
    variants: 1,
    points: [[0, 0, 0, 2]],
    seed: 81,
    aspect: 1.5,
  })
  const count = []
  for (const mesh of rocks.children) {
    const g = mesh.geometry
    count.push(checkMesh(g))
    assert.equal(mesh.material.transparent, false)
    assert.equal(mesh.material.opacity, 1)
    assert.ok(mesh.material.vertexColors && mesh.material.depthWrite)
    // 非索引曲面按空间位置配对。每条几何边须恰好由方向相反的两个面共用。
    const p = g.attributes.position
    const pos = (i) => {
      const k = g.index?.getX(i) ?? i
      return [p.getX(k), p.getY(k), p.getZ(k)].join(',')
    }
    const edges = new Map()
    for (let i = 0; i < (g.index?.count ?? p.count); i++) {
      const a = pos(i),
        b = pos(i % 3 === 2 ? i - 2 : i + 1)
      assert.notEqual(a, b)
      const key = a < b ? a + '|' + b : b + '|' + a
      const edge = edges.get(key) ?? { count: 0, balance: 0 }
      edge.count++
      edge.balance += a < b ? 1 : -1
      edges.set(key, edge)
    }
    for (const e of edges.values()) {
      assert.equal(e.count, 2)
      assert.equal(e.balance, 0)
    }
  }
  decreasing(count)
})

test('自定义高度场无需场景矩阵，版本和批次变换刷新，固定高度不采样', () => {
  const cam = new T.PerspectiveCamera(58, 1.6, 0.1, 500)
  cam.position.set(0, 3, 20)
  cam.updateMatrixWorld()
  for (const key of ['forest', 'rocks']) {
    const scene = new T.Scene()
    let calls = 0
    const ground = {
      version: 0,
      heightAt(x, z) {
        calls++
        return x - z + this.version
      },
    }
    const batch = Studio[key](scene, {
      ground,
      variants: 1,
      points: [
        [1, null, -1, 2],
        [0, 4, 0, 2],
      ],
    })
    const matrix = new T.Matrix4()
    function heights(expected) {
      scene.updateMatrixWorld(true)
      batch.update(cam)
      const levels = batch.children.filter((m) => m.visible)
      assert.equal(
        levels.reduce((n, m) => n + m.count, 0),
        2,
      )
      const ys = []
      for (const m of levels)
        for (let j = 0; j < m.count; j++) {
          m.getMatrixAt(j, matrix)
          ys.push(matrix.elements[13])
        }
      assert.deepEqual(ys.sort(), [expected, 4].sort())
    }
    heights(2)
    heights(2)
    assert.equal(calls, 1)
    ground.version++
    heights(3)
    batch.position.x = 2
    heights(5)
    assert.equal(calls, 3)
    const fixed = Studio[key](scene, { ground: {}, points: [[0, 1, 0, 1]] })
    fixed.update(cam)
    assert.throws(
      () => Studio[key](scene, { ground: {}, points: [[0, null, 0, 1]] }),
      /heightAt/,
    )
    let invalid = true
    const custom = Studio[key](scene, {
      ground: () => (invalid ? NaN : 0),
      points: [[0, null, 0, 1]],
    })
    assert.throws(() => custom.update(cam), /finite height/)
    invalid = false
    custom.update(cam)
    assert.ok(custom.children.some((m) => m.visible))
  }
})

test('无效高度与非有限坐标在进入实例变换前被拒绝', () => {
  assert.throws(() => Studio.relief({ base: () => NaN }), /有限高度/)
  assert.throws(
    () => Studio.forest(new T.Scene(), { points: [[Infinity, 0, 0]] }),
    /finite/,
  )
  assert.throws(
    () => Studio.rocks(new T.Scene(), { points: new Array(100001) }),
    /100000/,
  )
})
