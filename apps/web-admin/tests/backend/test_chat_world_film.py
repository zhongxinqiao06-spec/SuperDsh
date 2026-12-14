"""离线逐帧取样、媒体复核、局部重建和回退。"""

import json
from io import BytesIO

import pytest
from PIL import Image

from toolkits.studio_chat.art_movie import audit_frames
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.video_timeline import Timeline
from toolkits.studio_chat.workspace import encode
from toolkits.studio_chat.world_camera import Motion
from toolkits.studio_chat.world_direction import stage
from toolkits.studio_chat.world_film import checked_pixels, frame_source
from toolkits.studio_chat.world_plan import WorldPlan
from toolkits.studio_chat.world_retake import rebind
from toolkits.studio_chat.world_studio import prefer_retake


def _track() -> Timeline:
    return Timeline.model_validate(
        {
            "width": 96,
            "height": 64,
            "fps": 24,
            "frames": 2,
            "tracks": [
                {"target": "camera", "property": "eye", "keys": [[0, 0, 2, 8], [1, 1, 2, 8]]}
            ],
        }
    )


def _png(size: tuple[int, int] = (96, 64), alpha: int = 255) -> bytes:
    output = BytesIO()
    with Image.new("RGBA", size, (1, 2, 3, alpha)) as canvas:
        canvas.save(output, format="PNG")
    return output.getvalue()


def test_offline_frames_exact_order_count_size_and_alpha() -> None:
    track = _track()
    valid = _png()
    assert (
        list(checked_pixels([(0, valid), (1, valid)], track)) == [bytes([1, 2, 3]) * (96 * 64)] * 2
    )
    for bad in (
        [(0, valid)],
        [(1, valid), (0, valid)],
        [(0, valid), (1, valid), (2, valid)],
        [(0, b"foreign")],
        [(0, _png(alpha=8))],
        [(0, _png((96, 32)))],
    ):
        with pytest.raises(ValueError):
            list(checked_pixels(bad, track))


def test_frame_source_driven_by_project_not_wall_clock() -> None:
    source = {
        "action": "scene",
        "spec": {
            "width": 96,
            "height": 64,
            "time": 1.5,
            "camera": {"eye": [0, 2, 8], "target": [0, 0, 0], "fov": 40},
            "materials": [{"id": "m", "color": "#85acdd"}],
            "effects": {},
            "meshes": [{"type": "box", "id": "b"}],
            "objects": [{"id": "o", "mesh": "b", "material": "m", "position": [0, 0, 0]}],
        },
    }
    page = frame_source(source, _track()).decode()
    frames = json.loads(page.split('type="application/json">')[1].split("</script>")[0])["cameras"]
    assert [f["eye"][0] for f in frames] == [0, 1]
    assert frames[1]["time"] == pytest.approx(1.5 + 1 / 24)
    assert "requestAnimationFrame" not in page
    assert "drawFrame" in page and "script-src 'sha256-" in page


@pytest.mark.parametrize(
    "issue",
    [
        {"frame": 1, "position": "中心", "issue": "遮挡"},
        {"帧号": 1, "位置": "中心", "问题": "遮挡"},
    ],
)
def test_directed_issue_must_refer_to_sampled_frame(issue: Record) -> None:
    def send(_request: Record) -> Record:
        reply = {"observations": "主体移动", "remaining": [issue], "blocking": True}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": encode(reply).decode()}}],
        }

    frames = [(i, _png()) for i in (0, 1, 2)]
    report = audit_frames(CreativeSession("运动", send), frames)
    assert report["reviewed"] and report["blocking"]
    issue["frame" if "frame" in issue else "帧号"] = 12
    assert not audit_frames(CreativeSession("运动", send), frames)["reviewed"]
    assert not prefer_retake({"blocking": False}, report)
    assert prefer_retake(report, {"reviewed": True, "blocking": False})
    assert not prefer_retake(report, {"reviewed": False})


def test_only_interactive_movie_separates_web_controls_from_frame_audit() -> None:
    seen = []

    def send(request: Record) -> Record:
        seen.append(json.loads(request["messages"][1]["content"][0]["text"]))
        reply = {"observations": "主体匀速移动", "remaining": [], "blocking": False}
        return {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": encode(reply).decode()}}],
        }

    frames = [(i, _png()) for i in (0, 1, 2)]
    for interactive in (False, True):
        assert audit_frames(CreativeSession("影片", send), frames, interactive=interactive)[
            "reviewed"
        ]
    assert "验收范围" not in seen[0] and "独立网页" in seen[1]["验收范围"]


def test_rebuild_keeps_world_motion_and_refuses_new_air_gap() -> None:
    plan = WorldPlan.model_validate(
        {
            "title": "展品",
            "concept": "台上展示",
            "action": "轻动",
            "ambient": 0.3,
            "effects": {},
            "background": "#123456",
            "horizon": "#ababab",
            "light": {"direction": [1, 1, 0]},
            "cameras": [{"eye": [x, 3, 11], "target": [0, 1, 0]} for x in [0, 3, -5, 1]],
            "slots": [
                {
                    "id": "show",
                    "design": "主体",
                    "detail": True,
                    "base": [0, 0, 0],
                    "size": [2, 2, 2],
                    "color": "#77abcc",
                },
                {
                    "id": "floor",
                    "design": "地面",
                    "base": [0, -1, 0],
                    "size": [22, 1, 22],
                    "color": "#777777",
                },
            ],
        }
    )
    first = stage(plan, [], Motion(type="rigid", travel=[0, 0.3, 0]))
    part = {"id": "plate", "kind": "box", "mat": "coat", "size": [1, 0.5, 1]}
    data: Record = {
        "materials": [{"id": "coat", "color": "#83b1ab"}],
        "parts": [part, {**part, "id": "cap", "center": [0, 3, 0]}],
    }
    with pytest.raises(ValueError, match="分离"):
        rebind(first, data)
    data["parts"][1]["center"] = [0, 0.5, 0]
    new = rebind(first, data)
    assert new.spec["objects"][-1] == first.spec["objects"][-1]
    assert new.spec["motions"][0]["objects"] == new.ids
    assert new.ids != first.ids and first.cameras() == new.cameras()
