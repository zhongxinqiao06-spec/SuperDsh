"""后台制作验收。真实 PostgreSQL 租约、受管 CPU 进程与三机位复核。"""

import asyncio
import json
from base64 import b64decode
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient
from studio_chat_render_live import save, seed
from studio_director_live import login_creator
from test_chat_creation import BASE, configure_flash

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.background_render import build_recipe, cache_space
from toolkits.studio_chat.interaction_template import DATA_CLOSE, DATA_OPEN
from toolkits.studio_chat.workspace import Workspace

PROJECT: dict = {
    "title": "环行试验台",
    "scene": {
        "width": 96,
        "height": 80,
        "meshes": [{"id": "m", "type": "sphere", "segments": 12}],
        "materials": [{"id": "red", "color": "#ff3300"}],
        "objects": [{"id": "ball", "mesh": "m", "material": "red", "position": [0, 0, 0]}],
    },
    "views": [
        {"name": str(i), "camera": {"eye": [i, 0, 3], "target": [0, 0, 0], "fov": 45}}
        for i in (0, 2, -2)
    ],
}


async def _status(client: AsyncClient, url: str, state: str) -> dict:
    async with asyncio.timeout(100):
        while True:
            rows = (await client.get(url)).json()["items"]
            if rows[0]["state"] == state:
                return rows[0]
            assert rows[0]["state"] in ("queued", "rendering"), rows
            await asyncio.sleep(0.2)


async def test_resume_and_publish(platform: tuple[FastAPI, AsyncClient]) -> None:
    app, client = platform
    await bootstrap(client)
    services = app.state.services
    media = services.media_jobs
    await configure_flash(app)
    await media.close()
    with patch.object(services.studio_chat.models, "require_current", return_value="selected"):
        sid, walk = await seed(app, client, PROJECT)
        base = BASE + "/threads/" + sid
        url = base + "/renders"
        body = {
            "requestKey": "one",
            "revision": 0,
            "seconds": 2,
            "fps": 6,
            "ref": walk["ref"],
            "confirmed": True,
        }
        invalid: list[tuple[dict, int]] = [
            ({"confirmed": False}, 422),
            ({"revision": 9}, 409),
            ({"fps": 30, "seconds": 12}, 422),
            ({"root": "bad"}, 422),
            ({"ref": "interaction_" + "a" * 64}, 409),
        ]
        for change, code in invalid:
            assert (await client.post(url, json={**body, **change})).status_code == code
        first, other = await asyncio.gather(*(client.post(url, json=body) for _ in range(2)))
        assert first.status_code == other.status_code == 200, (first.text, other.text)
        job = first.json()
        assert job["id"] == other.json()["id"] and job["state"] == "queued"
        assert (await client.post(url, json={**body, "fps": 5})).status_code == 409
        assert (await client.post(url, json={**body, "requestKey": "two"})).status_code == 409
        listing = (await client.get("/api/studio/jobs?kind=chat_render")).json()
        assert listing["total"] == 1 and listing["items"][0]["threadId"] == sid
        assert not ({"payload", "recipe", "token", "keys", "bindingId"} & set(job))
        actions = f"/api/studio/jobs/{job['id']}/actions"
        decision = {"requestKey": uuid4().hex, "action": "cancel", "revision": job["revision"]}
        assert (
            await client.post(actions, json={**decision, "action": "receipt"})
        ).status_code == 422
        assert (await client.post(actions, json=decision)).json()["state"] == "cancelled"
        assert (await client.post(actions, json=decision)).json()["state"] == "cancelled"
        assert (await client.post(url, json=body)).json()["state"] == "cancelled"
        body["requestKey"] = "two"
        job = (await client.post(url, json=body)).json()
        actions = f"/api/studio/jobs/{job['id']}/actions"
        # 第一个真实批次落库后打断调度，模拟重启。下一次在相同帧号制造可恢复故障。
        service = services.studio_chat.renders
        actual = service._batch
        reached = asyncio.Event()

        async def interrupt(identity: str, token: str, args: dict) -> dict | None:
            if args["keys"]:
                reached.set()
                await asyncio.Future()
            return await actual(identity, token, args)

        with patch.object(service, "_batch", side_effect=interrupt):
            media.start()
            await asyncio.wait_for(reached.wait(), 70)
            await media.close()
        assert (await _status(client, url, "rendering"))["completed"] == 6
        with patch.object(
            service, "_batch", side_effect=DomainError(504, "模拟中断")
        ) as interrupted:
            media.start()
            failed = await _status(client, url, "failed")
            assert len(interrupted.call_args.args[2]["keys"]) == 6
        assert failed["completed"] == 6
        decision = {"requestKey": uuid4().hex, "action": "resume", "revision": failed["revision"]}
        assert (await client.post(actions, json=decision)).json()["state"] == "queued"
        assert (await client.post(actions, json=decision)).json()["state"] == "queued"
        ready = await _status(client, url, "ready")
        assert ready["completed"] == ready["frames"] == 12
        assert (
            await client.post(
                actions, json={**decision, "requestKey": uuid4().hex, "action": "cancel"}
            )
        ).status_code == 409
        assert (await client.post(url, json=body)).json()["ref"] == ready["ref"]
        assert (await client.get("/api/studio/works?mode=chat")).json()["total"] == 0
        result = await save(client, sid, ready["ref"], PROJECT["title"])
        path = BASE + "/works/" + result["workId"] + "/versions/" + result["id"] + "/"
        html = (await client.get(path + "page")).content
        data = json.loads(html.split(DATA_OPEN, 1)[1].split(DATA_CLOSE, 1)[0])
        for role, item in [("video", data["movie"]), ("cover", data["views"][0])]:
            raw = b64decode(item["src"].split(",", 1)[1], validate=True)
            assert (await client.get(path + role)).content == raw
            assert (
                await client.get(base + "/candidates/" + ready["ref"] + "/media/" + role)
            ).content == raw
        assert (await client.post(url, json={**body, "requestKey": "stale"})).status_code == 409
        assert (
            await client.post(
                base + "/deliveries",
                json={"requestKey": "stale", "title": "旧版", "ref": ready["ref"], "revision": 1},
            )
        ).status_code == 409
        # 重新制作完全相同工程时其内容摘要可能不变，仍须切换到最新基准版本。
        repeated = await client.post(url, json={**body, "requestKey": "fresh", "revision": 1})
        assert repeated.status_code == 200, repeated.text
        fresh = await _status(client, url, "ready")
        assert fresh["ref"] == ready["ref"]
        candidates = (await client.get(base)).json()["candidates"]
        assert [c.get("baseRevision") for c in candidates if c["ref"] == fresh["ref"]] == [1]
        # 管理员取消默认模型后，历史进度与已交付的文件仍可由本人读取。
        defaults = (await client.get("/api/admin/models/configurations")).json()["defaults"]
        current = next(item for item in defaults if item["capability"] == "chat")
        cleared = await client.put(
            "/api/admin/models/defaults/chat",
            json={"configurationId": None, "revision": current["revision"]},
        )
        assert cleared.status_code == 200, cleared.text
        assert (await client.get(BASE + "/capabilities")).json() == {"enabled": False}
        assert (await client.get(url)).status_code == 200
        assert (await client.get(path + "page")).content == html
        await login_creator(client)
        assert (await client.get(url)).status_code == 404
        assert (await client.get("/api/studio/jobs?kind=chat_render")).json()["total"] == 0
        assert (await client.post(actions, json=decision)).status_code == 404
        assert (await client.get(path + "video")).status_code == 404


def test_checkpoint_cleanup_and_source_kinds(tmp_path: Path) -> None:
    """缺帧、坏帧回退到可信前缀。清理仅作用于该账号该任务的帧缓存。"""
    space = Workspace(tmp_path, "a" * 64)
    cache = cache_space(space, "a", "b" * 64)
    keys = [cache.store(bytes([i]), "png") for i in range(4)]
    (cache.directory / keys[1]).unlink()
    (cache.directory / keys[3]).write_bytes(b"bad")
    original = space.store(b"original", "png")
    assert cache.valid_prefix(keys) == 1
    assert not (cache.directory / keys[3]).exists()
    for i in (1, 3):
        assert cache.store(bytes([i]), "png") == keys[i]
    assert cache.valid_prefix(keys) == 4
    cache.discard_frames()
    assert space.read(original) == b"original"
    draft = space.put("draft", {"width": 96, "height": 80})
    parent = space.put(
        "image",
        {
            "action": "scene",
            "draftRef": draft,
            "png": original,
            "source": {**PROJECT["scene"], "camera": PROJECT["views"][0]["camera"]},
        },
    )
    scene = build_recipe(
        space, {"ref": parent, "kind": "scene", "sha256": original.split(".")[0]}, 2, 6
    )
    assert scene["timeline"]["frames"] == 12
    movie = space.store(b"clip", "mp4")
    ref = space.put(
        "video",
        {"parentRef": parent, "draftRef": draft, "mp4": movie, "timeline": scene["timeline"]},
    )
    retimed = build_recipe(
        space, {"ref": ref, "kind": "video", "sha256": movie.split(".")[0]}, 3, 8
    )
    assert retimed["timeline"]["tracks"][0]["keys"][-1][0] == 23
    assert retimed["parent"] == parent
