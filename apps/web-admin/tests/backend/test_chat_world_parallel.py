"""整景并行工具的真实受管进程回归，以及可控的迟到、取消和限时检查。"""

import asyncio
from pathlib import Path

import pytest

from app.workers.processes import ProcessWorkers, WorkFunction
from toolkits.studio_chat import world_parallel
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene import render_scene
from toolkits.studio_chat.world_parallel import compile_batch, render_batch

pytestmark = pytest.mark.asyncio


def _check_released(root: Path) -> None:
    assert not list(root.iterdir())


def _scene() -> Record:
    return {
        "width": 128,
        "height": 80,
        "materials": [{"id": "c", "color": "#a26543"}],
        "meshes": [{"id": "b", "type": "box"}],
        "objects": [{"id": "o", "mesh": "b", "material": "c", "position": [0, 0, 0]}],
    }


def _job(prefix: str) -> Record:
    return {
        "prefix": prefix,
        "size": [1, 2, 1],
        "origin": [0, 1, 0],
        "triangles": 100,
        "objects": 1,
        "meshes": 1,
        "materials": 1,
        "data": {
            "materials": [{"id": "c", "color": "#225588"}],
            "parts": [
                {"id": "body", "kind": "box", "mat": "c", "center": [0, 0, 0], "size": [1, 2, 1]}
            ],
        },
    }


_FRONT = {"eye": [0, 1, 4], "target": [0, 0, 0]}
_SIDE = {"eye": [3, 1, 2], "target": [0, 0, 0]}


async def test_render_processes_keep_order_and_share_identical_pixels(tmp_path: Path) -> None:
    pool = ProcessWorkers(tmp_path)
    spec = _scene()
    try:
        results = await render_batch(pool, spec, [_FRONT, _SIDE, _FRONT])
        assert results[0] == results[2] == render_scene({**spec, "camera": _FRONT})
        assert results[1] == render_scene({**spec, "camera": _SIDE}) != results[0]
        assert "camera" not in spec
        _check_released(tmp_path)
    finally:
        await pool.close()


async def test_compile_preserves_prefix_and_rejects_invalid_group(tmp_path: Path) -> None:
    pool = ProcessWorkers(tmp_path)
    try:
        assert await compile_batch(pool, []) == []
        with pytest.raises(ValueError, match="前缀冲突"):
            await compile_batch(pool, [_job("a"), _job("a")])
        fragments = await compile_batch(pool, [_job("z"), _job("b")])
        assert [f["materials"][0]["id"] for f in fragments] == ["z.c", "b.c"]
        with pytest.raises(ValueError, match="第 2 项"):
            await compile_batch(pool, [_job("a"), {**_job("b"), "triangles": 0}])
        _check_released(tmp_path)
    finally:
        await pool.close()


class _Delayed(ProcessWorkers):
    """控制回执抵达时刻，避免用进程启动速度判断并发。"""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.stale = False
        self.cancelled = 0

    async def _run(self, function: WorkFunction, payload: Record, duration: float) -> Record:
        del duration
        self.started.set()
        try:
            await self.resume.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if self.stale:
            return {"ticket": "older-batch"}
        return function(payload, str(self.root / "single-job"))


async def test_rejects_stale_receipt_and_midflight_edit(tmp_path: Path) -> None:
    pool = _Delayed(tmp_path)
    spec = _scene()
    task = asyncio.create_task(render_batch(pool, spec, [_FRONT]))
    await pool.started.wait()
    spec["width"] += 1
    pool.resume.set()
    with pytest.raises(ValueError, match="场景已改变"):
        await task
    pool.stale = True
    with pytest.raises(ValueError, match="过期"):
        await render_batch(pool, spec, [_FRONT])
    _check_released(tmp_path)


@pytest.mark.parametrize("cancel", [True, False])
async def test_whole_batch_settles_before_removing_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    pool = _Delayed(tmp_path)
    if not cancel:
        monkeypatch.setattr(world_parallel, "_BATCH_SECONDS", 0.05)
    task = asyncio.create_task(render_batch(pool, _scene(), [_FRONT, _SIDE]))
    await pool.started.wait()
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    assert not pool.tasks
    assert pool.cancelled == 2
    _check_released(tmp_path)
