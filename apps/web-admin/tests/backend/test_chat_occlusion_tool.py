"""独立工具的静帧遮挡摘要。不读取用户配置，候选仅存放在测试专用工作区。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from toolkits.studio_chat import scene_occlusion
from toolkits.studio_chat.candidate import quality
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import scene_report
from toolkits.studio_chat.scene_occlusion import occlusion_summary
from toolkits.studio_chat.worker import perform
from toolkits.studio_chat.workspace import encode


def _box(name: str, depth: float) -> Record:
    return {"mesh": "box", "id": name, "material": "paint", "position": [0, 0, depth]}


def _spec() -> Record:
    return {
        "width": 160,
        "height": 96,
        "camera": {"eye": [0, 0, 5], "target": [0, 0, 0]},
        "meshes": [{"type": "box", "id": "box"}],
        "materials": [{"id": "paint", "color": "#775544"}],
        "objects": [_box("detail", -1), _box("cover", 1)],
    }


def test_scene_tool_build_patch_and_still_review_share_occlusion_evidence() -> None:
    root = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"]).resolve()
    assert root.is_relative_to(
        Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
    )
    with TemporaryDirectory(dir=root) as folder:

        def call(tool: str, **args: object) -> Record:
            return perform(
                {
                    "tool": "studio_chat_" + tool,
                    "phase": "inspect",
                    "arguments": args,
                    "scope": "f" * 64,
                    "root": folder,
                    "files": {},
                },
                folder,
            )

        draft = call(
            "draft",
            title="双层",
            brief="零件可见",
            width=160,
            height=96,
            policy={"visibleIds": ["detail"]},
        )
        scene = call("scene", action="build", draftRef=draft["draftRef"], spec=_spec())
        summary = scene["occlusion"]
        assert summary["available"] and summary["omitted"] == 0
        detail = summary["objects"][0]
        assert detail["id"] == "detail" and detail["transmission"] == 0
        assert detail["blockers"][0]["id"] == "cover"
        review = call("review", ref=scene["ref"])["quality"]
        assert not review["passed"] and review["missing"] == ["detail"]
        assert review["occlusion"] == summary
        changed = call(
            "scene",
            action="patch",
            ref=scene["ref"],
            sha256=scene["sha256"],
            changes=[{"target": "object:cover", "set": {"position": [2, 0, 1]}}],
        )
        assert changed["occlusion"]["objects"][0]["transmission"] == 1
        check = call("review", ref=changed["ref"])["quality"]
        assert check["passed"] and check["occlusion"] == changed["occlusion"]
        assert call("review", ref=scene["ref"])["quality"] == review


def test_detail_report_does_not_affect_per_frame_or_default_visibility() -> None:
    assert "occlusion" not in scene_report(_spec())
    assert "occlusion" not in quality(b"", {"action": "scene", "spec": _spec()}, {})


@pytest.mark.parametrize(
    "width,height", [(64, 1920), (1920, 64), (128, 1920), (1920, 128), (1920, 1080)]
)
def test_summary_preserves_extreme_valid_aspects(width: int, height: int) -> None:
    report = occlusion_summary({**_spec(), "width": width, "height": height}, [])
    sample = report["sample"]
    assert report["available"]
    assert 64 <= sample["width"] <= width and 64 <= sample["height"] <= height
    assert sample["width"] / sample["height"] == pytest.approx(width / height, rel=0.01)


def test_summary_bounds_objects_blockers_and_ranks_large_hidden_parts() -> None:
    spec = _spec()
    spec["objects"] = [
        _box("rear", -1),
        *[
            {**_box(f"pillar{i}", 1), "position": [i * 0.24 - 0.36, 0, 1], "scale": [0.24, 1, 0.1]}
            for i in range(4)
        ],
        *[
            {**_box(f"far{i}", -3), "position": [i * 0.1, 0, -3], "scale": [0.04, 0.1, 0.01]}
            for i in range(30)
        ],
    ]
    report = occlusion_summary(spec, ["far29"])
    rows = report["objects"]
    assert report["omitted"] == 27 and len(rows) == 8
    assert rows[0]["id"] == "far29"
    by_id = {row["id"]: row for row in rows}
    assert len(by_id["rear"]["blockers"]) == 2 and by_id["rear"]["omittedBlockers"] == 2
    assert len(encode(report)) < 4096
    assert "@water" in report["meaning"]


def test_empty_view_or_unavailable_sampling_never_invents_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = _spec()
    assert occlusion_summary({**spec, "objects": []}, [])["reason"] == "empty_scene"
    behind = occlusion_summary({**spec, "objects": [_box("back", 8)]}, [])
    assert behind["available"] and not behind["objects"] and behind["omitted"] == 1

    def reject(*args: object, **kwargs: object) -> None:
        raise ValueError("场景过度重叠，请减少重叠面或降低采样与输出尺寸")

    monkeypatch.setattr(scene_occlusion, "occlusion_report", reject)
    result = occlusion_summary(spec, [])
    assert not result["available"] and result["reason"] == "sample_overlap_limit"

    def invalid(*args: object, **kwargs: object) -> None:
        raise ValueError("无效实例")

    monkeypatch.setattr(scene_occlusion, "occlusion_report", invalid)
    with pytest.raises(ValueError, match="无效实例"):
        occlusion_summary(spec, [])
