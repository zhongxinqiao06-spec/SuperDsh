"""制网前的空间约束求解回归。通用盒包络不推断题材、材质或真实网格接触。"""

from copy import deepcopy
from math import inf, nan

import pytest

from toolkits.studio_chat.craft_anchor_solver import solve_anchors, solve_span
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import joint_gaps


def _link(child: str, parent: str, side: str, **extras: object) -> Record:
    return dict(child=child, parent=parent, side=side, **extras)


@pytest.mark.parametrize("side", ["x+", "x-", "y+", "y-", "z+", "z-"])
def test_bidirectional_face_with_gap_and_tangent_offset(side: str) -> None:
    axis = "xyz".index(side[0])
    offset = [0.25, -0.25, 0.5]
    offset[axis] = 0.0
    sizes = {"a": [16.0, 10.0, 4.0], "b": [4.0, 2.0, 1.0]}
    fixed = {"a": [-5.0, 2.0, 0.0]}
    links = [_link("b", "a", side, offset=offset, gap=0.5)]
    copy = deepcopy((sizes, fixed, links))
    expected = [fixed["a"][i] + sizes["a"][i] * offset[i] / 2 for i in range(3)]
    expected[axis] += (1 if side[1] == "+" else -1) * (
        (sizes["a"][axis] + sizes["b"][axis]) / 2 + 0.5
    )
    result = solve_anchors(sizes, fixed, links)
    assert result == {"a": fixed["a"], "b": expected}
    assert solve_anchors(sizes, {"b": expected}, links) == result
    result["a"][0] += 1
    assert (sizes, fixed, links) == copy


def test_consistent_cycle_and_permuted_multi_anchor_graph() -> None:
    sizes = {k: [2.0, 2.0, 2.0] for k in ("a", "b", "c", "d", "extra")}
    fixed = {"a": [1.0, 1.0, 1.0], "c": [3.0, 1.0, 3.0]}
    links = [
        _link("b", "a", "x+"),
        _link("c", "b", "z+"),
        _link("d", "c", "x-"),
        _link("a", "d", "z-"),
        _link("extra", "a", "y+"),
    ]
    expected = {**fixed, "b": [3, 1, 1], "d": [1, 1, 3], "extra": [1, 3, 1]}
    assert solve_anchors(sizes, fixed, links) == expected
    assert solve_anchors(sizes, {"a": fixed["a"]}, links[::-1]) == expected
    assert solve_anchors(sizes, fixed, links * 2) == expected
    links[2]["gap"] = 0.5
    with pytest.raises(ValueError, match=r"锚点冲突.*残差 .*0.5"):
        solve_anchors(sizes, {"a": fixed["a"]}, links)


def test_floating_closed_group_does_not_inherit_unrelated_anchor() -> None:
    with pytest.raises(ValueError, match="浮动组件.*b、c"):
        solve_anchors(
            {key: [1, 1, 1] for key in ("a", "b", "c")},
            {"a": [0, 0, 0]},
            [_link("c", "b", "x+"), _link("b", "c", "x-")],
        )


def test_single_fixed_center_with_no_links_is_allowed() -> None:
    assert solve_anchors({"body": [1, 1, 1]}, {"body": [0, 0, 1]}, []) == {"body": [0, 0, 1]}


def test_tangent_overlap_must_be_positive_even_at_a_gap() -> None:
    sizes = {"a": [4.0, 2.0, 8.0], "b": [2.0, 6.0, 2.0]}
    fixed = {"a": [0.0, 0.0, 0.0]}
    # 中心可以伸出父件轮廓，但必须有实际投影交集。恰在边缘只有一条线。
    assert solve_anchors(sizes, fixed, [_link("b", "a", "y+", offset=[1.25, 0, 0])])["b"] == [
        2.5,
        4,
        0,
    ]
    with pytest.raises(ValueError, match="无面积重叠"):
        solve_anchors(sizes, fixed, [_link("b", "a", "y+", offset=[1.5, 0, 0], gap=0.2)])


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_span_updates_only_axial_length_and_replays_both_constraints(axis: int) -> None:
    key = "xyz"[axis]
    sizes = {"a": [2.0] * 3, "b": [4.0] * 3, "bridge": [1.0] * 3}
    fixed = {"a": [0.0] * 3, "b": [0.0] * 3}
    fixed["b"][axis] = 12
    fixed["b"][(axis + 1) % 3] = 0.5
    offset = [0.0] * 3
    offset[(axis + 1) % 3] = 0.5
    start = _link("bridge", "a", key + "+", gap=0.5, offset=offset)
    end = _link("bridge", "b", key + "-", gap=1)
    expected_center = [0.0] * 3
    expected_center[axis] = 5.25
    expected_center[(axis + 1) % 3] = 0.5
    expected_size = [1.0] * 3
    expected_size[axis] = 7.5
    expected = expected_center, expected_size
    original = deepcopy((sizes, fixed, start, end))
    assert solve_span(sizes, fixed, start, end) == expected
    assert solve_span(sizes, fixed, end, start) == expected
    assert (sizes, fixed, start, end) == original
    with pytest.raises(ValueError, match="锚点冲突"):
        solve_anchors(sizes, fixed, [start, end])
    actual = solve_anchors({**sizes, "bridge": expected_size}, fixed, [start, end])
    assert actual == {**fixed, "bridge": expected_center}
    assert solve_span(sizes, actual, start, end) == expected


@pytest.mark.parametrize(
    ("second", "at", "reason"),
    [
        (_link("bar", "b", "x-"), [1, 0, 0], "跨度"),
        (_link("bar", "b", "x-", gap=2), [4, 0, 0], "跨度"),
        (_link("bar", "b", "x-"), [8, 1, 0], "切向.*残差"),
        (_link("bar", "b", "x-"), [9000, 0, 0], "跨度"),
        (_link("bar", "b", "x+"), [8, 0, 0], "同轴相向"),
        (_link("bar", "b", "z-"), [8, 0, 0], "同轴相向"),
        (_link("bar", "a", "x-"), [8, 0, 0], "固定父件"),
        (_link("a", "b", "x-"), [8, 0, 0], "同一子件"),
    ],
)
def test_span_rejects_unreachable_placements(second: Record, at: list[float], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        solve_span(
            {"a": [2, 2, 2], "b": [2, 2, 2], "bar": [1, 1, 1]},
            {"a": [0, 0, 0], "b": at},
            _link("bar", "a", "x+"),
            second,
        )


def test_compiled_span_contacts_both_faces_but_proxy_cannot_certify_curves() -> None:
    sizes = {"left": [4.0] * 3, "right": [4.0] * 3, "bar": [1.0] * 3}
    fixed = {"left": [-5.0, 0.0, 0.0], "right": [5.0, 0.0, 0.0]}
    start = _link("bar", "left", "x+", offset=[0, 0.8, 0])
    end = _link("bar", "right", "x-", offset=[0, 0.8, 0], gap=0.25)
    center, size = solve_span(sizes, fixed, start, end)
    scene: Record = dict(
        width=160,
        height=120,
        camera=dict(eye=[0, 1, 16], target=[0, 0, 0]),
        materials=[dict(id="ink", color="#ac6b30")],
        meshes=[dict(id="anchor", type="box"), dict(id="rod", type="box")],
        objects=[
            dict(id=k, mesh="anchor", material="ink", position=point, scale=sizes[k])
            for k, point in fixed.items()
        ]
        + [dict(id="bar", mesh="rod", material="ink", position=center, scale=size)],
    )
    pairs = [("bar", "left"), ("bar", "right")]
    assert joint_gaps(scene, pairs) == pytest.approx([0, 0.25])
    # 相同包络下球体边缘内收，后续真实三角面复核必须能发现两处实际间隙。
    scene["meshes"][0]["type"] = "sphere"
    a, b = joint_gaps(scene, pairs)
    assert a > 0 and b > 0.25


def test_minimum_span_at_large_coordinates_is_reusable() -> None:
    sizes = {"a": [2.0] * 3, "b": [2.0] * 3, "bar": [1.0] * 3}
    fixed = {"a": [1000.0, 0.0, 0.0], "b": [1002.01, 0.0, 0.0]}
    links = [_link("bar", "a", "x+"), _link("bar", "b", "x-")]
    center, size = solve_span(sizes, fixed, links[0], links[1])
    assert size[0] == 0.01
    assert solve_anchors({**sizes, "bar": size}, fixed, links)["bar"] == pytest.approx(center)


def test_span_never_moves_an_existing_anchor() -> None:
    with pytest.raises(ValueError, match="bar 锚点冲突"):
        solve_span(
            {"a": [2, 2, 2], "b": [2, 2, 2], "bar": [1, 1, 1]},
            {"a": [0, 0, 0], "b": [8, 0, 0], "bar": [3, 0, 0]},
            _link("bar", "a", "x+"),
            _link("bar", "b", "x-"),
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"child": "a"},
        {"parent": "unknown"},
        {"side": "x"},
        {"outside": True},
        {"gap": False},
        {"gap": -1},
        {"gap": inf},
        {"offset": [1, 0, 0]},
        {"offset": [0, nan, 0]},
        {"offset": [0, 0, 0, 0]},
        {"offset": [0, False, 0]},
    ],
)
def test_invalid_link_fields(changes: Record) -> None:
    with pytest.raises(ValueError):
        solve_anchors(
            {"a": [1, 1, 1], "b": [1, 1, 1]},
            {"a": [0, 0, 0]},
            [{**_link("b", "a", "x+"), **changes}],
        )


def test_coordinate_size_and_work_limits() -> None:
    invalid: list[list[float]] = [
        [0, 1, 1],
        [-1, 1, 1],
        [1, nan, 2],
        [1, 1],
        [True, 1, 2],
        [1, 5001, 1],
    ]
    for size in invalid:
        with pytest.raises(ValueError):
            solve_anchors({"a": size}, {"a": [0, 0, 0]}, [])
    with pytest.raises(ValueError):
        solve_anchors({"a": [1, 1, 1]}, {"a": [0, inf, 0]}, [])
    with pytest.raises(ValueError, match="没有尺寸"):
        solve_anchors({"a": [1, 1, 1]}, {"b": [0, 0, 0]}, [])
    with pytest.raises(ValueError, match="超限"):
        solve_anchors(
            {"a": [2, 2, 2], "b": [1, 1, 1]}, {"a": [9999, 0, 0]}, [_link("b", "a", "x+")]
        )
    with pytest.raises(ValueError, match="26"):
        solve_anchors({f"m{i}": [1, 1, 1] for i in range(27)}, {}, [])
    with pytest.raises(ValueError, match="64"):
        solve_anchors(
            {"a": [2, 2, 2], "b": [1, 1, 1]}, {"a": [0, 0, 0]}, [_link("b", "a", "x+")] * 65
        )
