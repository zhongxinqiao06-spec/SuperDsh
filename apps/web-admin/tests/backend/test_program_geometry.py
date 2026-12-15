"""真实 Three.js 试玩与几何证据的边界测试。无平台账号、模型或网络依赖。"""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.program import program
from toolkits.studio_chat.program_geometry import collect_geometry
from toolkits.studio_chat.program_pack import pack
from toolkits.studio_chat.program_probe import _chrome, probe
from toolkits.studio_chat.workspace import Workspace

_PRELUDE = """
const {renderer,scene,camera}=Studio.stage()
camera.position.set(0,0,8)
const group=new THREE.Group()
group.name='support'
group.userData.studioRole='primary'
scene.add(group)
const material=new THREE.MeshBasicMaterial({color:0xeba953})
const core=new THREE.Mesh(new THREE.BoxGeometry(1,1,1),material)
core.name='body'
group.add(core)
const wing=new THREE.Mesh(new THREE.BoxGeometry(1,1,1),material)
wing.name='arm'
wing.userData.studioAttachTo=core.id
wing.position.x=1
group.add(wing)
"""
_RUN = """
window.studioState={motion:0}
addEventListener('keydown',()=>{studioState.motion++;group.position.y+=.46})
function run(){renderer.render(scene,camera);requestAnimationFrame(run)}
run()
"""
_MOVE = {"key": "w", "expect": "motion", "ms": 180}


@pytest.fixture
def chromium() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("使用非 root 沙箱 Chromium")
    try:
        _chrome()
    except DomainError:
        pytest.skip("需要本机沙箱 Chromium")


def _check(modifier: str, *, move: bool = False) -> dict[str, Any]:
    html = pack(
        {
            "action": "program",
            "title": "装配",
            "parts": [["model", _PRELUDE + modifier + _RUN]],
        }
    )
    assert b"__studioGeometry" not in html
    result, shots = probe(html, [_MOVE] if move else [], 480, 360)
    assert result["browserTested"] and shots, result
    return result


def test_light_failures_are_traced_without_penalizing_intentional_darkness(chromium: None) -> None:
    result = _check("""
const bulb = new THREE.PointLight(0xffeedd, 3)
bulb.name='marker'
bulb.intensity=Number.NaN
const sky = new THREE.HemisphereLight(0xffffff,0x184768,1)
sky.groundColor.r=Infinity
const night = new THREE.AmbientLight(0,0)
const hidden = new THREE.PointLight()
hidden.visible=false
hidden.intensity=Number.NaN
const other = new THREE.DirectionalLight()
other.layers.set(3)
other.color.g=Number.NaN
scene.add(bulb,sky,night,hidden,other)
""")
    rows = result["geometry"]["invalid"]
    assert sorted(r["attribute"] for r in rows) == ["lightGroundColor", "lightIntensity"]
    assert any(r["kind"] == "PointLight" and r["name"] == "marker" and r["line"] for r in rows)
    assert "geometry_nonfinite_or_invalid" in result["issues"]
    assert any("光源" in note for note in result["observations"])


def test_world_bounds_and_no_false_alarm_from_reflection(chromium: None) -> None:
    result = _check("""
group.position.set(-.5,-1,0)
group.rotation.z=Math.PI/2
group.scale.x=2
const other=new THREE.Scene()
const ghost=wing.clone()
ghost.geometry=wing.geometry.clone()
ghost.geometry.attributes.position.setX(3,NaN)
ghost.frustumCulled=false
other.add(ghost)
renderer.setRenderTarget(new THREE.WebGLRenderTarget(32,32))
renderer.render(other,camera)
renderer.setRenderTarget(null)
""")
    assert not result["issues"], result
    report = result["geometry"]
    assert report["status"] == "measured"
    assert report["meshes"] == 2
    assert report["connections"]["checked"] == 1
    sample = next(r for r in report["examples"] if r["name"] == "arm")
    assert sample["groupName"] == "support"
    assert sample["lo"] == pytest.approx([-1, 0, -0.5], abs=1e-5)
    assert sample["hi"] == pytest.approx([0, 2, 0.5], abs=1e-5)


def test_geometry_must_follow_key_and_report_gap(chromium: None) -> None:
    result = _check("addEventListener('keydown',()=>{wing.position.x=1.5})", move=True)
    assert "geometry_required_contact_gap" in result["issues"]
    row = result["geometry"]["connections"]["detached"][0]
    assert row["frame"] == 1 and row["name"] == "arm" and row["otherName"] == "body"
    assert row["gap"] == pytest.approx(0.5, abs=1e-4)


def test_nonfinite_is_located_and_repair_replayed(chromium: None, tmp_path: Path) -> None:
    space = Workspace(tmp_path, "c" * 64)
    draft = space.put("draft", {"width": 640, "height": 360, "title": "挂接"})
    prefix, code = _PRELUDE.split("const wing")
    bad = "const wing" + code + "\nwing.geometry.attributes.position.setX(2,Math.pow(-1e-9,1.3))\n"
    first = program(space, {"action": "write", "draftRef": draft, "name": "root", "code": prefix})
    second = program(
        space,
        {
            "action": "write",
            "projectRef": first["projectRef"],
            "name": "assembly",
            "code": bad + _RUN,
        },
    )
    test = {"action": "test", "projectRef": second["projectRef"], "steps": [_MOVE]}
    failed = program(space, test)
    assert failed["passed"] is False and "ref" not in failed
    assert "geometry_nonfinite_or_invalid" in failed["issues"]
    row = failed["geometry"]["invalid"][0]
    assert (row["module"], row["moduleLine"], row["attribute"], row["index"]) == (
        "assembly",
        1,
        "position",
        2,
    )
    fixed = program(
        space,
        {
            "action": "patch",
            "projectRef": failed["projectRef"],
            "changes": [{"name": "assembly", "old": "Math.pow(-1e-9,1.3)", "new": "0.5"}],
        },
    )
    success = program(space, {**test, "projectRef": fixed["projectRef"]})
    assert success["passed"] and success["geometry"]["invalid"] == []
    assert success["geometry"]["samples"] == 2
    assert success["visualReviewed"] is False


@pytest.mark.parametrize(
    ("change", "attribute"),
    [
        ("wing.geometry.index.setX(0,9999)", "index"),
        ("wing.geometry.attributes.normal.setY(5,Infinity)", "normal"),
        ("wing.geometry.attributes.uv.setY(2,NaN)", "uv"),
        (
            """const colors=new Float32Array(wing.geometry.attributes.position.count*4)
colors[11]=Infinity
wing.geometry.setAttribute('color',new THREE.BufferAttribute(colors,4))""",
            "color",
        ),
        (
            """const copies=new THREE.InstancedMesh(core.geometry,material,2)
copies.setColorAt(1, new THREE.Color(0.3,NaN,0.5))
scene.add(copies)""",
            "instanceColor",
        ),
        ("wing.position.z=NaN", "matrixWorld"),
        (
            """const copies=new THREE.InstancedMesh(core.geometry,material,2)
copies.instanceMatrix.array[23]=NaN
scene.add(copies)""",
            "instanceMatrix",
        ),
    ],
)
def test_illegal_attributes(chromium: None, change: str, attribute: str) -> None:
    result = _check(change)
    assert "geometry_nonfinite_or_invalid" in result["issues"], result
    assert result["geometry"]["invalid"][0]["attribute"] == attribute


def test_nonfinite_interleaved_color_and_legal_hdr(chromium: None) -> None:
    result = _check(
        """
const a=new THREE.InterleavedBuffer(new Float32Array(wing.geometry.attributes.position.count*5).fill(1),5)
const colors=new THREE.InterleavedBufferAttribute(a,3,1)
wing.geometry.setAttribute('color',colors)
colors.setXYZ(2,-.1,0,3.5)
wing.material=material.clone()
wing.material.vertexColors=true
addEventListener('keydown',()=>colors.setY(7,NaN))
""",
        move=True,
    )
    row = result["geometry"]["invalid"][0]
    assert (row["attribute"], row["index"], row["frame"]) == ("color", 7, 1)
    assert any("颜色" in note for note in result["observations"])


def test_timeout_keeps_measured_geometry_without_blind_simplification(
    chromium: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from playwright.sync_api import Page, TimeoutError

    def busy(*args: Any, **kwargs: Any) -> None:
        raise TimeoutError("busy")

    monkeypatch.setattr(Page, "screenshot", busy)
    space = Workspace(tmp_path, "d" * 64)
    draft = space.put("draft", {"width": 640, "height": 360, "title": "测量"})
    first = program(
        space, {"action": "write", "draftRef": draft, "name": "base", "code": _PRELUDE + _RUN}
    )
    result = program(space, {"action": "test", "projectRef": first["projectRef"], "steps": [_MOVE]})
    assert result["geometry"]["meshes"] == 2
    assert not result["passed"] and not result["screenshots"] and "ref" not in result
    assert "原样重试一次" in result["next"]


def test_bad_color_blocks_delivery_but_not_other_views(chromium: None) -> None:
    result = _check(
        """
const colors=new THREE.BufferAttribute(new Float32Array(wing.geometry.attributes.position.count*3),3)
colors.setX(5,NaN)
wing.geometry.setAttribute('color',colors)
""",
        move=True,
    )
    assert result["issues"] == ["geometry_nonfinite_or_invalid"]
    assert result["geometry"]["samples"] == 2
    assert [v["frame"] for v in result["geometry"]["invalid"]] == [0]
    assert any(v["frame"] == 1 for v in result["geometry"]["sight"])


def test_primitive_reuse_is_advisory_only(chromium: None) -> None:
    result = _check("""
const copies=new THREE.InstancedMesh(new THREE.SphereGeometry(0.1,8,6),material,90)
for(let i=0;i<90;i++)copies.setMatrixAt(i,new THREE.Matrix4().makeTranslation(i*.1,2,0))
scene.add(copies)
""")
    assert not result["issues"]
    assert any("复用" in note for note in result["observations"])


def test_high_detail_scenery_is_not_a_generation_limit(chromium: None) -> None:
    result = _check("""
const slope = new THREE.PlaneGeometry(10,2.7,260,200)
const a=slope.attributes.position
for(let i=0;i<a.count;i++)a.setZ(i,Math.sin(a.getX(i))*Math.cos(a.getY(i)))
const ridge = new THREE.Mesh(slope,material)
ridge.position.set(0,-2,-1)
ridge.name='ridge'
ridge.userData.studioRole='terrain'
scene.add(ridge)
const crown = new THREE.Mesh(new THREE.SphereGeometry(.75,128,96),material)
crown.position.set(0,1.5,0)
crown.name='canopy'
scene.add(crown)
""")
    assert not result["issues"], result
    report = result["geometry"]
    assert report["vertices"] >= 261 * 201 + 129 * 97
    assert not report["truncated"]
    assert result["samples"][0]["triangles"] > 120000
    detail = {row["name"]: row["faces"] for row in report["detail"]}
    assert detail["ridge"] == 104000
    assert detail["canopy"] == 24320


def test_center_rays_follow_view_changes_and_ignore_glass(chromium: None) -> None:
    result = _check(
        """
const wall=new THREE.Mesh(new THREE.PlaneGeometry(4,3),material)
wall.name='screen'
wall.position.z=5
const pane=wall.clone()
pane.name='glass'
pane.position.z=6
pane.material=new THREE.MeshBasicMaterial({transparent:true,opacity:0.2})
scene.add(wall,pane)
addEventListener('keydown',()=>{wall.position.x=10})
""",
        move=True,
    )
    assert not result["issues"], result
    sights = result["geometry"]["sight"]
    assert all(v["name"] != "glass" for v in sights)
    hit = next(v for v in sights if v["frame"] == 0 and v["center"])
    assert hit["name"] == "screen" and hit["distance"] == pytest.approx(3)
    assert hit["line"] and hit["count"] >= hit["rays"] // 2
    assert any(v["frame"] == 1 and v["center"] and v["name"] == "body" for v in sights)
    assert any("中央视线" in v for v in result["observations"])


def test_swallowed_render_error_still_blocks(chromium: None) -> None:
    result = _check("""
const draw = renderer.render.bind(renderer)
wing.onBeforeRender = ()=>{throw new Error("invalid draw")}
renderer.render = (...args)=>{try {draw(...args)} catch {}}
""")
    assert "geometry_render_interrupted" in result["issues"]
    assert result["geometry"]["meshes"] == 2
    fault = result["geometry"]["renderFailures"][0]
    assert fault["message"] == "invalid draw" and fault["pass"] == "screen"


def test_separate_surfaces_inside_hole_need_design_review(chromium: None) -> None:
    result = _check("""
core.geometry = new THREE.TorusGeometry(1.5,.35,8,28)
wing.position.x = 0
wing.scale.setScalar(.35)
""")
    conn = result["geometry"]["connections"]
    assert not result["issues"]
    assert not conn["explicitDetached"]
    assert conn["surfaceHints"][0]["gap"] > 0.1
    assert "points" not in json.dumps(result["geometry"])


def test_no_claim_for_an_unobserved_scene() -> None:
    report = collect_geometry(
        json.dumps(
            dict(
                scenes=0,
                meshes=0,
                vertices=0,
                instances=0,
                skipped=0,
                unsupported=0,
                nodes=[],
                invalid=[],
                truncated=False,
            )
        ),
        0,
        0,
    )
    assert report["status"] == "unavailable"


@pytest.mark.parametrize(
    "bad",
    ["null", "{}", "1" * 1500001, '{"nodes":[],"invalid":[],"meshes":true}'],
    ids=["null", "empty", "unbounded", "incomplete"],
)
def test_untrusted_input_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        collect_geometry(bad, 0, 0)
