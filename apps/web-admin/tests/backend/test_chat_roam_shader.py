"""在 Node 的像素缓冲中直接执行离线渲染器，合成场景不依赖浏览器或密钥。"""

import json
import shutil
import subprocess

import pytest

from toolkits.studio_chat.interaction_geometry import compile_scene
from toolkits.studio_chat.interaction_motion import MOTION
from toolkits.studio_chat.interaction_raster import RASTER

_NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(_NODE is None, reason="需工作区 Node 运行时执行离线光栅脚本")


def _scene() -> dict[str, object]:
    return {
        "width": 160,
        "height": 120,
        "background": "#000000",
        "camera": {"eye": [0, 0, 4], "target": [0, 0, 0]},
        "ambient": 1,
        "light": {"direction": [0, 1, 1], "intensity": 0},
        "materials": [
            {"id": "r", "color": "#ff0000", "opacity": 0.28},
            {"id": "g", "color": "#00ff00", "opacity": 0.28},
            {"id": "b", "color": "#0000ff"},
        ],
        "meshes": [{"id": "panel", "type": "box"}],
        "objects": [
            {
                "id": "near",
                "mesh": "panel",
                "material": "r",
                "position": [0, 0, 1],
                "scale": [1, 1, 0.1],
            },
            {
                "id": "far",
                "mesh": "panel",
                "material": "g",
                "position": [0, 0, 0],
                "scale": [1.5, 1.5, 0.1],
            },
            {
                "id": "wall",
                "mesh": "panel",
                "material": "b",
                "position": [0, 0, -1],
                "scale": [2, 2, 0.1],
            },
        ],
    }


def _execute(code: str, spec: dict[str, object] | None = None) -> None:
    assert _NODE
    scene = compile_scene(spec if spec is not None else _scene(), (160, 120))
    setup = """
const check=require('node:assert/strict')
function paint(data,t=0) {
  let result
  const canvas={getContext:()=>({
    createImageData:(w,h)=>({data:new Uint8ClampedArray(w*h*4)}),
    putImageData:im=>{result=im.data},
  })}
  const frame=makeRaster(canvas,data)
  frame({eye:[0,0,4],right:[1,0,0],up:[0,1,0],forward:[0,0,-1],near:.001},t,160,120)
  return result
}
const center=a=>Array.from(a.slice((60*160+80)*4,(60*160+80)*4+3))
"""
    subprocess.run(
        [_NODE, "-"],
        input=MOTION + RASTER + setup + "const data=" + json.dumps(scene) + "\n" + code,
        check=True,
        text=True,
        encoding="utf8",
        timeout=12,
    )


def test_roam_band_survives_nonunit_height_and_crossing_triangles() -> None:
    """色带两侧无中间截面，漫游像素仍须沿局部高度连续分色。"""
    spec = _scene()
    spec.update(
        meshes=[{"type": "lathe", "id": "post", "profile": [[0.6, 1], [0.6, 5]]}],
        objects=[
            {
                "id": "single",
                "mesh": "post",
                "material": "paint",
                "position": [0, -1.5, 0],
                "scale": [1, 0.5, 1],
            }
        ],
        materials=[
            {
                "id": "paint",
                "color": "#ff0000",
                "surface": {"kind": "band", "span": [0.4, 0.6], "color": "#0000ff"},
            }
        ],
    )
    _execute(
        """
const img=paint(data)
for (const x of [69,80,91]) for (const y of [41,60,79]) {
  const offset=(y*160+x)*4
  check.equal(img[offset+2]>img[offset],y===60)
}
""",
        spec,
    )


def test_roam_translucent_order_and_opaque_cutoff() -> None:
    _execute("""
const original=paint(data)
const [r,g,b]=center(original)
check.ok(r>g && g>0 && b>0)
const indices=Buffer.from(data.indices,'base64')
// 两个透明实体各12个三角面，交换批次不应改变前后顺序或像素。
data.indices=Buffer.concat([indices.subarray(144,288),indices.subarray(0,144),indices.subarray(288)]).toString('base64')
check.deepEqual(paint(data),original)
data.source.materials[1].opacity=1
const through=center(paint(data))
check.ok(through[0]>0 && through[1]>0 && through[2]===0)
data.source.materials[0].opacity=1
check.deepEqual(center(paint(data)).slice(1),[0,0])
""")


def test_roam_distant_haze_and_mirrored_motion() -> None:
    _execute("""
const clear=paint(data)
data.source.effects={fog:{density:.3,height:0,falloff:.4,color:'#f1eeee'}}
const mist=paint(data)
check.ok(center(mist)[2]>center(clear)[2])
data.source.effects.water={reflectivity:.85,level:-.65,wave:0,color:'#151e2e'}
const flat=paint(data)
check.deepEqual(paint(data,1),flat)
data.source.effects.water.wave=.8
const a=paint(data),b=paint(data,1)
check.deepEqual(a.slice(0,160*60*4),b.slice(0,160*60*4))
check.notDeepEqual(a.slice(160*60*4),b.slice(160*60*4))
check.deepEqual(a,paint(data))
""")


def test_roam_translucent_edge_and_particle_transmission() -> None:
    _execute("""
const layers=layerBuffer(1,[{opacity:.25},{opacity:.5}])
check.equal(layers.insert(0,.8,0),0)
check.equal(layers.insert(0,.8,0),-1)
check.equal(layers.insert(0,.3,1),4)
check.equal(layers.attenuate(0,.9),1)
check.equal(layers.attenuate(0,.4),.75)
check.equal(layers.attenuate(0,.2),.375)
layers.clear()
check.equal(layers.attenuate(0,.2),1)
const image=new Uint8ClampedArray(36)
image[16]=255
const depth=new Float32Array(9)
soften(image,depth,null,3,3,new Uint8ClampedArray(36))
check.equal(image[16],255)
depth[4]=1
soften(image,depth,null,3,3,new Uint8ClampedArray(36))
check.ok(image[16]>160 && image[16]<255)
""")


def test_roam_fog_light_respects_opaque_depth() -> None:
    _execute("""
data.source.materials[0].opacity=1
const lamp={color:'#ffffff',radius:.6,intensity:4,position:[0,0,-2]}
data.source.effects={fog:{density:.16,height:0,falloff:.6,color:'#242234'},pointLights:[]}
const base=center(paint(data))
data.source.effects.pointLights.push(lamp)
check.deepEqual(base,center(paint(data)))
lamp.position=[0,0,2.5]
check.ok(center(paint(data))[1]>base[1])
""")
