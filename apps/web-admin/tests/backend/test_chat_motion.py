"""真实工作进程入口的场景、视频与交付收据衔接测试。不启动 DSH 或供应商调用。"""

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.video import render_video, sample_video, validate_timeline
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace

SCOPE = "a" * 64
SIZE = {"width": 128, "height": 80}


@dataclass
class Worker:
    """构造宿主可信参数。工具参数单独传入，工作区不接受模型输入的路径。"""

    root: Path
    directory: str

    def call(
        self,
        name: str,
        *,
        phase: str = "inspect",
        approval: str | None = None,
        scope: str = SCOPE,
        **arguments: object,
    ) -> dict:
        return perform(
            {
                "tool": "studio_chat_" + name,
                "arguments": arguments,
                "phase": phase,
                "approval": approval,
                "root": str(self.root),
                "scope": scope,
                "files": {},
                "mediaType": "",
            },
            self.directory,
        )

    def draft(self, locked: bool = False) -> str:
        return str(
            self.call(
                "draft",
                title="立方体转台",
                brief="镜头绕过铜色方块",
                width=SIZE["width"],
                height=SIZE["height"],
                policy={"lockedIds": ["cube"]} if locked else {},
            )["draftRef"]
        )


@pytest.fixture
def worker() -> Iterator[Worker]:
    base = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]).resolve()
    assert base.is_relative_to(
        Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
    )
    with TemporaryDirectory(dir=base) as temporary:
        directory = Path(temporary) / "scratch"
        directory.mkdir()
        yield Worker(Path(temporary) / "objects", str(directory))
        assert not list(directory.iterdir())


def _scene(worker: Worker, *, locked: bool = False) -> dict:
    return worker.call(
        "scene",
        action="build",
        draftRef=worker.draft(locked),
        spec={
            **SIZE,
            "camera": {"eye": [0, 1, 4], "target": [0, 0, 0]},
            "materials": [{"id": "bronze", "color": "#ae7034", "roughness": 0.3}],
            "meshes": [{"id": "block", "type": "box"}],
            "objects": [
                {"id": "cube", "mesh": "block", "position": [0, 0, 0], "material": "bronze"}
            ],
        },
    )


def _timeline() -> dict:
    return {
        **SIZE,
        "fps": 6,
        "frames": 6,
        "toneHz": 220,
        "tracks": [
            {"target": "camera", "property": "eye", "keys": [[0, 2, 1, 4], [5, -2, 2, 4]]},
            {
                "target": "object:cube",
                "property": "rotation",
                "keys": [[0, 0, 0, 0], [5, 0, 60, 0]],
                "easing": "smooth",
            },
        ],
    }


def test_scene_revision_video_review_and_source_delivery(worker: Worker) -> None:
    """修改机位不破坏旧稿。抽帧、确认和源稿重绘必须指向同一真实视频。"""
    original = _scene(worker)
    assert original["projection"]["visibleObjects"] == ["cube"]
    scene = worker.call(
        "scene",
        action="patch",
        ref=original["ref"],
        sha256=original["sha256"],
        changes=[{"target": "camera", "set": {"eye": [2, 1, 4]}}],
    )
    assert original["ref"] != scene["ref"] and original["sha256"] != scene["sha256"]
    assert original["projection"]["geometrySha256"] == scene["projection"]["geometrySha256"]
    for candidate in (original, scene):
        report = worker.call("review", ref=candidate["ref"])
        assert report["passed"] is True and report["sha256"] == candidate["sha256"]

    video = worker.call("video", ref=scene["ref"], sha256=scene["sha256"], timeline=_timeline())
    ref = video["ref"]
    report = worker.call("review", ref=ref)
    assert report["passed"] is True and report["sha256"] == video["sha256"]
    assert report["sourceReopened"] and report["hasAudio"] and report["durationMs"] == 1000
    assert [row["frame"] for row in report["frameChecks"]] == [0, 3, 5]
    assert not any(row["issues"] for row in report["frameChecks"])
    frame = worker.call("inspect", action="frame", ref=ref, frame=3)
    png = Workspace(worker.root, SCOPE).preview(frame["ref"])
    with decode_image(png) as image:
        assert image.size == (SIZE["width"], SIZE["height"])
    with pytest.raises(DomainError):
        worker.call("review", ref=frame["ref"])

    publish = {"ref": ref, "sha256": report["sha256"]}
    prepared = worker.call("publish", phase="prepare", **publish)
    assert "_pendingArtifacts" not in prepared
    assert prepared["plan"]["mediaType"] == "video/mp4"
    assert prepared["plan"]["sha256"] == video["sha256"]
    with pytest.raises(DomainError) as invalid:
        worker.call("publish", phase="execute", approval="0" * 64, **publish)
    assert invalid.value.status == 409
    result = worker.call("publish", phase="execute", approval=prepared["planHash"], **publish)
    artifacts: dict[str, bytes] = {}
    assert len(result["_pendingArtifacts"]) == 2
    for item in result["_pendingArtifacts"]:
        assert item["metadata"]["candidateRef"] == ref
        path = (worker.root / item["objectKey"]).resolve()
        assert path.is_relative_to(worker.root.resolve())
        blob = path.read_bytes()
        assert sha256(blob).hexdigest() == item["sha256"]
        artifacts[item["mediaType"]] = blob
    assert set(artifacts) == {"video/mp4", "application/json"}
    movie = artifacts["video/mp4"]
    assert movie[4:8] == b"ftyp"
    assert sha256(movie).hexdigest() == video["sha256"]
    assert sample_video(movie, 3, worker.directory) == png
    source = json.loads(artifacts["application/json"])
    assert prepared["plan"]["sourceSha256"] == sha256(artifacts["application/json"]).hexdigest()
    assert source["action"] == "video" and source["document"]["action"] == "scene"
    assert source["document"]["spec"]["camera"]["eye"] == [2, 1, 4]
    assert source["timeline"] == validate_timeline(_timeline())
    rerendered = render_video(source["document"], source["timeline"], worker.directory)
    assert sample_video(rerendered, 3, worker.directory) == png


def test_worker_rejects_stale_scene_and_wrong_workspace(worker: Worker) -> None:
    original = _scene(worker)
    ref = original["ref"]
    changes = [{"target": "object:cube", "set": {"position": [0.1, 0, 0]}}]
    with pytest.raises(DomainError) as stale:
        worker.call("scene", action="patch", ref=ref, sha256="0" * 64, changes=changes)
    assert stale.value.status == 409
    with pytest.raises(DomainError) as invalid:
        worker.call("video", ref=ref, sha256="0" * 64, timeline=_timeline())
    assert invalid.value.status == 409
    with pytest.raises(DomainError) as external:
        worker.call(
            "video", ref=ref, sha256=original["sha256"], scope="b" * 64, timeline=_timeline()
        )
    assert external.value.status in {403, 404}
    with pytest.raises(DomainError):
        worker.call("inspect", ref=ref, action="frame", frame=0)


def test_worker_planar_video_uses_the_real_layer(worker: Worker) -> None:
    draw = worker.call(
        "draw",
        action="draw",
        draftRef=worker.draft(),
        spec={
            **SIZE,
            "background": "#0e2029",
            "layers": [
                {"id": "disk", "type": "ellipse", "fill": "#eea822", "box": [18, 16, 32, 32]}
            ],
        },
    )
    timeline = {
        **SIZE,
        "fps": 5,
        "frames": 5,
        "tracks": [{"target": "layer:disk", "property": "offset", "keys": [[0, 0, 0], [4, 60, 0]]}],
    }
    movie = worker.call("video", ref=draw["ref"], sha256=draw["sha256"], timeline=timeline)
    start, end = [
        worker.call("inspect", ref=movie["ref"], action="frame", frame=index)["ref"]
        for index in [0, 4]
    ]
    difference = worker.call("inspect", ref=start, otherRef=end, action="diff")
    assert difference["changedPixels"] > 1000
    assert worker.call("review", ref=movie["ref"])["passed"]


def test_worker_locked_instance_guards_material_edit_and_animation(worker: Worker) -> None:
    """父稿锁定对象时，修改共用材质或另建时间线均不能越过保护条件。"""
    scene = _scene(worker, locked=True)
    ref, digest = scene["ref"], scene["sha256"]
    with pytest.raises(DomainError) as material:
        worker.call(
            "scene",
            action="patch",
            ref=ref,
            sha256=digest,
            changes=[{"target": "material:bronze", "set": {"color": "#101010"}}],
        )
    assert material.value.status == 422
    with pytest.raises(DomainError) as animated:
        worker.call("video", ref=ref, sha256=digest, timeline=_timeline())
    assert animated.value.status == 422
    assert not list(worker.root.rglob("*.mp4"))
    assert worker.call("review", ref=ref)["sha256"] == digest
