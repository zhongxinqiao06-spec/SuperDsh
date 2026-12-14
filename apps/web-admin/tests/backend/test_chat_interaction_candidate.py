"""用真实场景、关键帧和 ZIP 字节检查离线作品的来源、审批与可复编性。"""

import json
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.candidate import _build_scene
from toolkits.studio_chat.interaction import check_interaction
from toolkits.studio_chat.interaction_candidate import preview_interaction
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace, sha

_SIZE = {"width": 128, "height": 80}
_SCOPE = "a" * 64


@dataclass
class _Studio:
    root: Path

    def call(
        self,
        tool: str,
        *,
        phase: str = "inspect",
        approval: str | None = None,
        scope: str = _SCOPE,
        **args: object,
    ) -> dict:
        return perform(
            {
                "tool": f"studio_chat_{tool}",
                "arguments": args,
                "phase": phase,
                "approval": approval,
                "root": str(self.root),
                "scope": scope,
                "files": {},
            },
            str(self.root / "scratch"),
        )

    @property
    def space(self) -> Workspace:
        return Workspace(self.root, _SCOPE)

    def build(self, title: str = "演示", *, policy: dict | None = None) -> dict:
        draft = self.call(
            "draft",
            title=title,
            brief="查看同一物体的多个方向",
            policy=policy or {},
            width=_SIZE["width"],
            height=_SIZE["height"],
        )
        return self.call(
            "scene",
            action="build",
            draftRef=draft["draftRef"],
            spec={
                **_SIZE,
                "camera": {"eye": [0, 1, 4], "target": [0, 0, 0]},
                "materials": [{"id": "c", "color": "#a26543"}],
                "meshes": [{"id": "b", "type": "box"}],
                "objects": [{"id": "o", "mesh": "b", "material": "c", "position": [0, 0, 0]}],
            },
        )

    def patch(self, original: dict, target: str = "camera", **values: object) -> dict:
        return self.call(
            "scene",
            action="patch",
            ref=original["ref"],
            sha256=original["sha256"],
            changes=[{"target": target, "set": values}],
        )

    def video(self, original: dict) -> dict:
        return self.call(
            "video",
            ref=original["ref"],
            sha256=original["sha256"],
            timeline={
                **_SIZE,
                "frames": 6,
                "fps": 6,
                "toneHz": 220,
                "tracks": [
                    {"target": "camera", "property": "eye", "keys": [[0, 2, 1, 4], [5, -2, 2, 4]]}
                ],
            },
        )


@pytest.fixture
def studio(tmp_path: Path) -> _Studio:
    (tmp_path / "scratch").mkdir()
    return _Studio(tmp_path)


def _request(a: dict, b: dict) -> dict:
    return {
        "action": "interaction",
        "title": "多视角作品",
        "views": [
            {"ref": a["ref"], "name": "前方"},
            {"ref": b["ref"], "name": "侧方"},
        ],
    }


@pytest.mark.parametrize("policy", [{"minContrast": 4.5}, {"safeMargin": 10}, {"titleId": "t"}])
def test_reject_text_review_policy_before_rendering(
    studio: _Studio, policy: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """错误的文字条件必须在三维静帧渲染前明确反馈，不能等到短片验收。"""
    monkeypatch.setattr(
        "toolkits.studio_chat.candidate.render_scene", lambda *a: pytest.fail("不应开始绘制")
    )
    with pytest.raises(DomainError) as exc:
        studio.build(policy=policy)
    assert exc.value.code == "studio_scene_text_policy"


def test_scene_budget_preserves_explicit_detail() -> None:
    """超预算只降默认细分，不回写原始设计，显式面数超限必须拒绝。"""
    detail = {"id": "detail", "type": "sphere"}
    spec: dict = {
        "width": 128,
        "height": 80,
        "camera": {"eye": [0, 1, 3], "target": [0, 0, 0]},
        "materials": [{"id": "red", "color": "#e44422"}],
        "meshes": [{"id": "core", "type": "sphere", "segments": 40}, detail],
        "objects": [{"id": "main", "mesh": "core", "material": "red", "position": [0, 0, 0]}],
        "arrays": [
            {
                "id": "dots",
                "mesh": "detail",
                "material": "red",
                "position": [0, 0, 0],
                "step": [1, 0, 0],
                "count": 100,
            }
        ],
    }
    scene = _build_scene(spec)
    assert isinstance(scene["meshes"], list)
    assert scene["meshes"][0]["segments"] == 40 and scene["meshes"][1]["segments"] < 24
    assert "segments" not in detail
    spec["meshes"][1]["segments"] = 24
    with pytest.raises(ValueError, match="面数超限"):
        _build_scene(spec)


def test_approved_zip_only_and_editable_source(studio: _Studio) -> None:
    first = studio.build()
    second = studio.patch(first, eye=[2, 1, 4])
    request = _request(first, second)
    item = studio.call("interaction", **request)
    assert item == studio.call("interaction", **request) and item["candidate"]
    ref = item["ref"]
    assert ref.startswith("interaction_") and item["mediaType"] == "application/zip"
    page, project = preview_interaction(studio.space, ref, item["sha256"])
    assert isinstance(project["views"], list)
    assert sha(page) == item["sha256"] and len(project["views"]) == 2
    with pytest.raises(DomainError):
        preview_interaction(studio.space, ref, "0" * 64)
    with pytest.raises(DomainError):
        studio.space.preview(ref)
    with pytest.raises(DomainError):
        studio.call("review", ref=ref, scope="b" * 64)
    report = studio.call("review", ref=ref)
    assert report["sourceReopened"] and report["passed"] and not report["browserTested"]
    assert report["sha256"] == item["sha256"] and report["viewSha256"] == [
        first["sha256"],
        second["sha256"],
    ]
    with pytest.raises(DomainError):
        studio.call("publish", ref=ref, phase="prepare", sha256=report["htmlSha256"])
    args = {"ref": ref, "sha256": item["sha256"]}
    plan = studio.call("publish", phase="prepare", **args)
    assert plan["plan"]["mediaType"] == "application/zip"
    with pytest.raises(DomainError):
        studio.call("publish", phase="execute", approval="0" * 64, **args)
    assert not list(studio.space.directory.glob("*.zip"))
    result = studio.call("publish", phase="execute", approval=plan["planHash"], **args)
    output = {}
    for row in result["_pendingArtifacts"]:
        blob = (studio.root / row["objectKey"]).read_bytes()
        assert row["sha256"] == sha(blob)
        output[row["mediaType"]] = blob
    assert set(output) == {"application/zip", "application/json"}
    assert not list(studio.space.directory.glob("*.html"))
    with ZipFile(BytesIO(output["application/zip"])) as archive:
        assert archive.namelist() == ["index.html"]
        page = archive.read("index.html")
        assert check_interaction(page)["passed"] and sha(page) == report["htmlSha256"]
    source = json.loads(output["application/json"])
    assert source["action"] == "interaction" and "movie" not in source
    assert [
        sha(render_scene({**source["scene"], "camera": view["camera"]})) for view in source["views"]
    ] == report["viewSha256"]


def test_review_reopens_synchronized_movie_and_refuses_other_scenes(studio: _Studio) -> None:
    first = studio.build()
    other = studio.patch(first, eye=[2, 1, 4])
    movie = studio.video(first)
    request = _request(first, other)
    item = studio.call("interaction", movieRef=movie["ref"], **request)
    audit = studio.call("review", ref=item["ref"])
    assert audit["passed"] and audit["hasAudio"] and audit["hasVideo"]
    assert audit["videoSha256"] == movie["sha256"] and audit["sha256"] == item["sha256"]
    changed = studio.patch(first, "object:o", position=[0.5, 0, 0])
    with pytest.raises(DomainError):
        studio.call("interaction", movieRef=studio.video(changed)["ref"], **request)
    assert not list((studio.root / "scratch").iterdir())


def test_reject_non_camera_changes_and_unsafe_references(studio: _Studio) -> None:
    first = studio.build()
    second = studio.patch(first, eye=[2, 1, 4])
    valid = _request(first, second)
    for invalid in (
        _request(first, first),
        _request(first, studio.patch(first, "material:c", color="#aa0022")),
        _request(first, studio.patch(first, "object:o", position=[0, 0.2, 0])),
        _request(first, studio.patch(studio.build("另一工作稿"), eye=[2, 1, 4])),
        _request(first, {"ref": "file:untrusted"}),
        {**valid, "title": "<script>"},
        {**valid, "action": "execute"},
        {**valid, "html": "replacement"},
        {**valid, "movieRef": "not-a-video"},
        {**valid, "views": valid["views"][:1]},
    ):
        with pytest.raises(DomainError):
            studio.call("interaction", **invalid)


def test_bad_quality_or_changed_bytes_block_delivery(studio: _Studio) -> None:
    first = studio.build(policy={"visibleIds": ["absent"]})
    second = studio.patch(first, eye=[2, 1, 4])
    request = _request(first, second)
    item = studio.call("interaction", **request)
    audit = studio.call("review", ref=item["ref"])
    assert not audit["passed"] and "view_1:hidden_object" in audit["issues"]
    with pytest.raises(DomainError):
        studio.call("publish", phase="prepare", ref=item["ref"], sha256=item["sha256"])
    forged = studio.space.put("interaction", {"request": request, "sha256": "0" * 64})
    with pytest.raises(DomainError):
        studio.call("review", ref=forged)
    (studio.space.directory / f"{first['sha256']}.png").write_bytes(b"changed")
    with pytest.raises(DomainError):
        studio.call("review", ref=item["ref"])
