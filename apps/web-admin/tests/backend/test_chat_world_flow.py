"""整景专用入口的离线验收。采用固定结构答复，实际装配和渲染，无外部网络。"""

import json
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.workers.processes import ProcessWorkers
from toolkits.studio_chat.autonomous import WorldSession, create_world_experience
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.workspace import encode, sha
from toolkits.studio_chat.world_camera import Motion
from toolkits.studio_chat.world_direction import stage
from toolkits.studio_chat.world_film import sample_views
from toolkits.studio_chat.world_grade import Grade, paint
from toolkits.studio_chat.world_plan import WorldPlan
from toolkits.studio_chat.world_precision import refine_world
from toolkits.studio_chat.world_quality import Review, compare, regression


def _layout() -> Record:
    return {
        "title": "展台",
        "concept": "中心物体与宽地面",
        "action": "轻轻上升",
        "cameras": [{"eye": [x, 3, 10], "target": [0, 1, 0]} for x in (0, 5, -4, 1)],
        "background": "#233355",
        "horizon": "#bfddea",
        "ambient": 0.45,
        "light": {"direction": [-1, 2, 1]},
        "effects": {},
        "slots": [
            {
                "id": "box",
                "design": "展品",
                "color": "#da9235",
                "size": [2, 2, 2],
                "base": [0, 0, 0],
                "detail": True,
            },
            {
                "id": "floor",
                "design": "地面",
                "color": "#616777",
                "size": [32, 1, 32],
                "base": [0, -1, 0],
            },
        ],
    }


def _reply(data: Record) -> Record:
    return {
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"content": encode(data).decode()}}],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_separate_world_pipeline(tmp_path: Path, legacy: bool) -> None:
    replies = [
        _layout(),
        _layout(),
        {"choice": "A", "reason": "检视主视图", "motion": {"type": "rigid", "travel": [0, 0.3, 0]}},
        {"reason": "保持"},
        {
            "materials": [{"id": "paint", "color": "#da9235"}],
            "parts": [{"id": "base", "kind": "box", "size": [1, 1, 1], "mat": "paint"}],
        },
        {"notes": "无需修改", "fixes": []},
    ]
    logs: dict[str, bytes] = {}

    def send(request: Record) -> Record:
        assert request["model"] == "deepseek-flash"
        if not legacy and not replies:
            if "三维结构总监" in request["messages"][0]["content"]:
                return _reply(_intent("keep"))
            assert "布景和照明总监" in request["messages"][0]["content"]
            return _reply({"rules": [], "reason": "保留背景"})
        return _reply(replies.pop(0))

    task = WorldSession("展台", send, journal=logs.__setitem__, budget=48)
    pool = ProcessWorkers(tmp_path)
    try:
        if legacy:
            result = await create_world_experience(
                task, pool, include_movie=False, parallel=True, precision=False
            )
        else:
            result = await create_world_experience(task, pool, include_movie=False, parallel=True)
    finally:
        await pool.close()
    assert not replies
    assert result["calls"] == (6 if legacy else 8)
    if not legacy:
        assert result["spec"] == json.loads(logs["precision-selection.json"])["spec"]
        assert json.loads(logs["baseline-evidence.json"])["spec"] == result["spec"]
        assert len(json.loads(logs["baseline-evidence.json"])["views"]) == 3
    assert not result["published"] and not result["artApproved"]
    assert result["selection"]["selected"] == "first"
    assert result["delivery"]["video"] is None
    assert result["delivery"]["webgl"]["sha256"] == sha(logs["world.html"])
    assert result["spec"] == result["delivery"]["project"]
    assert result["evidence"]["主角位移"] > 0
    assert {
        "index.html",
        "view-2.png",
        "first.png",
        "rough-1.png",
        "experience.json",
        "scene.json",
    } <= logs.keys()


def _intent(action: str) -> Record:
    return dict(
        action=action,
        diagnosis="确认主角",
        structure="独立实体",
        appearance="实色",
        criteria=["体积"],
    )


def _frame(color: str = "#8899aa") -> bytes:
    output = BytesIO()
    with Image.new("RGB", (864, 504), color) as picture:
        picture.save(output, format="PNG")
    return output.getvalue()


def test_analyzer_requires_three_verified_frames() -> None:
    scene = stage(WorldPlan.model_validate(_layout()), [], Motion(type="rigid", travel=[0, 0.3, 0]))
    spec = {**scene.spec, "width": 864, "height": 504}
    pixels = _frame()
    good = [(0, pixels), (1, pixels), (2, pixels)]
    row = good

    def render(html: bytes, n: int) -> list[tuple[int, bytes]]:
        assert n == 3 and b"canvas" in html
        return row

    assert sample_views(spec, scene.cameras(), render) == [pixels] * 3
    for invalid in (good[:2], good[::-1], good + [(3, pixels)], [(0, b"malformed")]):
        row = invalid
        with pytest.raises(ValueError):
            sample_views(spec, scene.cameras(), render)
    with pytest.raises(ValueError):
        sample_views(spec, scene.cameras()[1:], render)


@pytest.mark.asyncio
@pytest.mark.parametrize(("capacity", "calls"), [(9, 0), (10, 4), (12, 6)])
async def test_protected_budget_and_rejection(tmp_path: Path, capacity: int, calls: int) -> None:
    scene = stage(WorldPlan.model_validate(_layout()), [], Motion(type="rigid", travel=[0, 0.3, 0]))
    replies = [_intent("rebuild"), {"rules": [], "reason": "保留背景"}, {}]

    def send(request: Record) -> Record:
        return _reply(replies.pop(0) if replies else {})

    pixels = _frame()
    logs: dict[str, bytes] = {}
    task = WorldSession("展品", send, journal=logs.__setitem__, budget=capacity)
    pool = ProcessWorkers(tmp_path)
    try:
        after, result = await refine_world(
            task, pool, scene, reserve=4, rasterize=lambda html, n: list(enumerate([pixels] * n))
        )
    finally:
        await pool.close()
    assert after is scene and result["selected"] == "first"
    assert result["issues"] and task.calls == calls and task.calls + 4 <= capacity


@pytest.mark.asyncio
async def test_parallel_review_propagates_transport_failure(tmp_path: Path) -> None:
    scene = stage(WorldPlan.model_validate(_layout()), [], Motion(type="rigid", travel=[0, 0.3, 0]))

    def send(request: Record) -> Record:
        if "三维结构总监" in request["messages"][0]["content"]:
            raise ConnectionError("transport")
        return _reply({"rules": [], "reason": "无变化"})

    logs: dict[str, bytes] = {}
    task = WorldSession("布景", send, journal=logs.__setitem__)
    pool = ProcessWorkers(tmp_path)
    pixels = _frame()
    try:
        with pytest.raises(ConnectionError, match="transport"):
            await refine_world(
                task,
                pool,
                scene,
                parallel=True,
                rasterize=lambda html, n: list(enumerate([pixels] * n)),
            )
    finally:
        await pool.close()
    assert task.calls == 2 and "precision-set-1.json" in logs
    assert "precision-final.json" not in logs


@pytest.mark.asyncio
async def test_environment_rejection_keeps_verified_actor(tmp_path: Path) -> None:
    """前后两个环节独立，布景表决失败仅撤销布景。模拟传输和拍摄，真实装配和投影。"""
    scene = stage(WorldPlan.model_validate(_layout()), [], Motion(type="rigid", travel=[0, 0.3, 0]))
    blueprint: Record = {
        "materials": [{"id": "tint", "color": "#916cbb"}],
        "parts": [{"id": "base", "mat": "tint", "kind": "box", "size": [2, 2, 2]}],
        "links": [],
    }
    replies: list[Record] = [
        _intent("rebuild"),
        {"reason": "换光", "rules": [], "ambient": 0.66},
        blueprint,
        blueprint,
        {"reason": "保留形体"},
        *[{"choice": c, "reason": "对照实测和构件"} for c in ("B", "A", "B", "B")],
    ]
    images = iter(_frame(color) for color in ("#8899aa", "#857100", "#ccb133"))

    def render(html: bytes, n: int) -> list[tuple[int, bytes]]:
        return list(enumerate([next(images)] * n))

    def send(request: Record) -> Record:
        return _reply(replies.pop(0))

    logs: dict[str, bytes] = {}
    task = WorldSession("展品", send, journal=logs.__setitem__)
    pool = ProcessWorkers(tmp_path)
    try:
        after, result = await refine_world(task, pool, scene, rasterize=render)
    finally:
        await pool.close()
    assert task.calls == 9 and not replies
    assert after.ids == ["box.base"] and after.spec["ambient"] == scene.spec["ambient"]
    assert result["actor"]["adopted"] and not result["environment"]["adopted"]
    assert result["spec"] == result["actor"]["trial"] == result["environment"]["baseline"]
    assert result["spec"] == sha(encode(json.loads(logs["precision-final.json"])["spec"]))


@pytest.mark.asyncio
async def test_no_output_no_calls(tmp_path: Path) -> None:
    task = WorldSession("展台", lambda _: pytest.fail("缺少输出目录"))
    with pytest.raises(ValueError, match="输出"):
        await create_world_experience(task, ProcessWorkers(tmp_path))
    with pytest.raises(ValueError, match="上限"):
        CreativeSession("展台", task.send_once, budget=33)
    with pytest.raises(ValueError, match="上限"):
        WorldSession("展台", task.send_once, budget=49)


@pytest.mark.parametrize(
    ("choices", "winner"),
    [(["B", "A"], "refit"), (["B", "B"], "first"), (["tie", "A"], "first"), (["A", "B"], "first")],
)
def test_reverse_order_vote(choices: list[str], winner: str) -> None:
    seen = []

    def send(req: Record) -> Record:
        seen.append(
            [
                x["image_url"]["url"]
                for x in req["messages"][1]["content"]
                if x["type"] == "image_url"
            ]
        )
        return _reply({"choice": choices.pop(0), "reason": "以外形为准"})

    task = CreativeSession("展台", send)
    assert compare(task, b"original", b"updated")["selected"] == winner
    assert seen[0] == seen[1][::-1]
    assert compare(task, b"same", b"same")["selected"] == "first"
    assert task.calls == 2


def test_local_rebuild_bounds() -> None:
    plan = WorldPlan.model_validate(_layout())
    edit = {"id": "box", "instruction": "加高", "size": [2, 3, 2]}

    def apply(fixes: list[Record]) -> WorldPlan:
        return Review.model_validate({"notes": "验收", "fixes": fixes}).apply(plan)

    assert apply([edit]).slots[0].size[1] == 3
    assert plan.slots[0].size[1] == 2
    for invalid in (
        [edit, edit],
        [{**edit, "id": "floor"}],
        [{**edit, "base": [0, 10000, 0]}],
        [{**edit, "count": 3}],
    ):
        with pytest.raises(ValueError):
            apply(invalid)


def test_grade_immutable_and_metrics_gate() -> None:
    scene = stage(WorldPlan.model_validate(_layout()), [], Motion(type="rigid", travel=[0, 0.2, 0]))
    mat = scene.spec["materials"][0]
    after = paint(
        scene,
        Grade(source="first", reason="恢复颜色", materials=[{"id": mat["id"], "color": "#224488"}]),
    )
    assert after.spec["materials"][0]["color"] != mat["color"]
    assert after.spec["objects"] == scene.spec["objects"]
    assert not regression(scene, after)
    for key in ("emptyViews", "blockedViews", "maxSubjectDisplacement"):
        changed = deepcopy(after)
        changed.evidence["metrics"][key] = 0 if key == "maxSubjectDisplacement" else 100
        assert regression(scene, changed)
    changed = deepcopy(after)
    changed.spec["camera"]["fov"] += 1
    assert regression(scene, changed)
    for patch in ([{"id": "unknown"}], [mat, mat], [{**mat, "camera": {}}]):
        with pytest.raises(ValueError):
            paint(scene, Grade(source="first", reason="检查", materials=patch))
