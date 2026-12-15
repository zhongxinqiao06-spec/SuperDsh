"""环境工具的离线封包、运行时观测和不同机位的真实绘制回归。"""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat import program_pack
from toolkits.studio_chat.program_geometry import accumulate, collect_geometry
from toolkits.studio_chat.program_guide import PROGRAM_GUIDE
from toolkits.studio_chat.program_probe import _chrome, probe

_WORLD = """
const {scene,camera,renderer}=Studio.stage({fov:60,far:1000})
scene.background=new THREE.Color(0x8bc1e4)
scene.add(new THREE.HemisphereLight(0xffffff,0xa4aea2,1.2))
// 留下真实地平线作退远时的参照物，避免孤立地块在纯色背景上缩成几个像素。
const floor=new THREE.Mesh(new THREE.PlaneGeometry(1800,1800),
 new THREE.MeshBasicMaterial({color:0x31536c}))
floor.rotation.x=-Math.PI/2
floor.position.y=-4
scene.add(floor)
const hill=Studio.terrain(scene,{
 width:52,depth:52,height:9,segments:52,seed:43,erosion:.82,strata:.9,
 base:(x,z)=>-1+Math.max(0,-z*.48)
})
Studio.forest(scene,{points:[[-1,null,1,5],[1,null,0,4]],ground:hill,variants:1})
Studio.rocks(scene,{ground:hill,points:[[2,null,3,1.5]],variants:1})
window.studioState={far:0}
addEventListener('keydown',e=>{if(!e.repeat)studioState.far=e.key==='c'?1:2})
function run() {
 // 地块按最近包围盒计算像素。240 处仍在中档迟滞区，再退至 360 才进入远档。
 camera.position.set(0,studioState.far?40:2,[9,240,360][studioState.far])
 camera.lookAt(0,1,0)
 renderer.render(scene,camera)
 requestAnimationFrame(run)
}
run()
"""


def _source() -> dict[str, Any]:
    return {"title": "地貌实验", "action": "program", "parts": [["world", _WORLD]]}


def test_environment_is_frozen_with_each_html(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen = program_pack.freeze_program(_source())
    helper = frozen["runtime"]["helper"]
    assert len(helper) <= 128000
    assert "function studioRelief(" in helper
    for key in ("treeGeometry", "forest", "terrain", "tree", "rocks", "rockGeometry"):
        assert key in helper and f"Studio.{key}" in PROGRAM_GUIDE
    saved = program_pack.pack(frozen)
    assert b"__studioGeometry" not in saved
    monkeypatch.setattr(program_pack, "_HELPERS", ("missing-environment.js",))
    with pytest.raises(DomainError, match="运行库"):
        program_pack.pack(_source())
    assert program_pack.pack(frozen) == saved


def _payload(counts: object) -> str:
    return json.dumps(
        {
            "scenes": 1,
            "meshes": 1,
            "vertices": 3,
            "instances": 0,
            "skipped": 0,
            "unsupported": 0,
            "invalid": [],
            "nodes": [],
            "truncated": False,
            "environment": {
                "tree": counts,
                "rock": [0, 0, 0],
                "terrain": [1, 0, 0],
                "faces": 100,
                "other": "ignore",
            },
        }
    )


@pytest.mark.parametrize("counts", [[1], [-1, 0, 3], [True, 0, 2], [1, "0", 4], [0, 0, 2**53]])
def test_reject_untrusted_level_counts(counts: object) -> None:
    with pytest.raises(ValueError):
        collect_geometry(_payload(counts), 0, 0)


def test_aggregate_only_bounded_samples() -> None:
    evidence: dict[str, Any] = {}
    for i in range(10):
        accumulate(evidence, _payload([i, 1, 0]), 0, i)
    samples = evidence["geometry"]["environment"]
    assert len(samples) == 7 and samples[2]["tree"] == [2, 1, 0]
    assert "other" not in samples[0]


def test_real_render_shifts_to_far_geometry(tmp_path: Path) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("需要非 root 沙箱 Chromium")
    try:
        _chrome()
    except DomainError:
        pytest.skip("本机未安装 Chromium")
    data = program_pack.pack(_source())
    steps = [{"key": k, "ms": 680, "expect": "far"} for k in ("c", "v")]
    report, shots = probe(data, steps, 640, 360)
    for index, shot in enumerate(shots):
        (tmp_path / f"view-{index}.png").write_bytes(shot)
    assert not report["issues"] and len(shots) == 3, report
    assert not report["geometry"]["invalid"]
    near, middle, far = report["geometry"]["environment"]
    assert near["tree"] == [2, 0, 0]
    assert near["terrain"] == [1, 0, 0]
    assert middle["tree"] == [0, 0, 2] and middle["terrain"] == [0, 1, 0]
    assert far["tree"] == [0, 0, 2] and far["terrain"] == [0, 0, 1]
    assert near["faces"] > middle["faces"] > far["faces"]
    assert report["samples"][0]["triangles"] > report["samples"][1]["triangles"]
