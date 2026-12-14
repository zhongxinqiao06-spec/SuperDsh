"""验证对照方法本身，避免改评分目标、漏件、丢接点或补造历史答复。"""

from pathlib import Path

import pytest

from tooling.chat_discovery_comparison import _delta, _groups, compare
from tooling.chat_discovery_replay import verify
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.workspace import encode


def _observed(ids: list[str]) -> Record:
    return _groups(
        {
            "core": {"rim": ids},
            "forms": [
                {"instance": key, "id": "rim", "sizeRatio": [1, 1, 1], "issues": []} for key in ids
            ],
            "joints": {"contacts": []},
            "issues": [],
        },
        {"members": [{"id": "rim", "count": 2}]},
        [{"visible": ["a", "b"]}, {"visible": ["a"]}, {"visible": []}],
    )


def test_all_members_must_be_present_and_visible() -> None:
    assert _observed(["a", "b"])["shape"] == ["rim"]
    assert _observed(["a", "b"])["visible"] == []
    for ids in ([], ["a"], ["a", "a"], ["a", "b", "a"]):
        got = _observed(ids)
        assert not got["shape"] and not got["visible"] and not got["complete"]


def test_lower_issue_count_cannot_cover_a_regression() -> None:
    a = _observed(["a", "b"])
    a.update(core=["rim", "body"], issues=4, contacts=["a|end|body"])
    b = {**a, "shape": ["rim", "body"], "issues": 1}
    assert _delta(a, b)["improved"]
    regressions: list[Record] = [
        {"contacts": []},
        {"shape": ["body"]},
        {"complete": []},
        {"issues": 5},
    ]
    for changes in regressions:
        assert not _delta(a, {**b, **changes})["improved"]
    with pytest.raises(ValueError, match="核心目标"):
        _delta(a, {**b, "core": ["rim"]})


def test_offline_verifier_refuses_empty_evidence_and_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "history"
    source.mkdir()
    instructions = tmp_path / "protocols.json"
    instructions.write_bytes(encode({}))
    with pytest.raises(ValueError, match="未完整覆盖"):
        verify(tmp_path, source, instructions, instructions, tmp_path / "report.json")
    assert not (tmp_path / "report.json").exists()
    with pytest.raises(ValueError):
        compare(source, instructions)
    assert instructions.read_bytes() == encode({})
