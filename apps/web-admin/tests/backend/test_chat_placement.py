"""真实摄像机投影与世界空间支撑约束，覆盖支撑链与横向分离。"""

import pytest

from toolkits.studio_chat.placement import placement_report, supports


def test_support_chain_checks_gaps_without_assuming_intersection() -> None:
    view: dict[str, object] = {
        "objects": [
            {"id": "floor", "worldMin": [-10, -1, -10], "worldMax": [10, 0, 10]},
            {"id": "table", "worldMin": [-1, 0.5, -1], "worldMax": [1, 1.5, 1]},
            {"id": "vase", "worldMin": [-0.2, 1.5, -0.2], "worldMax": [0.2, 2, 0.2]},
            {"id": "sphere", "worldMin": [3, 1.5, -1], "worldMax": [4, 2, 1]},
        ]
    }
    issues = placement_report(
        view,
        [
            {"item": "vase", "base": "table"},
            {"item": "table", "base": "floor"},
            {"item": "sphere", "base": "table"},
        ],
    )
    rows = {row["item"]: row for row in issues}
    assert rows["table"]["code"] == "floating"
    assert rows["sphere"]["code"] == "off_support"
    assert rows["vase"]["suggestedDeltaY"] == -0.5
    assert placement_report(view, [{"item": "table", "base": "floor", "gap": 0.5}]) == []
    assert (
        placement_report(view, [{"item": "missing", "base": "floor"}])[0]["code"]
        == "missing_support"
    )
    assert placement_report(view, [{"item": "floor", "base": "vase"}])[0]["code"] == "penetration"


@pytest.mark.parametrize(
    "value",
    [
        [{"item": "a", "base": "a"}],
        [{"item": "a", "base": "b"}, {"item": "b", "base": "a"}],
        [{"item": "a", "base": "b"}, {"item": "a", "base": "c"}],
        [{"item": "a", "base": "b", "tolerance": -1}],
        [{"item": "a", "base": "b", "gap": float("nan")}],
        [{"item": "a", "base": "b", "unknown": 1}],
    ],
)
def test_invalid_supports_are_not_ignored(value: object) -> None:
    with pytest.raises(ValueError):
        supports(value)
