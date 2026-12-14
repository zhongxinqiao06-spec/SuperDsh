"""粗模阶段只消费空间骨架，独立核验深度排序、真实折返与重建质量保护。"""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import numpy as np
import pytest

from toolkits.studio_chat.craft_proxy import prefer_proxy, probe_proxy
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record


def _part(p: list[float], q: list[float], r: float = 1.0) -> Record:
    return dict(start=p, end=q, radius=[r, r])


def _data(*names: str) -> tuple[Record, Structure]:
    plan: Record = dict(
        members=[dict(id=k, tier="core", joint="free", show=True) for k in names], joints=[]
    )
    t = Structure.model_validate(
        dict(
            forms=[
                dict(
                    id=k,
                    kind="long",
                    size=[2, 6, 2],
                    axis=[0, 1, 0],
                    sections="constant",
                    cavity="none",
                )
                for k in names
            ],
            branches=[],
            supports=[],
        )
    )
    return plan, t


def _arm() -> tuple[Record, Structure, Record]:
    p, t = _data("fixed", "link")
    p["chains"] = [dict(parts=["fixed", "link"])]
    p["members"][1].update(parent="fixed", joint="touch")
    return p, t, dict(fixed=_part([0, 0, 0], [0, 6, 0]), link=_part([0, 6, 0], [1, 0, 0]))


def test_turnback_and_rebuild_preserve_authored_angle() -> None:
    plan, t, parts = _arm()
    source = deepcopy(parts)
    a = probe_proxy(plan, t, parts)
    assert source == parts and "fold.fixed→link" in a["faults"]
    assert a["chains"][0]["reachRatio"] < 0.1
    parts["link"] = _part([0, 6, 0], [6, 6, 0])
    b = probe_proxy(plan, t, parts)
    assert not b["issues"] and prefer_proxy(a, b)
    assert not prefer_proxy(b, a) and not prefer_proxy(b, b)
    plan["chains"][0]["angles"] = [170.5376777919744]
    assert "fold.fixed→link" not in probe_proxy(plan, t, source)["faults"]


def test_depth_order_does_not_depend_on_drawing_order() -> None:
    p, t = _data("near", "far")
    parts = dict(near=_part([0, -3, 2], [0, 3, 2]), far=_part([0, -3, -2], [0, 3, -2]))
    r = probe_proxy(p, t, parts)
    assert r["visibility"]["near"][0] == 1
    assert r["visibility"]["far"][0] == 0
    assert r["blockers"]["far"][0] == "near"
    assert not r["issues"] and r["best"]["far"] > 0.5
    t.forms.reverse()
    p["members"].reverse()
    assert probe_proxy(p, t, dict(reversed(parts.items()))) == r


def test_parallel_endcap_and_elliptical_visibility() -> None:
    p, t = _data("near", "far")
    parts = dict(near=_part([0, 0, 4], [0, 0, 1]), far=_part([0, 0, -4], [0, 0, -1]))
    parts["near"]["radius"] = [1, 0.5]
    r = probe_proxy(p, t, parts)
    assert r["visibility"]["far"][0] == pytest.approx(0.5, abs=0.025)
    assert r["visibility"]["near"][0] == 1
    assert not r["issues"]


@pytest.mark.parametrize("relation", ["touch", "inside", "insert", "support", "joint"])
def test_attachment_is_not_unrelated_penetration(relation: str) -> None:
    p, t = _data("shell", "insert")
    parts = dict(shell=_part([0, -5, 0], [0, 5, 0], 4), insert=_part([0, -3, 0], [0, 3, 0]))
    r = probe_proxy(p, t, parts)
    assert set(r["faults"]) == {"collision.insert.shell", "occluded.insert"}
    if relation == "support":
        t = Structure.model_validate(
            {**t.model_dump(), "supports": [{"load": "insert", "bases": ["shell"]}]}
        )
    elif relation == "joint":
        p["joints"] = [dict(child="insert", parent="shell")]
    else:
        p["members"][1].update(parent="shell", joint=relation)
    if relation == "insert":
        t.forms[0].cavity = "open"
    outcome = probe_proxy(p, t, parts)
    assert not outcome["collisions"]
    if relation in {"insert", "inside"}:
        assert not outcome["issues"]


def test_real_collisions_are_not_projection_overlaps() -> None:
    p, t = _data("cross", "bar")
    parts = dict(cross=_part([0, -4, 0], [0, 4, 0]), bar=_part([-4, 0, 0], [4, 0, 0]))
    hit = probe_proxy(p, t, parts)
    assert hit["collisions"][0]["penetration"] == pytest.approx(1.0)
    parts["bar"] = _part([-4, 0, 2], [4, 0, 2])
    separate = probe_proxy(p, t, parts)
    assert not separate["collisions"] and prefer_proxy(hit, separate)
    assert not prefer_proxy(separate, {**hit, "score": 100.0})


def test_gap_and_self_collision_are_independent() -> None:
    p, t, parts = _arm()
    parts["link"]["start"] = [0, 6.5, 0]
    r = probe_proxy(p, t, parts)
    assert set(r["faults"]) == {"gap.fixed→link", "fold.fixed→link"}


def test_under_support_cannot_be_upside_down() -> None:
    p, t = _data("shaft", "head")
    t = Structure.model_validate(
        {**t.model_dump(), "supports": [dict(load="head", bases=["shaft"])]}
    )
    parts = dict(shaft=_part([-5, 0, 0], [0, 2, 0], 0.1), head=_part([0, 0, 0], [0, 2, 0]))
    assert "support.shaft.head" in probe_proxy(p, t, parts)["faults"]
    parts["head"] = _part([0, 2, 0], [0, 4, 0])
    assert not probe_proxy(p, t, parts)["issues"]


def test_subpixel_projection_does_not_count_as_occluded() -> None:
    p, t = _data("local", "remote")
    parts = dict(local=_part([0, 0, 0], [0, 4, 0]), remote=_part([1e5, 0, 0], [1e5, 4, 0]))
    r = probe_proxy(p, t, parts)
    assert not r["issues"] and r["best"] == {} and r["score"] == 0
    assert r["visibility"]["local"] == [None, None, None]


def test_prefer_proxy_rejects_missing_evidence_or_new_failure() -> None:
    p, t, parts = _arm()
    r = probe_proxy(p, t, parts)
    assert not prefer_proxy({}, r) and not prefer_proxy(r, {})
    patches: list[Record] = [
        dict(parts=["fixed"]),
        dict(best={}),
        dict(faults={"other": 1}),
        dict(score=np.nan),
    ]
    for patch in patches:
        assert not prefer_proxy(r, {**r, "score": 100, **patch})
    b = deepcopy(r)
    b["score"] = 100
    b["visibility"]["fixed"][0] = 0
    assert not prefer_proxy(r, b)


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        [0, 0],
        [None, 0],
        [np.nan, 1],
        [1, np.inf],
        [-1, 1],
        [1e50, 1],
        [True, True],
        ["1", 2],
        np.array(2),
    ],
)
def test_reject_invalid_radii(invalid: object) -> None:
    p, t, parts = _arm()
    parts["link"]["radius"] = invalid
    with pytest.raises(ValueError):
        probe_proxy(p, t, parts)


def test_invalid_extent_and_missing_part() -> None:
    p, t, parts = _arm()
    parts["link"]["end"] = parts["link"]["start"]
    with pytest.raises(ValueError):
        probe_proxy(p, t, parts)
    del parts["link"]
    with pytest.raises(ValueError):
        probe_proxy(p, t, parts)


def test_relative_scale_concurrency_and_json_roundtrip() -> None:
    p, t, parts = _arm()
    r = probe_proxy(p, t, parts)
    transformed = {
        k: {
            field: (np.asarray(values) * 8 + (0 if field == "radius" else 10)).tolist()
            for field, values in item.items()
        }
        for k, item in parts.items()
    }
    assert r["visibility"] == probe_proxy(p, t, transformed)["visibility"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        batch = list(pool.map(lambda _: probe_proxy(p, t, parts), range(8)))
    assert all(json.loads(json.dumps(item, allow_nan=False)) == r for item in batch)
