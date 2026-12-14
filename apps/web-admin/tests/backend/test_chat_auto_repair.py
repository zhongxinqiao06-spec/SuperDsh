"""审图和返修组成一轮受限操作。无改善时保持原引用，不降级验收条件。"""

import json
from pathlib import Path

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace, sha


@pytest.mark.parametrize("lock", [False, True])
def test_automatic_repair_preserves_original_and_stops_when_blocked(
    tmp_path: Path, lock: bool
) -> None:
    scope = sha(b"auto")

    def call(tool: str, **kwargs: object) -> dict[str, object]:
        return perform(
            {
                "root": str(tmp_path),
                "scope": scope,
                "tool": "studio_chat_" + tool,
                "arguments": kwargs,
                "files": {},
                "phase": "inspect",
            },
            str(tmp_path),
        )

    policy = {
        "titleId": "name",
        "expectedTitle": "IDEA",
        "safeMargin": 8,
        "minContrast": 4.5,
        "lockedIds": ["name"] if lock else [],
    }
    draft = call("draft", title="IDEA", brief="标题必须清晰", width=192, height=92, policy=policy)
    original = call(
        "draw",
        draftRef=draft["draftRef"],
        action="draw",
        spec={
            "width": 192,
            "height": 92,
            "background": "#ffffff",
            "layers": [
                {
                    "id": "name",
                    "type": "text",
                    "text": "IDEA",
                    "x": 1,
                    "y": 2,
                    "fill": "#e5e5e5",
                    "size": 21,
                }
            ],
        },
    )
    before = call("review", ref=original["ref"])
    assert not before["passed"] and "low_contrast" in str(before["issues"])
    fixed = call("repair", ref=original["ref"], sha256=original["sha256"], automatic=True)
    assert fixed["modified"] is not lock
    assert (fixed["ref"] == original["ref"]) is lock
    assert call("review", ref=fixed["ref"])["passed"] is not lock
    assert sha(Workspace(tmp_path, scope).preview(str(original["ref"]))) == original["sha256"]
    again = call("repair", ref=fixed["ref"], sha256=fixed["sha256"], automatic=True)
    assert not again["modified"] and again["ref"] == fixed["ref"]
    assert len(json.loads(json.dumps(fixed["rounds"]))) == (0 if lock else 2)
    with pytest.raises(DomainError):
        call("repair", ref=original["ref"], sha256="0" * 64, automatic=True)
