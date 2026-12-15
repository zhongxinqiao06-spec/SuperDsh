"""分段工作稿、版本保护和受测回执的隔离测试。浏览器探针使用桩，不代表真实试玩。"""

import json
import re
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from random import Random
from typing import Any
from zipfile import ZipFile

import pytest
from PIL import Image

from app.infrastructure.errors import DomainError
from toolkits.studio_chat import program_assets, program_candidate, program_pack
from toolkits.studio_chat.program import _ACTION_FIELDS, program
from toolkits.studio_chat.program_guide import PROGRAM_GUIDE
from toolkits.studio_chat.workspace import Workspace, sha

_STEP = {"key": "w", "ms": 300, "expect": "speed"}
_CLICK = {"x": 200, "y": 70, "ms": 120, "expect": "mode"}


@pytest.fixture
def project(tmp_path: Path) -> tuple[Workspace, str, str]:
    space = Workspace(tmp_path, "a" * 64)
    draft = space.put("draft", {"title": "交互演示", "width": 800, "height": 600})
    ref = program(space, {"action": "write", "draftRef": draft, "name": "base", "code": "ABaaa;"})
    return space, draft, ref["projectRef"]


def _patch(space: Workspace, ref: str, *pairs: tuple[str, str]) -> dict[str, Any]:
    changes = [{"name": "base", "old": old, "new": new} for old, new in pairs]
    return program(space, {"action": "patch", "projectRef": ref, "changes": changes})


def _play(space: Workspace, ref: str, *steps: dict[str, Any]) -> dict[str, Any]:
    return program(space, {"action": "test", "projectRef": ref, "steps": list(steps)})


def test_program_manual_is_returned_at_entry_and_resume_only(
    project: tuple[Workspace, str, str],
) -> None:
    space, draft, ref = project
    first = program(space, {"action": "write", "draftRef": draft, "name": "base", "code": "ABaaa;"})
    assert first["projectRef"] == ref and first["programGuide"] == PROGRAM_GUIDE
    assert "programGuide" not in space.get(ref, "program")
    directory = program(space, {"action": "read", "projectRef": ref})
    assert directory["programGuide"] == PROGRAM_GUIDE and directory["modules"] == {"base": 6}
    for reply in [
        program(space, {"action": "read", "projectRef": ref, "name": "base"}),
        program(space, {"action": "write", "projectRef": ref, "name": "loop", "code": "f();"}),
        _patch(space, ref, ("AB", "BA")),
    ]:
        assert "programGuide" not in reply


def test_program_manual_matches_real_action_fields_and_steps() -> None:
    signatures = re.findall(r"\b(write|read|patch|test)\(([^()]+)\)", PROGRAM_GUIDE)
    fields: dict[str, set[str]] = {}
    for action, arguments in signatures:
        fields.setdefault(action, set()).update(
            set(arguments.split(",")) - {"projectRef", "draftRef"}
        )
    assert fields == _ACTION_FIELDS
    match = re.search(r"steps=(\[.+?\])", PROGRAM_GUIDE)
    assert match
    steps = json.loads(match.group(1))
    assert program_candidate._steps(steps, 960, 540) == steps


def test_program_rejection_explains_fields_without_echoing_unknown_input(
    project: tuple[Workspace, str, str],
) -> None:
    space, _, ref = project
    with pytest.raises(DomainError) as error:
        program(
            space,
            {"action": "patch", "projectRef": ref, "code": "private", "unknown-secret": 2},
        )
    detail = error.value.detail
    assert "patch" in detail and "code" in detail and "changes" in detail
    assert "private" not in detail and "unknown-secret" not in detail


def _probe(
    data: bytes, steps: list[dict[str, Any]], width: int, height: int
) -> tuple[dict[str, Any], list[bytes]]:
    assert data.startswith(program_pack.HEAD)
    assert (width, height) == (800, 600)
    shots = []
    samples = []
    for frame in range(len(steps) + 1):
        image = BytesIO()
        Image.new("RGB", (4, 3), (frame, 3, 10)).save(image, "PNG")
        shots.append(image.getvalue())
        samples.append({"luma": 1.2 + frame, "draws": 20, "state": {"value": frame}})
    return {"browserTested": True, "issues": [], "samples": samples}, shots


@pytest.mark.parametrize(
    "args",
    [
        {"action": []},
        {"action": "read", "name": "base", "offset": -1},
        {"action": "read", "name": "base", "offset": True},
        {"action": "read", "name": "base", "offset": 8},
        {"action": "read", "offset": 0},
        {"action": "read", "draftRef": "draft_" + "3" * 64},
        {"action": "read", "projectRef": "../project"},
        {"action": "write", "name": "base", "code": "dup"},
        {"action": "write", "name": "part", "code": "\ud800"},
        {"action": "write", "name": "part", "code": 3},
        {"action": "write", "name": "part", "code": "x" * 32001},
        {"action": "write", "name": "../a", "code": "bad"},
        {"action": "write", "name": "abc", "code": "ok", "changes": []},
        {"action": "patch", "changes": [{"name": "base", "old": "AB"}]},
        {"action": "patch", "changes": [{"name": "base", "old": "AB", "new": 5}]},
        {"action": "patch", "changes": []},
        {"action": "patch", "changes": [None]},
        {"action": "patch", "changes": [None] * 17},
    ],
    ids=lambda args: str(args["action"]),
)
def test_bad_args_do_not_create_revisions(
    project: tuple[Workspace, str, str], args: dict[str, Any]
) -> None:
    space, _, ref = project
    files = set(space.directory.iterdir())
    with pytest.raises(DomainError) as exc:
        program(space, {"projectRef": ref, **args})
    assert exc.value.status == 422 and exc.value.code == "studio_tool_arguments_invalid"
    assert files == set(space.directory.iterdir())


@pytest.mark.parametrize(
    "edits",
    [
        (("aa", "x"),),
        (("A", "X"), ("AX", "z")),
        (("A", "X"), ("X", "z")),
        (("AB", "X"), ("B", "Y")),
        (("AB", "X"), ("AB", "Y")),
        (("AB", "AB"),),
        (("", "x"),),
    ],
)
def test_patch_is_unique_and_atomic(
    project: tuple[Workspace, str, str], edits: tuple[tuple[str, str], ...]
) -> None:
    space, _, ref = project
    files = set(space.directory.iterdir())
    with pytest.raises(DomainError, match="修改"):
        _patch(space, ref, *edits)
    assert files == set(space.directory.iterdir())


def test_parallel_branches_preserve_source_and_page_unicode(
    project: tuple[Workspace, str, str],
) -> None:
    space, _, ref = project
    with ThreadPoolExecutor(max_workers=3) as pool:
        a, b, c = pool.map(lambda key: _patch(space, ref, ("A", "B"), ("B", key)), ["C", "C", "D"])
    assert a == b != c
    for revision, value in (
        (ref, "ABaaa;"),
        (a["projectRef"], "BCaaa;"),
        (c["projectRef"], "BDaaa;"),
    ):
        assert (
            program(space, {"action": "read", "projectRef": revision, "name": "base"})["code"]
            == value
        )
    code = "雪" * 4800 + "⛰"
    child = program(space, {"action": "write", "projectRef": ref, "name": "next", "code": code})
    read = {"action": "read", "projectRef": child["projectRef"], "name": "next"}
    first = program(space, read)
    last = program(space, {**read, "offset": first["nextOffset"]})
    assert first["nextOffset"] == 4800 and last["nextOffset"] is None
    assert first["code"] + last["code"] == code
    assert program(space, {**read, "projectRef": ref})["missing"] == "next"
    with pytest.raises(DomainError) as exc:
        program(Workspace(space.root, "f" * 64), read)
    assert exc.value.status == 404


def test_total_limit_measures_encoded_parts(project: tuple[Workspace, str, str]) -> None:
    space, _, ref = project
    args = {"action": "write", "code": "雨" * 32000}
    for index in range(3):
        ref = program(space, {**args, "projectRef": ref, "name": f"layer{index}"})["projectRef"]
    with pytest.raises(DomainError, match="320000"):
        program(space, {**args, "projectRef": ref, "name": "tooLarge"})


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [_STEP] * 7,
        [{**_STEP, "ms": 3200}] * 3,
        [{**_STEP, "ms": True}],
        [{**_STEP, "expect": "pose.z"}],
        [{**_STEP, "key": "Space+ "}],
        [{**_STEP, "key": "w+W"}],
        [{**_STEP, "key": "w+d+s+a"}],
        [{**_STEP, "key": "w++d"}],
        [{**_STEP, "key": "w+Delete"}],
        [{**_STEP, "key": 7}],
        [{**_STEP, "x": 100}],
        [{**_CLICK, "x": 800}],
        [{**_CLICK, "y": True}],
    ],
)
def test_invalid_steps_fail_before_running(
    project: tuple[Workspace, str, str],
    steps: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    space, _, ref = project
    monkeypatch.setattr(program_candidate, "probe", lambda *_: pytest.fail("无效操作不应运行探针"))
    with pytest.raises(DomainError) as exc:
        _play(space, ref, *steps)
    assert exc.value.status == 422


def test_checkpoint_replay_and_regression(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, ref = project
    monkeypatch.setattr(program_candidate, "probe", _probe)
    steps = [{**_STEP, "key": " "}, {**_STEP, "key": "Shift + w + d"}, _CLICK]
    first = _play(space, ref, *steps)
    assert first["passed"] and not first["visualReviewed"]
    assert first["testedProjectRef"] == ref != first["projectRef"]
    expected = [{**_STEP, "key": "Space"}, {**_STEP, "key": "Shift+w+d"}, _CLICK]
    assert first["steps"] == expected and steps[0]["key"] == " "
    restored = Workspace(space.root, "a" * 64)
    read = program(restored, {"action": "read", "projectRef": first["ref"]})
    assert read["modules"] == {"base": 6} and read["projectRef"] == first["projectRef"]
    patched = _patch(restored, first["ref"], ("AB", "BC"))
    assert patched["requiredSteps"] == expected and patched["baselineRef"] == first["ref"]
    added = program(
        restored,
        {"action": "write", "projectRef": patched["projectRef"], "name": "more", "code": "0;"},
    )
    child = added["projectRef"]
    monkeypatch.setattr(program_candidate, "probe", lambda *_: pytest.fail("不得静默修改复测标准"))
    for changed in (
        steps[:2],
        steps[::-1],
        [{**steps[0], "ms": 310}, *steps[1:]],
        [{**steps[0], "expect": "alt"}, *steps[1:]],
    ):
        rejected = _play(restored, child, *changed)
        assert (
            rejected["issues"] == ["baseline_steps_changed"]
            and rejected["requiredSteps"] == expected
        )
        assert not rejected["browserTested"] and not rejected["candidate"] and "ref" not in rejected

    def regression(*args: Any) -> tuple[dict[str, Any], list[bytes]]:
        report, shots = _probe(*args)
        report["issues"] = ["unchanged:speed"]
        report["samples"][0]["draws"] = 35
        return report, shots

    monkeypatch.setattr(program_candidate, "probe", regression)
    broken = _play(restored, child, *steps)
    comparison = broken["comparison"]
    assert not broken["candidate"] and "ref" not in broken and not comparison["retained"]
    assert comparison["baselineScreenshots"] == first["screenshots"]
    assert comparison["sampleDeltas"][0] == {"draws": 15, "luma": 0.0}
    assert restored.preview(first["parentRef"])
    monkeypatch.setattr(program_candidate, "probe", _probe)
    improved = _play(restored, child, {**_STEP, "key": "Spacebar"}, *steps[1:], _STEP)
    assert improved["candidate"] and improved["comparison"]["retained"]
    assert improved["ref"] != first["ref"] and not improved["visualReviewed"]
    assert _play(restored, improved["projectRef"], *steps)["requiredSteps"] == [*expected, _STEP]


def test_reopen_freezes_runtime_and_checks_every_screenshot(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, ref = project
    monkeypatch.setattr(program_candidate, "probe", _probe)
    result = _play(space, ref, _STEP)
    item = space.get(result["ref"], "interaction")
    files = set(space.directory.iterdir())
    monkeypatch.setattr(program_pack, "_ASSETS", space.directory)
    _, archive, source, report = program_candidate.reopen(space, item)
    assert report["sourceReopened"] and report["projectRef"] == result["projectRef"]
    assert report["testedProjectRef"] == ref and sha(archive) == result["sha256"]
    with ZipFile(BytesIO(archive)) as package:
        page = package.read("index.html")
    assert sha(page) == result["htmlSha256"]
    assert program_pack.unpack(page) == (source, space.preview(result["parentRef"]))
    assert files == set(space.directory.iterdir())
    other = space.get(result["screenshots"][-1], "image")
    (space.directory / str(other["png"])).write_bytes(b"tamper")
    with pytest.raises(DomainError) as exc:
        program_candidate.reopen(space, item)
    assert exc.value.status == 409


def test_partial_probe_never_creates_candidate(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, ref = project
    monkeypatch.setattr(
        program_candidate,
        "probe",
        lambda data, steps, width, height: _probe(data, [], width, height),
    )
    result = _play(space, ref, _STEP)
    assert result["issues"] == ["incomplete_playtest"] and "ref" not in result
    assert not result["candidate"] and result["projectRef"] == ref


@pytest.mark.parametrize("bad_value", [float("nan"), "\ud800", None])
def test_invalid_evidence_is_not_persisted(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch, bad_value: Any
) -> None:
    space, _, ref = project
    files = set(space.directory.iterdir())

    def invalid(*args: Any) -> tuple[dict[str, Any], list[bytes]]:
        report, shots = _probe(*args)
        if bad_value is None:
            shots[-1] = b""
        else:
            report["samples"][0]["state"]["value"] = bad_value
        return report, shots

    monkeypatch.setattr(program_candidate, "probe", invalid)
    result = _play(space, ref, _STEP)
    assert not result["candidate"] and result["issues"] == ["invalid_runtime_evidence"]
    assert set(space.directory.iterdir()) == files


def _image(space: Workspace, size: tuple[int, int] = (8, 8), ext: str = "PNG") -> tuple[str, bytes]:
    with (
        Image.frombytes("RGB", size, Random(3).randbytes(size[0] * size[1] * 3)) as image,
        BytesIO() as stream,
    ):
        image.save(stream, ext)
        png = stream.getvalue()
    return space.put("image", {"action": "draw", "png": space.store(png, "png")}), png


def test_small_inline_literal_and_unchanged_plain_source(
    project: tuple[Workspace, str, str],
) -> None:
    space, _, _ = project
    image, png = _image(space)
    plain = {
        "action": "program",
        "title": "测试",
        "parts": [["texture", "// 'studio:" + image + "'\nconst a = 'design studio: demo';"]],
    }
    unchanged, assets, details = program_assets.inline_images(space, plain)
    assert unchanged is plain and not assets and not details
    assert program_pack.pack(plain) == program_pack.pack(unchanged)
    source = {**plain, "parts": [["texture", 'const url="studio:' + image + '";']]}
    compiled, assets, details = program_assets.inline_images(space, source)
    expected = "data:image/png;base64," + b64encode(png).decode()
    assert compiled["parts"][0][1] == f"const url='{expected}';"
    assert assets == {image: png} and not details[0]["resized"]
    assert "studio:" in source["parts"][0][1]


@pytest.mark.parametrize(
    "value",
    [
        "'studio:../../secret.png'",
        "'studio:https://example.invalid/a.png'",
        "'studio:image_123'",
        "'studio:draft_" + "a" * 64 + "'",
        "'studio:image_" + "a" * 64 + "/path'",
        "'studio:image_" + "a" * 64 + "\\' + x'",
        "\x60studio:image_" + "a" * 64 + "\x60",
        "'studio:image_" + "a" * 64 + "'",
        "'file:///example.png'",
        "'https://example.invalid/external.png'",
    ],
)
def test_bad_image_literals_are_rejected_before_probe(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    space, _, ref = project
    monkeypatch.setattr(program_candidate, "probe", lambda *_: pytest.fail("无效资源不应运行探针"))
    child = _patch(space, ref, ("ABaaa", "const src=" + value))
    with pytest.raises(DomainError) as exc:
        _play(space, child["projectRef"], _STEP)
    assert exc.value.code == "studio_tool_arguments_invalid"


def test_image_validation_and_budget(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, _ = project

    def compile_refs(*refs: str) -> None:
        code = ",".join(f"'studio:{ref}'" for ref in refs)
        program_assets.inline_images(space, {"parts": [["mod", code]]})

    wrong_owner, _ = _image(Workspace(space.root, "b" * 64))
    with pytest.raises(DomainError, match="不可用"):
        compile_refs(wrong_owner)
    jpeg, _ = _image(space, ext="JPEG")
    with pytest.raises(DomainError, match="PNG"):
        compile_refs(jpeg)
    bad = space.put("image", {"png": space.store(b"\x89PNG\r\n\x1a\n", "png")})
    with pytest.raises(DomainError, match="解码"):
        compile_refs(bad)
    refs = [_image(space, (x, 8))[0] for x in range(5, 10)]
    with pytest.raises(DomainError, match="4 张"):
        compile_refs(*refs)
    monkeypatch.setattr(program_assets, "_MAX_INPUT", 1)
    with pytest.raises(DomainError, match="原始文件"):
        compile_refs(refs[0])


def test_large_images_are_frozen_and_shared_without_changing_editable_project(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, ref = project
    image, png = _image(space, (1280, 720))
    code = f"const a='studio:{image}', b='studio:{image}'"
    child = _patch(space, ref, ("ABaaa", code))["projectRef"]
    monkeypatch.setattr(program_candidate, "probe", _probe)
    result = _play(space, child, _STEP)
    item = space.get(result["ref"], "interaction")
    (detail,) = result["inlineImages"]
    assert detail["resized"] and detail["ref"] == image and detail["bytes"] <= 128 * 1024
    assert abs(detail["height"] - detail["width"] * 720 / 1280) <= 1
    assert space.preview(image) == png
    assert (
        program(space, {"action": "read", "projectRef": result["ref"], "name": "base"})["code"]
        == code + ";"
    )
    monkeypatch.setattr(program_assets, "_fit", lambda *_: pytest.fail("重开时不能重新缩放"))
    _, archive, source, report = program_candidate.reopen(space, item)
    assert len(source["parts"]) > 2 and report["sha256"] == sha(archive)
    assert all(len(js) <= 32000 for _, js in source["parts"])
    assert sum(js.count("data:image/png;base64,") for _, js in source["parts"]) == 1
    assert "studio:image_" not in source["parts"][-1][1]
    with ZipFile(BytesIO(archive)) as package:
        assert program_pack.unpack(package.read("index.html"))[0] == source
    frozen = item["pngAssets"]
    assert isinstance(frozen, dict)
    (space.directory / frozen[image]).write_bytes(b"invalid")
    with pytest.raises(DomainError) as exc:
        program_candidate.reopen(space, item)
    assert exc.value.status == 409


def test_browser_line_mapping_includes_generated_image_modules(
    project: tuple[Workspace, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    space, _, ref = project
    image, _ = _image(space)
    base = _patch(space, ref, ("ABaaa", f"const a='studio:{image}', b='studio:{image}'"))[
        "projectRef"
    ]
    child = program(
        space,
        {
            "action": "write",
            "projectRef": base,
            "name": "motion",
            "code": "let i=0;\r\nnoSuchCall();",
        },
    )["projectRef"]

    def error_probe(*args: Any) -> tuple[dict[str, Any], list[bytes]]:
        evidence, shots = _probe(*args)
        evidence.update(
            issues=["runtime_error"],
            errorsAt=[{"line": 1}, {"line": 4}, {"line": 7, "column": 1}, {"line": 100}],
        )
        return evidence, shots

    monkeypatch.setattr(program_candidate, "probe", error_probe)
    result = _play(space, child, _STEP)
    assert not result["candidate"]
    assert result["errorsAt"] == [
        {"line": 1},
        {"line": 4, "module": "base", "moduleLine": 1},
        {"line": 7, "column": 1, "module": "motion", "moduleLine": 2},
        {"line": 100},
    ]
