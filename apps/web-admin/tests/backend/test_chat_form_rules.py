"""主体制网前的几何矛盾测试。只使用数值约束，不读名词、既有验收稿或模型配置。"""

import json
from copy import deepcopy
from math import cos, radians, sin, sqrt

import pytest

from toolkits.studio_chat.craft_form_rules import form_issues
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _check(
    profile: str | None,
    kind: str,
    axis: list[float],
    size: list[float],
    cavity: str = "none",
    widths: tuple[float, float, float] = (0.8, 1.0, 0.8),
) -> list[str]:
    plan = {"members": [{"id": "unit", "tier": "core", "profile": profile, "shape": "原型"}]}
    form = dict(
        id="unit",
        axis=axis,
        kind=kind,
        size=size,
        sections=[[u, w] for u, w in zip((0.1, 0.5, 0.9), widths, strict=True)],
        cavity=cavity,
    )
    target = Structure.model_validate({"forms": [form], "supports": [], "branches": []})
    original = deepcopy((plan, target.model_dump()))
    rows = form_issues(plan, target)
    assert (plan, target.model_dump()) == original
    assert rows == form_issues(plan, target)
    json.dumps(rows, allow_nan=False)
    for row in rows:
        assert set(row) == {"id", "code", "reason"}
        assert row["id"] == "unit" and row["code"].isascii()
        assert "请" in row["reason"]
    return [row["code"] for row in rows]


@pytest.mark.parametrize(
    ("profile", "kind", "axis", "size", "expected"),
    [
        ("rod", "long", [0, 0, -1], [200, 16, 6], "long_axis"),
        ("volume", "long", [0, 1, 0.9], [5, 200, 5], "long_axis"),
        (None, "normal", [-1, 0, 0], [300, 200, 6], "normal_axis"),
        ("sheet", "normal", [1, 0.1, -0.2], [110, 80, 4], "normal_axis"),
        ("sheet", "normal", [0, 0, 1], [150, 100, 90], "sheet_thick"),
        ("rod", "long", [1, 0, 0], [101, 100, 95], "rod_short"),
        ("volume", "normal", [0, 0, 1], [100, 75, 0.3], "flat_volume"),
    ],
)
def test_conflicts_have_stable_codes_under_sign_and_scale(
    profile: str | None, kind: str, axis: list[float], size: list[float], expected: str
) -> None:
    assert _check(profile, kind, axis, size) == [expected]
    assert _check(profile, kind, [-2 * v for v in axis], [0.25 * d for d in size]) == [expected]


@pytest.mark.parametrize("angle", [0, 5, 19, 37, 45, 67, 80, 90, 138, 180, 216])
def test_real_oblique_world_envelopes_keep_valid_axial_and_normal_directions(angle: int) -> None:
    u, v = cos(radians(angle)), sin(radians(angle))
    # 围绕 Z 轴将原型旋转，计算三维世界包络，而非局部长宽厚。
    long_size = [150 * abs(u) + 4 * abs(v), 150 * abs(v) + 4 * abs(u), 4.0]
    assert not _check("rod", "long", [u, v, 0], long_size)
    normal_size = [60 * abs(v) + 3 * abs(u), 60 * abs(u) + 3 * abs(v), 60.0]
    assert not _check("sheet", "normal", [u, v, 0], normal_size)
    assert not _check("ring", "normal", [u, v, 0], normal_size, "through")


def test_diagonal_and_symmetric_shapes_do_not_imply_a_unique_world_axis() -> None:
    assert not _check("rod", "long", [1, -1, 1], [80, 80, 80])
    assert not _check("sheet", "normal", [1, 1, 0], [150, 150, 8])
    assert not _check("sheet", "normal", [1, 1, 1], [100, 100, 100])
    assert not _check("volume", "normal", [0, 1, 0], [20, 20.1, 21])
    assert not _check("volume", "long", [1, 1, 0], [200, 200, 10])
    assert not _check("volume", "free", [1, 0, 0], [100, 105, 95])
    assert not _check("sheet", "long", [1, 0, 0], [200, 36, 3])


def test_revolution_constraints_only_apply_to_rotational_profiles() -> None:
    axis = [0.0, 0.0, 1.0]
    dims = [125.0, 32.0, 8.0]
    assert _check("ring", "normal", axis, dims, "through") == ["round_span"]
    assert _check("basin", "normal", axis, dims, "bowl") == ["round_span"]
    assert not _check("volume", "normal", axis, dims, "through")
    assert not _check("sheet", "normal", axis, dims, "bowl")


def test_distinguish_aperture_from_transverse_width() -> None:
    axis = [0.0, 0.0, -2.0]
    dims = [80.0, 80.0, 12.0]
    assert _check("ring", "normal", axis, dims, "none") == ["cavity"]
    assert _check("basin", "normal", axis, dims, "through") == ["cavity"]
    assert _check("ring", "normal", axis, dims, "through", (0.1, 1, 0.1)) == ["ring_section"]
    assert not _check("volume", "normal", axis, dims, "through", (0.1, 1, 0.1))
    assert _check("basin", "normal", axis, dims, "bowl", (1, 0.6, 0.2)) == ["bowl_order"]
    assert not _check("volume", "normal", axis, dims, "bowl", (1, 0.6, 0.2))
    assert not _check("basin", "normal", axis, dims, "bowl", (0.3, 0.9, 0.8))
    assert not _check("basin", "normal", axis, dims, "bowl", (sqrt(0.1), sqrt(0.5), sqrt(0.9)))


def test_multi_instance_checks_only_the_requested_prototype_without_guessing_from_text() -> None:
    plan: Record = {
        "members": [
            {"id": "one", "tier": "core", "profile": "rod", "shape": "圆盘", "count": 20},
            {"id": "two", "tier": "core", "profile": "ring", "shape": "细杆", "count": 2},
            {"id": "base", "tier": "detail", "profile": "basin"},
        ]
    }
    common = dict(axis=[0, 0, 1], size=[4, 4, 100], sections=[[0.1, 1], [0.5, 1], [0.9, 1]])
    structure = Structure.model_validate(
        dict(
            forms=[
                dict(id="one", kind="long", cavity="none", **common),
                dict(id="two", kind="normal", cavity="through", **common),
            ],
            branches=[],
            supports=[],
        )
    )
    structure.bind(plan)
    rows = form_issues(plan, structure)
    assert [(row["id"], row["code"]) for row in rows] == [("two", "normal_axis")]
