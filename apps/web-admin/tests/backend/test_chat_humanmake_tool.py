"""真实 CPU 入口生成并重绘人物，不接入数据库、模型或交付服务。"""

import os
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from PIL import Image

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.humanmake import camera
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace, encode, sha


@pytest.fixture
def home() -> Iterator[Path]:
    """在验证目录内单独创建本次工作区，退出即清理临时人物源稿。"""
    root = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]).resolve()
    assert root.is_relative_to(
        Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
    )
    with TemporaryDirectory(dir=root) as path:
        yield Path(path)


def _invoke(home: Path, tool: str, *, scope: str = "b" * 64, **args: object) -> Record:
    return perform(
        dict(
            root=str(home),
            files={},
            scope=scope,
            phase="inspect",
            tool="studio_chat_" + tool,
            arguments=args,
        ),
        str(home),
    )


def _draft(home: Path) -> str:
    return str(
        _invoke(home, "draft", title="人物试稿", brief="穿外套的成年人", width=128, height=192)[
            "draftRef"
        ]
    )


def test_humanmake_worker_via_scene_review_and_patch(home: Path) -> None:
    draft = _draft(home)
    workspace = Workspace(home, "b" * 64)
    design = dict(goal="gesture", view="front", pose=dict(left=dict(raiseSide=130)), top="#bb6104")
    first = _invoke(home, "humanmake", draftRef=draft, design=design)
    assert first["candidate"] and first["ref"].startswith("image_")
    proof = first["humanmake"]
    assert proof["wristRise"]["L"] > 0 > proof["wristRise"]["R"]
    png = workspace.preview(first["ref"])
    assert sha(png) == first["sha256"]
    with Image.open(BytesIO(png)) as frame:
        assert frame.format == "PNG" and frame.size == (128, 192)
        assert frame.convert("RGB").getcolors(maxcolors=16) is None
    original = workspace.get(first["ref"], "image")
    assert original["draftRef"] == draft and original["action"] == "scene"
    source = original["source"]
    assert isinstance(source, dict)
    assert 0 < len(encode(original)) <= 512 * 1024
    assert sum(len(row["faces"]) for row in source["meshes"]) == proof["faces"] <= 18500
    assert all(len(m["vertices"]) <= 2048 and len(m["faces"]) <= 4096 for m in source["meshes"])
    assert len(source["meshes"]) <= 48 and len(source["objects"]) <= 512
    assert any(m["color"].lower() == design["top"] for m in source["materials"])
    result = _invoke(home, "review", ref=first["ref"])
    assert result["sourceReopened"] and result["sha256"] == first["sha256"]
    assert result["quality"]["occlusion"] == first["occlusion"]
    assert "_pendingArtifacts" not in result
    changes = [dict(target="camera", set=camera(proof["bounds"], "side", 128, 192))]

    def change_view(digest: str) -> Record:
        return _invoke(
            home, "scene", action="patch", ref=first["ref"], sha256=digest, changes=changes
        )

    with pytest.raises(DomainError) as stale:
        change_view("0" * 64)
    assert stale.value.status == 409
    second = change_view(first["sha256"])
    edited = workspace.get(second["ref"], "image")
    assert edited["parentRef"] == first["ref"] and edited["draftRef"] == draft
    assert len(encode(edited)) <= 512 * 1024
    assert edited["source"] == {**source, "camera": changes[0]["set"]}
    assert sha(workspace.preview(second["ref"])) == second["sha256"] != first["sha256"]
    assert workspace.preview(first["ref"]) == png
    verified = _invoke(home, "review", ref=second["ref"])
    assert verified["sourceReopened"] and verified["sha256"] == second["sha256"]
    other = "a" * 64
    with pytest.raises(DomainError) as forbidden:
        _invoke(home, "review", scope=other, ref=first["ref"])
    assert forbidden.value.status == 404
    with pytest.raises(DomainError) as unreadable:
        Workspace(home, other).preview(second["ref"])
    assert unreadable.value.status == 404


def test_no_humanmake_with_foreign_draft(home: Path) -> None:
    with pytest.raises(DomainError) as denied:
        _invoke(home, "humanmake", scope="a" * 64, draftRef=_draft(home), design={})
    assert denied.value.status == 404
    assert not Workspace(home, "a" * 64).directory.exists()


@pytest.mark.parametrize(
    "design",
    [
        {"goal": "gesture"},
        {"goal": "stride"},
        {"goal": "bend"},
        {"skin": "#gggggg"},
        {"pose": {"right": {"elbow": 999}}},
        {"script": "private-input"},
    ],
)
def test_reject_bad_design_without_persisting_candidate(home: Path, design: Record) -> None:
    draft = _draft(home)
    folder = Workspace(home, "b" * 64).directory
    before = set(folder.iterdir())
    with pytest.raises(DomainError) as exc:
        _invoke(home, "humanmake", draftRef=draft, design=design)
    assert exc.value.status == 422 and exc.value.code == "studio_tool_arguments_invalid"
    assert str(home) not in exc.value.detail and "private-input" not in exc.value.detail
    assert "#gggggg" not in exc.value.detail and "999" not in exc.value.detail
    assert set(folder.iterdir()) == before
