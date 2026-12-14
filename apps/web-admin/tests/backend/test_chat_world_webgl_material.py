"""测试固定查看器和 CPU 场景工件之间的材质映射，Node 仅模拟纹理和 uniform 写入。"""

import shutil
import subprocess

import pytest

from toolkits.studio_chat.world_webgl_material import MATERIAL_JS

_NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(_NODE is None, reason="需要 Node 执行导出查看器的固定 JS")

_FIXTURE = """
const check = require('node:assert/strict')
const values = new Map(), glyphs = [], textures = new Set()
const store = (location, ...args) => values.set(location, args.length === 1 ? args[0] : args)
const gl = {
  getUniformLocation: (_, name) => name,
  uniform1i: store, uniform1f: store, uniform2f: store, uniform3f: store, uniform3fv: store, uniform4fv: store,
  createTexture() { const texture = {}; textures.add(texture); return texture },
  deleteTexture(texture) { check.ok(textures.delete(texture)) },
  bindTexture(_, texture) { check.ok(textures.has(texture)) },
  TEXTURE3: 3, activeTexture(slot) { check.equal(slot, 3) },
  texImage2D() {}, texParameteri() {}, generateMipmap() {}
}
const document = {createElement: name => {
  check.equal(name, 'canvas')
  return {getContext: () => ({fillText: (...args) => glyphs.push(args)})}
}}
const program = {}
const rgb = s => [1,3,5].map(i => parseInt(s.slice(i,i+2),16)/255)
const scene = {
  background: '#000000', horizon: '#112233', ambient: .25,
  light: {color: '#ff00ff', intensity: 2, direction: [0, 3, 4]}
}
const fx = {}
const m = {
  color:'#ff0000', roughness:.6, metallic:.25, gain:1.3, opacity:.5, emission:0, id:'a'
}
"""


def _execute(test: str) -> None:
    assert _NODE
    subprocess.run(
        [_NODE, "-"],
        input=MATERIAL_JS + _FIXTURE + test,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=10,
    )


def test_light_and_material_parameters_are_bound_in_linear_space() -> None:
    _execute("""
bindLighting(program)
check.equal(values.get('uMatLights'), 0)
check.deepEqual(values.get('uMatFog'), [0,0,0])
check.deepEqual(values.get('uMatMirror'), [0,0])
fx.water = {wave:.6,reflectivity:0,color:'#0080ff',level:-.25}
fx.pointLights = [{position:[1,2,3],radius:2,color:'#00ff00',intensity:4}]
fx.fog = {density:.1,height:-1,falloff:.7,color:'#112233'}
fx.hologram = ['a']
bindLighting(program,true)
check.deepEqual(values.get('uMatMirror'), [1,-.25])
check.deepEqual(values.get('uMatSun'), [0,.6,.8])
check.deepEqual(values.get('uMatSunRGB'), [2,0,2])
check.deepEqual(values.get('uMatPoint[0]'), [1,2,3,.25])
check.deepEqual(values.get('uMatPower[0]'), [0,4,0])
check.deepEqual(values.get('uMatPool'), [0,(128/255)**2.2,1,0])
check.equal(values.get('uMatWave'), .6)
check.deepEqual(values.get('uMatFog'), [.1,-1,.7])
const surface = {kind:'band',span:[.2,.4],density:0,seed:70000,repeat:[3,5],fill:.45,color:'#00ffff'}
bindMaterial(program, {...m, surface}, {})
check.deepEqual(values.get('uMatColor'), [1,0,0,.5])
check.deepEqual(values.get('uMatMask'), [70000,1,.2,.4])
check.deepEqual(values.get('uMatPBR'), [.6,.25,0,1.3])
check.deepEqual(values.get('uMatPattern'), [3,5,.45,0])
bindMaterial(program, {...m, id:'other'}, {})
check.deepEqual(values.get('uMatMask'), [0,0,0,0])
check.equal(values.get('uMatType'), 0)
""")


def test_label_textures_are_reused_by_orientation_and_released() -> None:
    _execute("""
const label = {...m, surface:{kind:'label', text:'夜灯', color:'#ff0000'}}
bindLighting(program)
for (const scale of [[1,3,1],[1,2,1],[2,1,1],[3,1,1]]) bindMaterial(program,label,{scale})
check.deepEqual(glyphs, [['夜',32,32],['灯',32,80],['夜',32,32],['灯',80,32]])
check.equal(textures.size,3)
releaseMaterials()
releaseMaterials()
check.equal(textures.size,0)
""")


def test_hologram_normalizes_rest_spans_once_per_shared_material() -> None:
    _execute("""
fx.hologram = ['a']
scene.objects = [{material:'a'}, {material:'a'}, {material:'a'}, {material:'other'}]
const source = new Float32Array([20, 2, 8, 100].flatMap((extent, i) => [
  0,0,0,0,0,1,-1,2,i,
  0,0,0,0,0,1,-1,2 + extent,i
]))
bindMaterial(program,m,{})
check.equal(values.get('uMatHoloScale'), 1/8)
source.fill(0)
bindMaterial(program,m,{})
check.equal(values.get('uMatHoloScale'), 1/8)
""")
