"""离线的造型、打光、装配动画、审片和布景回归。所有图像均为测试内构造的像素。"""

import json
from copy import deepcopy
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from toolkits.studio_chat.craft_architecture import Structures
from toolkits.studio_chat.craft_critic import Correction, compare, correct, metrics, save_version
from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_exposure import match_light
from toolkits.studio_chat.craft_layout import Layout, verify_space
from toolkits.studio_chat.craft_motion import Gesture, rig
from toolkits.studio_chat.craft_outline import outline
from toolkits.studio_chat.craft_refine import Polish, check_setting, revise_world
from toolkits.studio_chat.craft_reframe import reframe
from toolkits.studio_chat.craft_sculpt import sculpture
from toolkits.studio_chat.craft_setting import Replacement, Restage, recast
from toolkits.studio_chat.craft_stage import construct
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import motion_report, prepare_rest
from toolkits.studio_chat.workspace import encode, sha


def _lens(**options: object) -> Lens:
    return Lens.model_validate(
        {
            "title": "装配实验",
            "concept": "中性光线",
            "rect": [300, 210, 900, 450],
            "silhouette": "流线截面",
            "form": "organic",
            "motion": "wave",
            "horizonY": 345,
            "groundY": 570,
            "fov": 50,
            "sky": "#133454",
            "horizon": "#94aadb",
            "fog": "#9988aa",
            "extinction": 0.08,
            "ambient": 0.33,
            "bloom": 0.1,
            "sun": {"direction": [0.4, 0.7, 0.5], "shadows": False},
            "ground": "solid",
            "floorColor": "#244160",
            "wave": 0.1,
            "reflection": 0.4,
            **options,
        }
    )


def _body() -> Record:
    return {
        "materials": [{"id": "ink", "color": "#445566", "roughness": 0.8}],
        "pieces": [
            {
                "id": "shell",
                "kind": "loft",
                "material": "ink",
                "points": [
                    [350 + i * 50, 330 + (-1) ** i * 3, 0, radius, radius * 0.8]
                    for i, radius in enumerate((0, 52, 71, 88, 98, 102, 98, 88, 71, 52, 0))
                ],
            },
            {
                "id": "cap",
                "kind": "sphere",
                "material": "ink",
                "at": [540, 310, 75],
                "size": [40, 40, 40],
            },
        ],
    }


def _course(kind: str = "facade", **options: object) -> Record:
    return {
        "kind": kind,
        "side": "both",
        "near": 0.6,
        "far": 2.3,
        "gap": 0.33,
        "height": 0.55,
        "count": 3,
        "base": "#364455",
        "accent": "#fa9004",
        "irregularity": 0.5,
        **options,
    }


def _plan(**options: object) -> Layout:
    return Layout.model_validate(
        {
            "seed": 12,
            "courses": [_course(), _course("beacons", gap=0.28)],
            "lettering": ["A3"],
            "palette": ["#ffffff", "#88ccff"],
            "lampPower": 0.7,
            "solarDisc": False,
            "dust": [
                {
                    "kind": "mist",
                    "center": [580, 250, 1.2],
                    "size": [200, 40, 30],
                    "count": 25,
                    "color": "#ffcc44",
                    "direction": [3, 2, 1],
                }
            ],
            **options,
        }
    )


def _reference(dark: bool = False, blank: bool = False) -> bytes:
    base, foreground = ("#eeeeee", "#111111") if dark else ("#111111", "#eeeeee")
    with Image.new("RGB", (600, 350), base) as image, BytesIO() as stream:
        if not blank:
            draw = ImageDraw.Draw(image)
            draw.ellipse((168, 121, 432, 209), fill=foreground)
            draw.ellipse((198, 108, 200, 110), fill=foreground)
        image.save(stream, "PNG")
        return stream.getvalue()


def _session(journal: dict[str, bytes], image: bytes | None = None) -> CreativeSession:
    def forbidden(_: Record) -> Record:
        raise AssertionError("离线测试不得发起模型请求")

    return CreativeSession("合成试稿", forbidden, reference=image, journal=journal.__setitem__)


@pytest.mark.parametrize("setting", ["interior", "coast", "legacy", "unknown"])
def test_water_and_interior_use_authorized_space_review(setting: str) -> None:
    """允许真实的室内水域，复核只可调整空间类别。"""

    def respond(_: Record) -> Record:
        result = {"reason": "根据室内外空间关系判断", "setting": setting}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
        }

    journal: dict[str, bytes] = {}
    session = CreativeSession("水域", respond, journal=journal.__setitem__)
    scene = _plan(setting="interior")
    result = verify_space(session, _lens(ground="water"), scene)
    assert session.calls == 1
    assert result.courses == scene.courses
    assert (result.setting == "coast") == (setting == "coast")
    assert json.loads(journal["space-verification.json"])["changed"] == (setting == "coast")
    assert scene.setting == "interior"
    assert verify_space(_session({}), _lens(), scene) is scene
    session.budget = 9
    assert verify_space(session, _lens(ground="water"), scene) is scene
    assert session.calls == 1


def test_reframe_requires_reference_and_reserves_camera_and_review_budget() -> None:
    journal: dict[str, bytes] = {}
    model = sculpture(_lens(), _body())
    task = _session(journal)
    assert reframe(task, model, {"shell"}) == (model, None)
    limited = _session(journal, _reference())
    limited.budget = 8
    assert reframe(limited, model, {"shell"}) == (model, None)
    assert not journal


def test_reframe_preserves_an_exact_match_and_only_changes_photographic_properties() -> None:
    journal: dict[str, bytes] = {}
    lens = _lens()
    scene = construct(sculpture(lens, _body()), lens, _plan())
    scene.update(width=384, height=224, samples=1)
    before = encode(scene)
    task = _session(journal, render_scene(scene))
    result, decision = reframe(task, scene, {"shell", "cap"})
    assert decision is None and encode(result) == before == encode(scene)
    assert b'"samples":[' in journal["reframe-probes.json"]


@pytest.mark.parametrize("dark", [False, True])
def test_outline_tracks_body_ignoring_detached_speckles(dark: bool) -> None:
    line = outline(_reference(dark), _lens().rect)
    assert len(line) == 21
    x, y, radius = np.asarray(line).T
    assert (
        np.all(np.diff(x) > 0)
        and x[0] == pytest.approx(336, abs=10)
        and x[-1] == pytest.approx(864, abs=10)
    )
    assert np.max(np.abs(y - 330)) < 5
    assert radius[10] == pytest.approx(88, abs=8) and radius.max() > radius[0] * 2
    assert outline(None, _lens().rect) == []
    assert outline(_reference(blank=True), _lens().rect) == []
    assert outline(_reference(), [200, 100, 240, 500]) == []


def test_sculpture_uses_smooth_closed_sections_and_preserves_original() -> None:
    raw = _body()
    original = deepcopy(raw)
    hero = sculpture(_lens(), raw)
    assert raw == original
    sections = hero["meshes"][0]["sections"]
    assert len(sections) == 11 and sections[0][-2:] == sections[-1][-2:] == [0, 0]
    assert all(min(row[3:]) > 0 for row in sections[1:-1])
    # 去除控制点上的交错抖动，同时保持网格占比和端点拓扑。
    unfiltered = sculpture(_lens(form="assembly"), raw)
    rough = np.asarray(unfiltered["meshes"][0]["sections"])[:, 1]
    smooth = np.asarray(sections)[:, 1]
    assert np.std(np.diff(smooth, 2)) < np.std(np.diff(rough, 2)) * 0.4
    report = scene_report({**hero, "width": 240, "height": 140})
    visible = report["visibleObjects"]
    assert isinstance(visible, list) and "shell" in visible
    assert hero["camera"] == _lens().world()["camera"]


def test_lathe_accepts_reverse_profile_and_rejects_external_fields() -> None:
    raw = _body()
    profile = [[0, 80], [45, 40], [45, -40], [0, -80]]
    part: Record = {
        "kind": "lathe",
        "material": "ink",
        "id": "revolved",
        "at": [600, 350, 0],
        "profile": profile,
    }
    raw["pieces"] = [part]
    result = sculpture(_lens(form="assembly"), raw)
    tube = result["meshes"][0]["profile"]
    assert tube[0][1] == -tube[-1][1] < 0 and profile[0][1] == 80
    for invalid in (
        {"src": "untrusted"},
        {"profile": [[0, 0]]},
        {"profile": [[1, 0], [2, True]]},
        {"at": [600, 350, 10000]},
        {"profile": [[1, 0], [1, float("nan")]]},
    ):
        with pytest.raises(ValueError):
            sculpture(_lens(), {**raw, "pieces": [{**part, **invalid}]})


def test_organic_invalid_sections_and_triangle_budget_are_rejected() -> None:
    for bad in ([400, 327, 0, 0, 1], [400, 327, 0, -1, 2], [400, 327, 0, float("inf"), 2]):
        raw = _body()
        raw["pieces"][0]["points"][1] = bad
        with pytest.raises(ValueError):
            sculpture(_lens(), raw)
    raw = _body()
    raw["pieces"] = [
        {
            "id": str(i),
            "kind": "sphere",
            "at": [580 + i * 5, 345, 0],
            "material": "ink",
            "size": [10, 10, 10],
            "segments": 48,
        }
        for i in range(10)
    ]
    # 允许自动降低细分，必须保留全部实例、原始请求及硬面数上限。
    original = deepcopy(raw)
    adapted, geometry = prepare_rest(sculpture(_lens(), raw))
    assert len(adapted.objects) == 10 and len(geometry.triangles) <= 18500
    assert raw == original
    # 即使最低细分也超过预算的阵列仍必须拒绝。
    for piece in raw["pieces"]:
        piece.update(segments=8, count=48, step=[0, 10, 0])
    with pytest.raises(ValueError, match="预算"):
        sculpture(_lens(), raw)


def test_match_exposure_selects_lowest_measured_error_without_geometry_edits() -> None:
    lens = _lens()
    hero = sculpture(lens, _body())
    original = deepcopy(hero)
    log: dict[str, bytes] = {}
    assert match_light(_session(log), hero, lens.rect) == hero and not log
    adjusted = match_light(_session(log, _reference()), hero, lens.rect)
    record = json.loads(log["exposure.json"])
    probes = record["probes"]
    assert 2 <= len(probes) <= 5
    assert record["chosenError"] == min(row["error"] for row in probes) < probes[0]["error"]
    assert adjusted["materials"][0]["gain"] == min(probes, key=lambda row: row["error"])["gain"]
    assert 0.0625 <= adjusted["materials"][0]["gain"] <= 32
    assert adjusted["meshes"] == hero["meshes"] and adjusted["objects"] == hero["objects"]
    assert hero == original and "reference" not in adjusted


def _gesture(**changes: object) -> Gesture:
    return Gesture.model_validate(
        {
            "spine": "-x",
            "direction": [0, 1, 0],
            "angle": 15,
            "period": 2,
            "phase": 10,
            "cycles": 0.75,
            "ramp": 2,
            "travel": [3, 0, 0],
            "sway": [0, 2, 0],
            **changes,
        }
    )


@pytest.mark.parametrize("motion", ["rigid", "wave"])
def test_rig_uses_rendered_bounds_and_moves_entire_assembly(motion: str) -> None:
    lens = _lens(motion=motion)
    hero = sculpture(lens, _body())
    original = deepcopy(hero)
    posed = rig(hero, lens, _gesture())
    spec = posed["motions"][0]
    points = prepare_rest(hero)[1].triangles.reshape(-1, 3)
    length = float(np.ptp(points, axis=0).max())
    assert spec["type"] == motion and spec["objects"] == ["shell", "cap"]
    assert spec["offset"] == pytest.approx([0, length * 0.02, 0])
    assert spec["travel"] == pytest.approx([length * 0.01, 0, 0])
    if motion == "wave":
        assert spec["start"][0] == pytest.approx(points[:, 0].max())
        assert spec["end"][0] == pytest.approx(points[:, 0].min())
    else:
        np.testing.assert_allclose(spec["pivot"], (points.min(axis=0) + points.max(axis=0)) / 2)
    report = motion_report(posed, [0, 0.2, 0.45, 0.7, 0.85, 1])
    digests = report["geometrySha256"]
    assert report["movedObjects"] == ["shell", "cap"]
    assert isinstance(digests, list) and len(set(digests)) == 6
    assert hero == original
    with pytest.raises(ValueError):
        rig(hero, lens, _gesture(sway=[0, 31, 0]))


def test_correction_returns_independent_parts_and_material_bindings() -> None:
    raw = _body()
    original = deepcopy(raw)
    patch = Correction(diagnosis="增加全息表面", hologram=["ink"])
    result = correct(raw, patch)
    result["materials"][0]["color"] = "#00ffff"
    result["pieces"][0]["points"][0][0] = 123
    result["hologram"].clear()
    assert raw == original and patch.hologram == ["ink"]


def test_array_only_subject_counts_real_instances_in_motion_and_review() -> None:
    lens = _lens(form="assembly", motion="rigid")
    raw = _body()
    raw["pieces"] = [
        {
            "kind": "box",
            "material": "ink",
            "id": "row",
            "size": [80, 80, 40],
            "at": [360, 310, 0],
            "step": [130, 0, 0],
            "count": 4,
        }
    ]
    hero = sculpture(lens, raw)
    assert not hero["objects"] and len(hero["arrays"]) == 1
    posed = rig(hero, lens, _gesture())
    names = {f"row.0.{i}" for i in range(4)}
    assert set(posed["motions"][0]["objects"]) == names
    review = metrics(hero, render_scene({**hero, "width": 192, "height": 112}), names)
    assert review["instances"] == review["visible"] == 4 and review["subjectPixels"] > 0


def test_version_evidence_and_local_corrections() -> None:
    raw = _body()
    snapshot = deepcopy(raw)
    patch = Correction(
        diagnosis="减少额外零件", materials=[{"id": "ink", "color": "#cc8844"}], remove=["cap"]
    )
    corrected = correct(raw, patch)
    assert raw == snapshot and corrected["materials"][0]["color"] == "#cc8844"
    assert [piece["id"] for piece in corrected["pieces"]] == ["shell"]
    with pytest.raises(ValueError):
        correct(raw, Correction(diagnosis="无变化"))
    with pytest.raises(ValueError):
        correct(raw, Correction(diagnosis="无效部件", remove=["unknown"]))
    scene = {**sculpture(_lens(), corrected), "width": 192, "height": 112}
    log: dict[str, bytes] = {}
    png = save_version(_session(log), "check", scene)
    metadata = json.loads(log["check.json"])
    assert log["check.png"] == png and metadata["imageSHA256"] == sha(png)
    assert metadata["sceneSHA256"] == sha(encode(scene))
    assert render_scene(metadata["spec"]) == png
    review = metrics(scene, png, {"shell"}, png)
    assert review["distance"]["total"] == 0 and review["subjectPixels"] > 0
    assert review["visible"] == review["instances"] == 1 and not review["invisibleParts"]
    assert review["localContrast"] > 0 and len(review["luminance"]) == 3


def test_critic_blocks_visual_regressions_even_when_the_new_image_is_preferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before, after = _reference(), _reference(True)
    log: dict[str, bytes] = {}
    session = _session(log, before)

    # 只注入固定投票，不触达模型传输；先后次序由内容摘要决定。
    def vote(*args: object, attempts: int = 4) -> Record:
        assert attempts == 4
        return {
            "choice": "B" if sha(before) < sha(after) else "A",
            "reason": "候选对比",
            "passed": True,
            "remaining": [],
        }

    monkeypatch.setattr(CreativeSession, "ask", vote)
    base = {"subjectPixels": 100, "clipped": 0.01, "subjectEdge": [], "distance": {"total": 0.2}}
    accepted, decision = compare(
        session, "a", before, after, {"before": base, "after": base}, "完整三维画面"
    )
    assert accepted and decision["selectedImage"] == sha(after)
    worse = {
        "subjectPixels": 50,
        "clipped": 0.5,
        "subjectEdge": ["shell"],
        "distance": {"total": 0.3},
    }
    accepted, decision = compare(
        session, "b", before, after, {"before": base, "after": worse}, "完整三维画面"
    )
    assert (
        not accepted and len(decision["blockers"]) == 4 and decision["selectedImage"] == sha(before)
    )
    assert json.loads(log["b-decision.json"]) == decision and session.calls == 0


@pytest.mark.parametrize("ground", ["solid", "water"])
def test_stage_is_seeded_and_preserves_hero_and_one_ground(ground: str) -> None:
    lens = _lens(ground=ground)
    hero = rig(sculpture(lens, _body()), lens, _gesture())
    original = deepcopy(hero)
    plan = _plan(
        solarDisc=True,
        courses=[
            _course(),
            _course("span", side="cross"),
            _course("terrace", side="left"),
            _course("colonnade", side="right"),
        ],
    )
    world = construct(hero, lens, plan)
    assert hero == original and world == construct(hero, lens, plan)
    assert world["objects"][:2] == hero["objects"] and world["motions"] == hero["motions"]
    ids = [obj["id"] for obj in world["objects"]]
    assert ("ground" in ids) == (ground == "solid") and ("water" in world["effects"]) == (
        ground == "water"
    )
    assert "solar" in ids and len(ids) == len(set(ids)) and len(ids) <= 512
    assert world["effects"]["particles"][0]["count"] == 25
    assert any(m.get("surface", {}).get("kind") == "grid" for m in world["materials"])
    assert len(prepare_rest(world)[1].triangles) <= 40000
    assert render_scene({**world, "width": 180, "height": 105}).startswith(b"\x89PNG")


def test_architecture_caps_instances_and_reuses_materials() -> None:
    plan = _plan(courses=[_course("terrace", count=36), _course("beacons", count=30)])
    build = Structures(_lens(), plan, capacity=12, material_cap=4)
    assert build.material("#123456") == build.material("#123456")
    pieces = build.build()
    assert len(pieces["objects"]) == 12 and len(pieces["materials"]) <= 4
    assert len({item["mesh"] for item in pieces["objects"]}) == 1
    assert all(min(obj["scale"]) > 0 for obj in pieces["objects"])


@pytest.mark.parametrize("kind", ["gable", "masonry"])
def test_recast_changes_only_authorized_groups_and_keeps_budget(kind: str) -> None:
    plan = _plan(courses=[_course("beacons"), _course()])
    item = Replacement.model_validate({"index": 1, "kind": kind, "height": 0.23})
    part = Restage(diagnosis="验证近景替换", changes=[item])
    revised = recast(plan, part)
    assert revised.courses[0] == plan.courses[0] and plan.courses[1].kind == "facade"
    assert revised.courses[1].kind == kind and revised.courses[1].height == 0.23
    built = Structures(_lens(), revised, capacity=55, material_cap=9).build()
    assert 10 < len(built["objects"]) <= 55
    assert not any(m.get("surface", {}).get("kind") == "grid" for m in built["materials"])
    assert any(o["rotation"][2] for o in built["objects"]) == (kind == "gable")
    for changes in (
        [item, item],
        [item.model_copy(update={"index": 0})],
        [item.model_copy(update={"index": 8})],
    ):
        with pytest.raises(ValueError, match="白名单"):
            recast(plan, Restage(diagnosis="非法分组", changes=changes))


def test_setting_check_reserves_camera_calls_and_keeps_approved_or_referenced_scene() -> None:
    log: dict[str, bytes] = {}
    for image, passed, budget in [(None, True, 32), (_reference(), False, 32), (None, False, 11)]:
        task = _session(log, image)
        task.budget = budget
        vote = {"passed": passed}
        assert check_setting(task, _lens(), {}, _plan(), {}, b"", vote, None) == ({}, vote)
    assert not log


def test_stage_deducts_expanded_array_instances_without_rewriting_hero() -> None:
    lens = _lens(form="assembly", motion="rigid")
    raw = _body()
    row = {
        "kind": "box",
        "material": "ink",
        "id": "row",
        "size": [8, 8, 4],
        "at": [360, 310, 0],
        "step": [10, 0, 0],
        "count": 28,
    }
    raw["pieces"] = [row]
    hero = sculpture(lens, raw)
    snapshot = deepcopy(hero)
    dense = _plan(courses=[_course("beacons", count=36, near=1 + i, far=2 + i) for i in range(4)])
    result = construct(hero, lens, dense)
    scene, _ = prepare_rest(result)
    assert len(scene.objects) == 498
    assert len(result["objects"]) == 498 - 28
    assert result["arrays"] == hero["arrays"] and hero == snapshot
    assert [o.id for o in scene.objects if o.id.startswith("row.")] == [
        f"row.0.{i}" for i in range(28)
    ]
    # 地貌也要在展开后判定预算，拒绝时不触碰原稿。
    raw["pieces"] = [
        {**row, "id": name, "count": 232, "at": [100, y, 0]} for name, y in (("a", 300), ("b", 330))
    ]
    large = sculpture(lens, raw)
    plan = _plan(courses=[_course("ridge", side="back"), _course("beacons")])
    with pytest.raises(ValueError, match="地貌预算"):
        construct(large, lens, plan)


def test_stage_preserves_natural_geometry_and_bounds_particle_volume() -> None:
    lens = _lens()
    hero = sculpture(lens, _body())
    dust = [
        {
            "kind": kind,
            "count": 2200,
            "center": [600, 300, 1 + i * 0.1],
            "direction": [0, 0, 1],
            "size": [100, 20, 15],
            "color": "#ccddff",
        }
        for i, kind in enumerate(("mist", "halo", "ribbon", "mist", "ribbon"))
    ]
    plan = _plan(
        courses=[_course("ridge", side="back", near=1.6, far=2.5), _course("grove", count=5)],
        dust=dust,
    )
    scene = construct(hero, lens, plan)
    assert scene == construct(hero, lens, plan)
    meshes = [m for m in scene["meshes"] if m["type"] == "mesh"]
    assert len(meshes) >= 2 and all(m["vertices"] and m["faces"] for m in meshes)
    assert len(prepare_rest(scene)[1].triangles) <= 40000
    fields = scene["effects"]["particles"]
    assert len(fields) == len({p["seed"] for p in fields}) == 5
    assert 0 < sum(p["count"] for p in fields) <= 8192
    assert all(min(p["size"]) > 0 and p["velocity"][2] > 0 for p in fields)
    changed = construct(hero, lens, _plan(seed=999, courses=plan.courses, dust=dust))
    assert changed["meshes"] != scene["meshes"] and changed["objects"][:2] == scene["objects"][:2]


def test_world_revision_rebuilds_placement_without_mutating_inputs() -> None:
    lens, plan = _lens(), _plan()
    hero = sculpture(lens, _body())
    before = deepcopy((lens, plan, hero))
    part = {"type": "box", "at": [0, 20, 0], "size": [12, 40, 20], "color": "#cccccc"}
    cluster = {"x": 100, "y": 0, "depth": 1.2, "count": 3, "step": [50, 0, 0], "parts": [part]}
    patch = Polish.model_validate(
        {
            "diagnosis": "调整景深和局部灯光",
            "updates": [{"index": 0, "set": {"gap": 0.4}}],
            "lighting": {"ambient": 0.6, "sky": "#446622"},
            "clusters": [cluster],
            "dustPower": 2.0,
            "lampPower": 0.4,
        }
    )
    changed = revise_world(lens, hero, plan, patch)
    assert (lens, plan, hero) == before
    assert changed["ambient"] == 0.6 and changed["background"] == "#446622"
    assert changed["effects"]["particles"][0]["intensity"] == pytest.approx(1.7)
    extra = [item for item in changed["objects"] if item["id"].startswith("extra")]
    assert len(extra) == 3 and len({o["material"] for o in extra}) == 1
    assert len({o["position"][0] for o in extra}) == 3
    assert changed["objects"][:2] == hero["objects"]
    rejected: list[Record] = [
        {"lighting": {"camera": {}}},
        {"updates": [{"index": 9, "set": {"gap": 0.3}}]},
        {"updates": [{"index": 0, "set": {"kind": "grove"}}]},
        {"clusters": [{**cluster, "parts": [{**part, "size": [0, 1, 1]}]}]},
    ]
    for invalid in rejected:
        with pytest.raises(ValueError):
            revise_world(lens, hero, plan, Polish.model_validate({"diagnosis": "无效", **invalid}))
    assert (lens, plan, hero) == before
