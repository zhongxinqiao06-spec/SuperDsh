"""自然布景只使用合成镜头，验证可见空间、稳定重绘和展开预算。"""

import pytest

from toolkits.studio_chat.craft_design import Lens
from toolkits.studio_chat.craft_layout import Course, Layout
from toolkits.studio_chat.craft_terrain import terrain
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.scene_geometry import prepare


def _lens() -> Lens:
    return Lens.model_validate(
        {
            "title": "远近层次",
            "concept": "起伏地平线与两岸树丛",
            "rect": [400, 200, 800, 440],
            "silhouette": "主体外轮廓",
            "form": "organic",
            "motion": "rigid",
            "horizonY": 400,
            "groundY": 508,
            "fov": 49,
            "sky": "#4381b4",
            "horizon": "#ffdcba",
            "fog": "#bdc8ce",
            "extinction": 0.14,
            "ambient": 0.45,
            "sun": {"direction": [-1, 1, -0.3], "color": "#ffe4bc", "intensity": 1.4},
            "bloom": 0.15,
            "ground": "water",
            "floorColor": "#184063",
            "wave": 0.17,
            "reflection": 0.85,
        }
    )


def _layers() -> Layout:
    return Layout.model_validate(
        {
            "seed": 229,
            "lettering": [],
            "palette": ["#1d2d42", "#78bfcf"],
            "lampPower": 0,
            "dust": [],
            "solarDisc": False,
            "courses": [
                {
                    "kind": "ridge",
                    "side": "back",
                    "near": 2.1,
                    "far": 4.3,
                    "gap": 0,
                    "height": 1.8,
                    "count": 8,
                    "base": "#465671",
                    "accent": "#e7ddca",
                    "irregularity": 0.94,
                },
                {
                    "kind": "ridge",
                    "side": "both",
                    "near": 0.35,
                    "far": 3.5,
                    "gap": 0.54,
                    "height": 0.38,
                    "count": 12,
                    "base": "#152c2a",
                    "accent": "#72904d",
                    "irregularity": 0.83,
                },
                {
                    "kind": "grove",
                    "side": "both",
                    "near": 0.36,
                    "far": 3.2,
                    "gap": 0.34,
                    "height": 0.31,
                    "count": 27,
                    "base": "#082431",
                    "accent": "#4d8b58",
                    "irregularity": 0.86,
                },
            ],
        }
    )


def landscape() -> Record:
    lens, plan = _lens(), _layers()
    world = lens.world()
    for i, item in enumerate(plan.courses):
        for key, parts in terrain(lens, plan, item, i, 3450).items():
            world.setdefault(key, []).extend(parts)
    return world


@pytest.mark.parametrize("side", ["back", "left", "right", "both", "cross"])
@pytest.mark.parametrize("kind", ["ridge", "grove"])
@pytest.mark.parametrize("budget,count", [(2000, 36), (3450, 23), (4500, 1)])
def test_terrain_is_budgeted_and_reproducible(
    side: str, kind: str, budget: int, count: int
) -> None:
    lens, plan = _lens(), _layers()
    course = Course.model_validate(
        plan.courses[1].model_dump() | {"kind": kind, "side": side, "count": count}
    )
    data = terrain(lens, plan, course, 3, budget)
    assert set(data) == {"materials", "meshes", "objects"}
    assert len(data["objects"]) <= 42 and len(data["materials"]) <= 4 and len(data["meshes"]) <= 4
    assert data == terrain(lens, plan, course, 3, budget)
    assert data != terrain(lens, plan.model_copy(update={"seed": 5}), course, 3, budget)
    _, geometry = prepare(lens.world() | data)
    assert 0 < len(geometry.triangles) <= budget
    assert geometry.triangles[:, :, 1].min() == pytest.approx(0)
    if side in {"left", "right"}:
        coords = geometry.triangles[:, :, 0]
        assert coords.max() < 0 if side == "left" else coords.min() > 0


def test_multiple_courses_remain_visible_with_shared_depth() -> None:
    world = landscape()
    world.update(width=288, height=168)
    report = scene_report(world)
    ids = report["visibleObjects"]
    assert isinstance(ids, list)
    assert all(any(name.startswith(f"land_{i}_") for name in ids) for i in range(3))
    assert len(render_scene(world)) > 4000


def test_non_natural_course_and_insufficient_budget_fail() -> None:
    lens, plan = _lens(), _layers()
    with pytest.raises(ValueError, match="三角面"):
        terrain(lens, plan, plan.courses[2], 0, 40)
    with pytest.raises(ValueError, match="自然层"):
        terrain(lens, plan, plan.courses[0].model_copy(update={"kind": "span"}), 0, 3000)


def test_extreme_valid_depth_and_shallow_ridge_respect_instance_limits() -> None:
    lens, plan = _lens(), _layers()
    course = Course.model_validate(
        plan.courses[0].model_dump() | {"near": 0.12, "far": 16, "height": 0.001}
    )
    result = terrain(lens, plan, course, 0, 3450)
    assert 2 <= len(result["objects"]) <= 4
    _, geometry = prepare(lens.world() | result)
    assert len(geometry.triangles) <= 3450
