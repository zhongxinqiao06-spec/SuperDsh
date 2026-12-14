"""只用合成数据检查跨版本选择、调换次序和无损保留。"""

import json
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from toolkits.studio_chat.craft_verification import conclude
from toolkits.studio_chat.craft_versions import Revision, open_revision, protect_version
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.interaction import build_interaction, check_interaction
from toolkits.studio_chat.workspace import encode, sha


def _image(value: int) -> bytes:
    stream = BytesIO()
    Image.new("RGB", (192, 112), (value, 30, 80)).save(stream, "PNG")
    return stream.getvalue()


def _task(choices: str = "AB", budget: int = 2) -> CreativeSession:
    votes = iter(choices)

    def send(request: Record) -> Record:
        assert "candidate" not in str(request)
        opinion = {"choice": next(votes), "passed": True, "reason": "轮廓完整", "remaining": []}
        return {
            "model": "deepseek-flash",
            "choices": [{"message": {"content": json.dumps(opinion)}, "finish_reason": "stop"}],
        }

    return CreativeSession("三机位", send, journal=lambda k, v: None, budget=budget)


def _revision(task: CreativeSession, value: int, fault: str = "") -> Revision:
    job = {"brief": task.brief, "model": "deepseek-flash", "referenceSHA256": None}
    views = tuple(_image(value + i) for i in range(3))
    spec = {
        "camera": {"eye": [0, 0, 8], "target": [0, 0, 0]},
        "width": 192,
        "height": 112,
        "materials": [{"id": "ink", "color": "#778899"}],
        "meshes": [{"id": "solid", "type": "box"}],
        "objects": [{"id": "core", "mesh": "solid", "material": "ink", "position": [0, 0, 0]}],
    }
    labels = ("主", "侧", "背")
    html = build_interaction("造型", list(zip(labels, views, strict=True)), scene=spec)
    audit = {"groups": {"g": ["core"]}, "concerns": [], "blockers": []}
    measurements = [{"visible": ["core"], "score": 0.9} for _ in views]
    vote = {"visible": {"g": [0, 1, 2]}, "observations": ["可见"], "defects": [], "passed": True}
    frames = dict(zip(labels, map(sha, views), strict=True))
    quality = {
        **conclude(audit, measurements, vote),
        "frames": frames,
        "measurements": measurements,
        "scene": sha(encode(spec)),
    }
    delivery = {
        "interaction": check_interaction(html),
        "views": frames,
        "quality": quality,
        "project": sha(encode(spec)),
    }
    if fault == "frame":
        views = views[::-1]
    if fault == "html":
        html += b"!"
    if fault == "quality":
        quality["passed"] = False
    if fault == "model":
        job["model"] = "other"
    if fault == "brief":
        job["brief"] = "另一稿"
    if fault == "ref":
        job["referenceSHA256"] = "d" * 64
    if fault == "spec":
        spec["width"] = 256
    return open_revision(task, job, {"spec": spec, "audit": audit}, delivery, views, html)


@pytest.mark.parametrize("fault", ["html", "model", "quality", "frame", "brief", "ref", "spec"])
def test_bound_to_same_input_and_actual_frames(fault: str) -> None:
    task = _task()
    with pytest.raises(ValueError):
        _revision(task, 50, fault)
    assert task.calls == 0


def _ordered() -> tuple[Revision, Revision]:
    task = _task()
    a, b = _revision(task, 12), _revision(task, 44)
    return (a, b) if sha(a.pictures[0]) > sha(b.pictures[0]) else (b, a)


@pytest.mark.parametrize(
    ("choice", "selected", "wins"),
    [("AB", "candidate", 2), ("BA", "baseline", 0), ("AA", "baseline", 1), ("BB", "baseline", 1)],
)
def test_blind_order_and_preservation(choice: str, selected: str, wins: int) -> None:
    old, new = _ordered()
    result = protect_version(_task(choice), old, new)
    first, last = result["votes"]
    assert first["inputs"]["A主视角"] == last["inputs"]["B主视角"]
    assert first["current"] != last["current"]
    assert result["selected"] == selected and result["wins"] == wins
    assert result["html"] == (old.html if selected == "baseline" else new.html)
    assert not result["artApproved"] and not result["published"]


@pytest.mark.parametrize(
    "change",
    [
        {"defects": 1},
        {"missing": 1},
        {"audited": False},
        {"passed": False},
        {"recognized": 0.2},
        {"visibility": 0.1},
        {"distance": 0.2},
    ],
)
def test_even_unanimous_vote_cannot_override_evidence(change: Record) -> None:
    a, b = _ordered()
    result = protect_version(
        _task(), replace(a, distance=0.1), replace(b, **{"distance": 0.1, **change})
    )
    assert result["wins"] == 2 and result["selected"] == "baseline" and result["reasons"]


def test_no_budget_or_foreign_job_keeps_history() -> None:
    old, new = _ordered()
    task = _task(budget=1)
    assert protect_version(task, old, new)["selected"] == "baseline"
    with pytest.raises(ValueError):
        protect_version(task, old, replace(new, job="other"))
    assert not task.calls
