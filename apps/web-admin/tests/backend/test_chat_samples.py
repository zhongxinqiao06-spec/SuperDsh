"""将已审阅的 Flash 设计离线送过扩展契约与真实 CPU 工具，保留可打开的临时样片。

只读取合成样例，不读用户模型配置。逐步取回真实引用与摘要，不创建会话或登记作品。
"""

import json
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image

from app.infrastructure.schema_validation import JsonSchemaValidator
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.interaction_candidate import audit_interaction
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import Workspace, encode, sha

_TESTS = Path(__file__).resolve().parents[1]
_RESOURCES = _TESTS.parent / "backend" / "resources"
_FIXTURES = _TESTS / "fixtures" / "studio-chat"


@dataclass
class _Sample:
    folder: Path
    schemas: Record
    sample: Record
    space: Workspace
    scope: str

    @classmethod
    def open(cls, root: Path, name: str) -> "_Sample":
        """用本机包的真实清单约束调用，临时空间每案独立。"""
        root = root / name
        root.mkdir()
        sample = json.loads((_FIXTURES / f"{name}.json").read_bytes())
        descriptor = json.loads((_RESOURCES / "extensions/builtin-studio-chat.json").read_bytes())
        schemas = {t["id"]: t["inputSchema"] for t in descriptor["tools"]}
        scope = sha(encode(sample))
        return cls(root, schemas, sample, Workspace(root, scope), scope)

    def call(self, tool: str, **args: object) -> Record:
        identifier = "studio_chat_" + tool
        JsonSchemaValidator().validate_tool_arguments(args, self.schemas[identifier])
        payload: dict[str, object] = {
            "tool": identifier,
            "arguments": args,
            "root": str(self.folder),
            "files": {"file:input": str(self.folder / "original.png")},
            "mediaType": "image/png",
            "scope": self.scope,
            "phase": "inspect",
        }
        assert tool != "publish"
        result = perform(payload, str(self.folder))
        with (self.folder / "trace.jsonl").open("ab") as trace:
            trace.write(encode({"tool": identifier, "arguments": args, "result": result}) + b"\n")
        return result

    def draft(self) -> str:
        spec = self.sample.get("spec", {"width": 768, "height": 1024})
        return str(
            self.call(
                "draft",
                title=self.sample["title"],
                brief=self.sample["brief"],
                width=spec["width"],
                height=spec["height"],
                policy=self.sample.get("policy", {}),
            )["draftRef"]
        )

    def picture(self, label: str, candidate: Record, *, passed: bool = True) -> Record:
        image = self.space.preview(candidate["ref"])
        assert sha(image) == candidate["sha256"]
        (self.folder / f"{label}.png").write_bytes(image)
        review = self.call("review", ref=candidate["ref"])
        assert review["sourceReopened"] and review["passed"] is passed, review["issues"]
        return review


def _source(item: Record) -> Record:
    return {"ref": item["ref"], "sha256": item["sha256"]}


def test_poster_feedback_and_single_text_edit(tmp_path: Path) -> None:
    """复现长行少量字压在深色图形上的漏检，并保证续改只动目标文字区。"""
    job = _Sample.open(tmp_path, "poster")
    first = job.call("draw", draftRef=job.draft(), action="draw", spec=job.sample["spec"])
    report = job.picture("original", first, passed=False)
    finding = report["quality"]["findings"][0]
    assert finding["code"] == "low_contrast" and finding["id"] == "subtitle"
    x, y, w, h = finding["box"]
    a, b, c, d = finding["weakBox"]
    assert x <= a < a + c <= x + w and y <= b < b + d <= y + h
    # 局部明暗相反，黑白换色都不能解决。自动流程不得以无效修改冒充进步。
    auto = job.call("repair", **_source(first), automatic=True)
    assert not auto["modified"] and auto["ref"] == first["ref"]
    attachment = job.call("media", attachmentId="input")
    assert attachment["sha256"] == first["sha256"]
    evidence = job.call("inspect", action="evidence", ref=attachment["ref"])
    assert evidence["sha256"] == first["sha256"] and not evidence["visualReviewed"]
    fixed = job.call("repair", **_source(first), changes=job.sample["repair"])
    job.picture("fixed", fixed)
    final = job.call("repair", **_source(fixed), changes=job.sample["revision"])
    job.picture("revised", final)
    diff = job.call(
        "inspect", action="diff", ref=fixed["ref"], otherRef=final["ref"], region=finding["box"]
    )
    assert diff["changedPixels"] > 0 and not diff["outsideChangedPixels"]
    assert job.space.preview(first["ref"]) == (job.folder / "original.png").read_bytes()


@pytest.mark.parametrize("name", ["orb", "conductor"])
def test_subject_replay(name: str, tmp_path: Path) -> None:
    """冻结单体工程和人物设计，分别验证通用场景与专用造型的实图复核。"""
    job = _Sample.open(tmp_path, name)
    if "design" in job.sample:
        image = job.call("humanmake", draftRef=job.draft(), design=job.sample["design"])
        height = image["humanmake"]["wristRise"]
        assert height["R"] > 0 > height["L"]
    else:
        image = job.call("scene", draftRef=job.draft(), action="build", spec=job.sample["spec"])
        assert len(job.sample["spec"]["objects"]) == 1
        # 釉面受光照和雾影响，不能在成图中硬查材质的原始十六进制色值。
        # 暖色背景和橙色器身上的蓝色部分应构成一条横向宽于高度的窄带。
        with Image.open(BytesIO(job.space.preview(image["ref"]))) as picture:
            red, green, blue = np.asarray(picture.convert("RGB")).transpose(2, 0, 1)
            rows, cols = np.nonzero((blue > green) & (green > red))
            assert len(rows) and np.ptp(cols) > np.ptp(rows) > 0
    job.picture(name, image)
    source = job.space.get(image["ref"], "image")["source"]
    (job.folder / "scene.json").write_bytes(encode(source))


def test_orbit_film_and_roaming(tmp_path: Path) -> None:
    """同一工程换机位，检查编码后实际帧与可重开的内嵌视频离线包。"""
    job = _Sample.open(tmp_path, "orbit")
    first = job.call("scene", draftRef=job.draft(), action="build", spec=job.sample["spec"])
    job.picture("start", first)
    second = job.call(
        "scene",
        action="patch",
        **_source(first),
        changes=[{"target": "camera", "set": job.sample["alternate"]}],
    )
    job.picture("end", second)
    assert first["sha256"] != second["sha256"]
    video = job.call("video", **_source(first), timeline=job.sample["timeline"])
    movie = job.space.read(str(job.space.get(video["ref"], "video")["mp4"]))
    assert sha(movie) == video["sha256"]
    (job.folder / "orbit.mp4").write_bytes(movie)
    report = job.call("review", ref=video["ref"])
    assert report["passed"] and report["durationMs"] == 2000 and report["frames"] == 24
    hashes = set()
    for index in (0, 12, 23):
        still = job.call("inspect", action="frame", ref=video["ref"], frame=index)
        frame = job.space.preview(still["ref"])
        hashes.add(sha(frame))
        (job.folder / f"frame-{index}.png").write_bytes(frame)
    assert len(hashes) == 3
    package = job.call(
        "interaction",
        action="interaction",
        title=job.sample["title"],
        views=[{"name": "正面", "ref": first["ref"]}, {"name": "侧面", "ref": second["ref"]}],
        movieRef=video["ref"],
    )
    assert job.call("review", ref=package["ref"])["passed"]
    _, data, source, proof = audit_interaction(job.space, package["ref"], str(job.folder))
    assert proof["hasVideo"] and proof["hasRoam"] and sha(data) == package["sha256"]
    with ZipFile(BytesIO(data)) as archive:
        assert archive.namelist() == ["index.html"] and archive.testzip() is None
    (job.folder / "orbit.zip").write_bytes(data)
    (job.folder / "source.json").write_bytes(encode(source))
