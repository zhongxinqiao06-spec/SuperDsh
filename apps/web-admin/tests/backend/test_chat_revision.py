"""修订、几何对齐与视觉请求的信任边界。模拟传输不表示真实模型已验收。"""

import json
from base64 import b64encode
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.document import reopen_document, source_document
from toolkits.studio_chat.drawing_input import align_edges
from toolkits.studio_chat.graphics import graphic_draw, raster_edit
from toolkits.studio_chat.revision import repaired_candidate, revise
from toolkits.studio_chat.visual_probe import observe, prepare_probe
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace, sha


def _rect(name: str, color: str = "#123456", x: int = 0) -> dict[str, object]:
    return {"type": "rect", "id": name, "fill": color, "box": [x, 0, 10, 8]}


def _spec() -> dict[str, object]:
    return {"width": 20, "height": 8, "layers": [_rect("sea"), _rect("land", x=10)]}


def test_align_only_exact_edges_preserves_invalid_input_for_validation() -> None:
    layer = {"id": "path", "type": "line", "points": [[0, 0], [20, 8], [20, 3]], "fill": "#ffffff"}
    spec: dict[str, object] = {"width": 20, "height": 8, "layers": [_rect("block"), layer]}
    before = deepcopy(spec)
    aligned, changed = align_edges(spec)
    assert spec == before and changed == [2]
    layers = aligned["layers"]
    assert isinstance(layers, list) and layers[1]["points"] == [[0, 0], [19, 7], [19, 3]]
    graphic_draw(aligned)
    layer["points"] = [[0, 0], [21, 3]]
    untouched, changed = align_edges(spec)
    assert not changed
    with pytest.raises(ValueError):
        graphic_draw(untouched)


@pytest.mark.parametrize(
    "invalid",
    [
        {"height": False},
        {"layers": "unexpected"},
        {"layers": [{"type": "line", "points": [[2]]}]},
        {"layers": [{"type": "polygon"}]},
    ],
)
def test_invalid_alignment_structure(invalid: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        align_edges({**_spec(), **invalid})


def test_replace_by_and_patch_preserve_order_and_source() -> None:
    doc: dict[str, object] = {"action": "draw", "spec": _spec()}
    parts = [_rect("sea", "#111111"), _rect("reflection", "#444444")]
    revised = revise(
        doc, [{"id": "sea", "replaceBy": parts}, {"id": "land", "set": {"fill": "#aaaaaa"}}]
    )
    layers = reopen_document(revised).source["layers"]
    assert isinstance(layers, list) and [item["id"] for item in layers] == [
        "sea",
        "reflection",
        "land",
    ]
    assert layers[-1]["fill"] == "#aaaaaa"
    parts[0]["fill"] = "#abcdef"
    assert reopen_document(revised).source["layers"] == layers
    assert doc["spec"] == _spec()


@pytest.mark.parametrize(
    "patches",
    [
        [],
        [{"id": "sea", "replaceBy": []}],
        [{"id": "sea", "replaceBy": [_rect("land")]}],
        [{"id": "sea", "replaceBy": [_rect("x"), _rect("x")]}],
        [{"id": "sea", "replaceBy": [_rect(str(i)) for i in range(33)]}],
        [{"id": "sea", "replaceBy": [_rect("x", x=11)]}],
        [{"id": "sea", "replaceBy": [{}]}],
        [{"id": "sea", "replaceBy": [_rect("x")], "set": {"fill": "#abcdef"}}],
        [{"id": "sea", "replaceBy": [_rect("x")]}, {"id": "sea", "set": {"fill": "#ffffff"}}],
        [{"id": "sea", "replaceBy": [_rect("x")]}, {"id": "x", "set": {"fill": "#ffffff"}}],
    ],
)
def test_revise_rejects_invalid_replacements(patches: list[dict[str, object]]) -> None:
    doc: dict[str, object] = {"action": "draw", "spec": _spec()}
    with pytest.raises(ValueError):
        revise(doc, patches)
    assert doc["spec"] == _spec()


def test_locked_layer_cannot_be_replaced_or_modified() -> None:
    policy: dict[str, object] = {"lockedIds": ["sea"]}
    doc: dict[str, object] = {"action": "draw", "spec": _spec()}
    with pytest.raises(ValueError):
        revise(doc, [{"id": "sea", "replaceBy": [_rect("water")]}], policy)
    with pytest.raises(ValueError):
        revise(doc, [{"id": "sea", "set": {"fill": "#abcdef"}}], policy)


@pytest.mark.parametrize(
    "policy", [{"lockIds": ["sea"]}, {"lockedIds": None}, {"lockedIds": ["gone"]}]
)
def test_replacement_only_cannot_bypass_policy_validation(policy: dict[str, object]) -> None:
    doc: dict[str, object] = {"action": "draw", "spec": _spec()}
    with pytest.raises(ValueError):
        revise(doc, [{"id": "land", "replaceBy": [_rect("water")]}], policy)


def test_auto_contrast_uses_replaced_background() -> None:
    title = {
        "id": "title",
        "type": "text",
        "x": 4,
        "y": 4,
        "text": "TEST",
        "size": 24,
        "fill": "#FFFFFF",
    }
    panel = {**_rect("panel", "#000000"), "box": [0, 0, 120, 60]}
    doc: dict[str, object] = {
        "action": "draw",
        "spec": {"width": 120, "height": 60, "layers": [panel, title]},
    }
    result = revise(
        doc,
        [
            {"id": "title", "autoContrast": True},
            {"id": "panel", "replaceBy": [{**panel, "fill": "#FFFFFF"}]},
        ],
    )
    layers = reopen_document(result).source["layers"]
    assert isinstance(layers, list) and layers[1]["fill"] == "#000000"


def test_revision_real_pixel_diff_immutable_refs_and_protected_area(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path, sha(b"scope"))
    base = graphic_draw(
        {"width": 40, "height": 16, "background": "#FFFFFF", "layers": [_rect("corner")]}
    ).png
    edit = raster_edit(base, [8, 4, 20, 8], _spec())
    record: dict[str, object] = {
        "action": "edit",
        "source": edit.source,
        "png": workspace.store(edit.png, "png"),
    }
    ref = workspace.put("image", record)
    doc = source_document(record, base)
    change: list[dict[str, object]] = [{"id": "sea", "replaceBy": [_rect("water", "#ffffff")]}]
    candidate = repaired_candidate(
        workspace, ref, record, doc, edit.png, {"lockedIds": ["land"]}, change
    )
    diff = candidate["diff"]
    assert (
        isinstance(diff, dict) and diff["changedPixels"] == 80 and diff["outsideChangedPixels"] == 0
    )
    quality = candidate["quality"]
    assert isinstance(quality, dict) and quality["passed"] and quality["visualReviewed"] is False
    new_ref = str(candidate["ref"])
    assert new_ref != ref and workspace.preview(ref) == edit.png
    assert sha(workspace.preview(new_ref)) == candidate["sha256"]
    assert workspace.get(new_ref, "image")["parentRef"] == ref
    with pytest.raises(ValueError):
        repaired_candidate(
            workspace, ref, record, doc, edit.png, {}, [{"id": "sea", "set": {"fill": "#123456"}}]
        )
    other = graphic_draw(
        {"width": 40, "height": 16, "background": "#000000", "layers": [_rect("corner")]}
    ).png
    with pytest.raises(ValueError):
        repaired_candidate(workspace, ref, record, doc, other, {}, change)
    (workspace.directory / str(record["png"])).write_bytes(other)
    with pytest.raises(DomainError):
        workspace.preview(ref)


@pytest.mark.parametrize("fill,changed", [("#123456", 0), ("#ffffff00", 0), ("#123457", 1)])
def test_edit_review_requires_actual_change_before_delivery(
    tmp_path: Path, fill: str, changed: int
) -> None:
    """同色覆盖与全透明叠加不算改稿，单像素有效变动应能进入交付准备。"""
    scope = sha(b"edit-review")

    def call(tool: str, **args: object) -> dict[str, object]:
        return perform(
            {
                "root": str(tmp_path),
                "scope": scope,
                "tool": "studio_chat_" + tool,
                "arguments": args,
                "files": {},
                "phase": "prepare" if tool == "publish" else "inspect",
            },
            str(tmp_path),
        )

    draft = call("draft", title="选区", brief="只改一个像素", width=20, height=8)
    base = call("draw", **draft, action="draw", spec=_spec())
    region = [4, 2, 1, 1]
    edit = call(
        "draw",
        **draft,
        action="edit",
        sourceRef=base["ref"],
        region=region,
        spec={"width": 1, "height": 1, "layers": [{**_rect("spot", fill), "box": [0, 0, 1, 1]}]},
    )
    review = call("review", ref=edit["ref"])
    diff = review["diff"]
    assert isinstance(diff, dict) and diff["changedPixels"] == changed
    assert diff["outsideChangedPixels"] == 0
    assert review["passed"] is bool(changed)
    assert review["issues"] == ([] if changed else ["no_pixel_change"])
    if changed:
        assert "planHash" in call("publish", ref=edit["ref"], sha256=edit["sha256"])
    else:
        with pytest.raises(DomainError) as denied:
            call("publish", ref=edit["ref"], sha256=edit["sha256"])
        assert denied.value.status == 409


def _reply(**updates: object) -> dict[str, object]:
    observations = {
        "description": "左右两块",
        "text": [],
        "issues": [],
        "suggestions": [],
        "verdict": "uncertain",
    }
    return {
        "model": "deepseek-flash",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": json.dumps({**observations, **updates})},
            }
        ],
    }


def test_visual_scope_only_cropped_pixels_and_immutable_digest() -> None:
    data = graphic_draw(_spec()).png
    region = [2, 2, 4, 3]
    probe = prepare_probe(data, "  检查左侧  ", region)
    region[0] = 8
    assert probe.plan()["region"] == [2, 2, 4, 3]
    assert probe.plan()["sourceSha256"] == sha(data) and probe.plan()["pixelsSha256"] == sha(
        probe.pixels
    )
    assert b64encode(probe.pixels).decode() not in json.dumps(probe.plan())
    calls = []

    def send(request: dict[str, object]) -> dict[str, object]:
        calls.append(request)
        assert request["model"] == "deepseek-flash" and "tools" not in request
        messages = request["messages"]
        assert isinstance(messages, list)
        assert (
            messages[1]["content"][1]["image_url"]["url"]
            == "data:image/png;base64," + b64encode(probe.pixels).decode()
        )
        return _reply()

    digest = probe.fingerprint()
    for altered in (
        replace(probe, image_sha256="0" * 64),
        replace(probe, pixels=data),
        replace(probe, region=None),
        replace(probe, purpose="changed"),
    ):
        with pytest.raises(ValueError):
            observe(altered, digest, send)
    with pytest.raises(ValueError):
        observe(probe, "0" * 64, send)
    assert not calls
    report = observe(probe, digest, send)
    assert len(calls) == 1 and report["viewSize"] == [4, 3] and report["scope"] == "region"
    assert report["evidenceOnly"] is True and "passed" not in report
    observations = report["observations"]
    assert isinstance(observations, dict) and observations["verdict"] == "uncertain"


@pytest.mark.parametrize(
    "response",
    [
        {},
        {**_reply(), "model": "another"},
        {**_reply(), "choices": []},
        {**_reply(), "choices": [{"finish_reason": "length"}]},
        {
            **_reply(),
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "{}", "tool_calls": [{"name": "save"}]},
                }
            ],
        },
        _reply(description="   "),
        _reply(text=["a" * 181]),
        _reply(issues=["a"] * 9),
        _reply(verdict="approved"),
        _reply(visualReviewed=True),
        _reply(choices=["extra"]),
        _reply(issues=[1]),
    ],
)
def test_unverified_responses_are_rejected(response: dict[str, object]) -> None:
    probe = prepare_probe(graphic_draw(_spec()).png, "检查")
    with pytest.raises(ValueError):
        observe(probe, probe.fingerprint(), lambda _: response)


def test_invalid_probe_parameters_and_transport_timeout_no_retry() -> None:
    data = graphic_draw(_spec()).png
    for purpose in ("  ", "x" * 601):
        with pytest.raises(ValueError):
            prepare_probe(data, purpose)
    with pytest.raises(ValueError):
        prepare_probe(data, "检查", [1, 1, 21, 4])
    probe = prepare_probe(data, "检查")
    attempts = 0

    def timeout(request: dict[str, object]) -> dict[str, object]:
        nonlocal attempts
        attempts += 1
        raise TimeoutError

    with pytest.raises(TimeoutError):
        observe(probe, probe.fingerprint(), timeout)
    assert attempts == 1
