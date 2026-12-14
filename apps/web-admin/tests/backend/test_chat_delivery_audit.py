"""定稿交付的证据检查。采用小型合成数据，禁止读取真实连接。"""

from copy import deepcopy
from typing import Any

import numpy as np
import pytest

from toolkits.studio_chat.craft_balance import _contrast
from toolkits.studio_chat.craft_readability import focus_groups, readability, safe_gain
from toolkits.studio_chat.craft_verification import conclude, validate_audit
from toolkits.studio_chat.creative_session import Record


def _view(light: float = 1, area: int = 16) -> Record:
    return readability(
        [
            {"id": "left", "projected": area, "transmission": light},
            {"id": "right", "projected": 60, "transmission": 0.8},
        ],
        {"link": ["left", "right"]},
    )


def _scope() -> Record:
    return {"groups": {"link": ["left", "right"]}, "blockers": [], "concerns": []}


def _opinion() -> Record:
    return {
        "visible": {"link": [0, 1]},
        "observations": ["主机位左侧及辅助机位可见"],
        "defects": [],
        "passed": True,
    }


def test_member_visibility_separates_absence_from_occlusion() -> None:
    plan = {"members": [{"id": key, "show": key != "core"} for key in ("link", "wire", "core")]}
    table = {"members": [{"id": "link", "instances": ["left", "right"]}]}
    groups = focus_groups(plan, table)
    assert groups == {"link": ["left", "right"], "wire": []}
    assert _view(0.01)["visible"] == ["right"]
    assert _view(1, 2)["visible"] == ["right"]
    assert _view()["visible"] == ["left", "right"]
    assert _view()["score"] == 1


def test_visibility_veto_rejects_lost_part_and_digital_zoom() -> None:
    initial = _view(0.27)
    clear = _view()
    assert safe_gain(initial, clear)
    assert not safe_gain(initial, {**clear, "visible": ["right"]})
    assert not safe_gain(initial, {**clear, "projected": 3 * initial["projected"]})
    assert not safe_gain(initial, {**clear, "through": 0.01})


@pytest.mark.parametrize(
    "value",
    [
        {"visible": {}},
        {"visible": {"wrong": [0]}},
        {"visible": {"link": [1, 1]}},
        {"visible": {"link": [3]}},
        {"visible": {"link": [True]}},
        {"observations": ["   "]},
        {"defects": ["主视图断裂"]},
        {"location": "unapproved"},
    ],
)
def test_reject_unsupported_visual_votes(value: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate_audit({**_opinion(), **value}, _scope()["groups"])


def test_visible_claims_must_coincide_with_an_actual_view() -> None:
    note = _opinion()
    validate_audit(note, _scope()["groups"])
    hidden = {**_view(), "visible": []}
    review = conclude(_scope(), [_view(), hidden, _view()], note)
    assert not review["passed"] and review["unverified"]
    assert conclude(_scope(), [_view(), _view(), hidden], note)["passed"]


@pytest.mark.parametrize("tag", ["blockers", "concerns"])
def test_no_positive_vote_overrides_geometry(tag: str) -> None:
    scope = _scope()
    scope[tag].append("几何依据")
    frozen = deepcopy(scope)
    result = conclude(scope, [_view()] * 3, _opinion())
    assert not result["passed"] and scope == frozen
    assert result["model"]["passed"]


def test_missing_and_unreadable_members_are_not_accepted() -> None:
    assert not conclude(_scope(), [_view()] * 3, None)["passed"]
    assert not conclude(_scope(), [_view(0.01)] * 3, _opinion())["passed"]
    scope = _scope()
    scope["groups"]["link"] = []
    assert not conclude(scope, [_view()] * 3, _opinion())["passed"]
    assert not conclude(_scope(), [_view()] * 3, {**_opinion(), "visible": {"link": []}})["passed"]


def test_contrast_ignores_background_and_image_wraparound() -> None:
    data = np.zeros((16, 20, 3))
    data[:, :8] = 210
    area = np.ones((16, 20), dtype=bool)
    area[:, 8:] = False
    assert not np.any(_contrast(data, area))
    data[:, ::2] = 70
    assert np.any(_contrast(data, area) > 0)
