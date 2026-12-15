"""自由程序装配证据的保守边界与资源上限。"""

import json
from typing import Any

import pytest

from toolkits.studio_chat.program_contacts import inspect_connections


def _mesh(key: int, x: float, size: float = 1, **extra: Any) -> dict[str, Any]:
    return {
        "id": key,
        "parent": 10,
        "group": 20,
        "groupName": "assembly",
        "name": str(key),
        "kind": "BufferGeometry",
        "lo": [x, 0, 0],
        "hi": [x + size, 1, 1],
        "line": 34,
        **extra,
    }


def test_explicit_connection_checks_specified_target_not_nearest() -> None:
    report = inspect_connections([_mesh(1, 0), _mesh(2, 1), _mesh(3, 2, attachTo=1, group=30)])
    assert report["checked"] == 1 and report["explicitDetached"] == 1
    row = report["detached"][0]
    assert row["id"] == 3 and row["other"] == 1 and row["line"] == 34 and row["explicit"]
    assert 0.999 < row["gap"] <= 1
    assert row["ratio"] == pytest.approx(1 / 3**0.5, abs=0.0001)


def test_diagonal_can_prove_separation_and_missing_axes_remain_unknown() -> None:
    # 三角形在 x、y 方向重合，在归一化 x+y 方向分离。
    a = _mesh(1, 0, axes=[0, 0.5] + [-2, 2] * 5)
    b = _mesh(2, 0, axes=[0.75, 1.42] + [-2, 2] * 5, attachTo=1)
    result = inspect_connections([a, b])
    assert 0.249 < result["detached"][0]["gap"] <= 0.25
    del a["axes"]
    assert not inspect_connections([a, b])["detached"]


def test_large_coordinates_and_roundoff_do_not_trigger() -> None:
    assert not inspect_connections([_mesh(1, 10000), _mesh(2, 10001.0002, attachTo=1)])["detached"]
    assert not inspect_connections([_mesh(1, 0), _mesh(2, 1, attachTo=1)])["detached"]


def test_inferred_local_attachment_never_blocks_or_moves() -> None:
    meshes = [_mesh(1, 0, 6), _mesh(2, 1), _mesh(3, 5), _mesh(4, 6.25)]
    before = json.dumps(meshes)
    report = inspect_connections(meshes)
    assert report["checked"] == 6 and report["explicitDetached"] == 0
    assert [r["id"] for r in report["detached"]] == [4]
    assert not report["detached"][0]["explicit"]
    assert json.dumps(meshes) == before


@pytest.mark.parametrize(
    "fourth",
    [
        _mesh(4, 6.25, role="terrain"),
        _mesh(4, 6.25, role="effect"),
        _mesh(4, 6.25, role="free"),
        _mesh(4, 6.25, group=21),
        _mesh(4, 40),
    ],
)
def test_independent_parts_and_effects_are_ignored(fourth: dict[str, Any]) -> None:
    assert not inspect_connections([_mesh(1, 0, 6), _mesh(2, 1), _mesh(3, 5), fourth])["detached"]


def test_marked_small_assembly_and_repeated_objects() -> None:
    report = inspect_connections([_mesh(1, 0, 4, role="primary"), _mesh(2, 1), _mesh(3, 4.3)])
    assert report["detached"][0]["id"] == 3
    assert not inspect_connections([_mesh(i, x) for i, x in enumerate([0, 1, 2, 3.2])])["detached"]


def test_missing_ambiguous_and_invalid_are_not_proven_gaps() -> None:
    assert inspect_connections([])["checked"] == 0
    result = inspect_connections(
        [
            _mesh(1, 0),
            _mesh(1, 1),
            _mesh(2, float("nan")),
            _mesh(3, 2, attachTo=1),
            _mesh(4, 3, attachTo=2),
            _mesh(5, 4, attachTo=5),
        ]
    )
    assert result["missing"] == 3 and result["skipped"] == 3
    assert not result["detached"]
    json.dumps(result, allow_nan=False)


def test_reports_remain_bounded_and_explicit_checks_survive_large_group() -> None:
    group = [_mesh(i, i * 3, attachTo=0) for i in range(1, 251)]
    result = inspect_connections([_mesh(0, 0), *group])
    assert result["checked"] == result["explicitDetached"] == 250
    assert result["truncated"] and len(result["detached"]) == 5
    assert all(row["explicit"] for row in result["detached"])
    huge = inspect_connections([_mesh(i, 0) for i in range(4100)])
    assert huge["truncated"] and huge["skipped"] == 4 and not huge["checked"]
