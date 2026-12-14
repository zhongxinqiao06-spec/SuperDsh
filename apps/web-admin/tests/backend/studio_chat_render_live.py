"""用已验收 Flash 工程重放 P3。临时账号与独立库，不读取开发账号，不再调用模型。"""

import asyncio
import json
import os
import time
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
import uvicorn
from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient
from studio_director_live import login_creator
from test_chat_creation import BASE, chat_enabled, configure  # noqa: F401


@pytest.fixture
def platform_settings() -> dict[str, object]:
    return {"public_origin": "http://localhost:5186"}


async def seed(app: FastAPI, client: AsyncClient, project: dict) -> tuple[str, dict]:
    """将原稿中的每个真实机位交给正式的 DSH 工具重建，保留独立复核。"""
    services = app.state.services
    account = await services.identity.authenticate(
        client.headers["Authorization"].removeprefix("Bearer ")
    )
    thread = await client.post(BASE + "/threads", json={"requestKey": uuid4().hex})
    assert thread.status_code == 200, thread.text
    data = thread.json()
    sid = data["sessionId"]
    frozen = await services.resources.bind(account, sid, data["agentDefinitionId"], 1)
    await services.conversations.attach_binding(account, sid, {"bindingId": frozen.id})

    async def call(name: str, **args: object) -> dict:
        tool = next(t for t in frozen.snapshots if t.get("logicalId") == "studio_chat_" + name)
        raw = await services.agent_execution.tools.invoke(
            account, frozen, tool, uuid4().hex, args, {}
        )
        return raw["structuredContent"]

    # 交付工程显式保存可选字段的空值；工具输入按原契约省略未设置字段。
    scene = json.loads(
        json.dumps(project["scene"]),
        object_hook=lambda row: {k: v for k, v in row.items() if v is not None},
    )
    draft = await call(
        "draft",
        title=project["title"],
        brief=project["title"],
        width=scene["width"],
        height=scene["height"],
    )
    views = []
    by_camera = []
    for row in project["views"]:
        spec = {**scene, "camera": row["camera"]}
        world = await call("scene", action="build", draftRef=draft["draftRef"], spec=spec)
        views.append({"name": row["name"], "ref": world["ref"]})
        by_camera.append((row["camera"], world))
    args: dict = {"title": project["title"], "views": views, "action": "interaction"}
    if "movie" in project:
        movie = project["movie"]
        parent = next((w for camera, w in by_camera if camera == movie["camera"]), None)
        if not parent:
            parent = await call(
                "scene",
                action="build",
                draftRef=draft["draftRef"],
                spec={**scene, "camera": movie["camera"]},
            )
        video = await call(
            "video", ref=parent["ref"], sha256=parent["sha256"], timeline=movie["timeline"]
        )
        args["movieRef"] = video["ref"]
    walk = await call("interaction", **args)
    review = await call("review", ref=walk["ref"])
    assert review["passed"], review.get("issues")
    return sid, walk


async def submit(client: AsyncClient, sid: str, ref: str, seconds: int = 6, fps: int = 12) -> dict:
    url = f"{BASE}/threads/{sid}/renders"
    body = {
        "requestKey": uuid4().hex,
        "ref": ref,
        "revision": 0,
        "seconds": seconds,
        "fps": fps,
        "confirmed": True,
    }
    job = await client.post(url, json=body)
    assert job.status_code == 200, job.text
    assert (await client.post(url, json=body)).json()["id"] == job.json()["id"]
    return job.json()


async def save(client: AsyncClient, sid: str, ref: str, title: str) -> dict:
    url = f"{BASE}/threads/{sid}/deliveries"
    plan = await client.post(
        url, json={"requestKey": uuid4().hex, "ref": ref, "title": title, "revision": 0}
    )
    assert plan.status_code == 200, plan.text
    order = plan.json()
    saved = await client.post(
        url + "/" + order["id"] + "/confirm", json={"planHash": order["planHash"]}
    )
    assert saved.status_code == 200, saved.text
    return saved.json()


async def test_render_browser(chat_enabled: None, platform: tuple[FastAPI, AsyncClient]) -> None:  # noqa: F811
    app, client = platform
    client.headers["Origin"] = "http://localhost:5186"
    client.base_url = "http://localhost:5186"
    await bootstrap(client)
    await configure(app, "https://example.com/v1", "test-flash", "unused-synthetic")
    await login_creator(client)
    out = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"])
    root = Path(os.environ["STUDIO_CHAT_PROJECTS"])
    marker = out / "browser-finished"
    started = time.time_ns()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=18092, lifespan="off", access_log=False)
    )
    serving = asyncio.create_task(server.serve())
    try:
        with patch.object(
            app.state.services.studio_chat.models, "require_current", return_value="selected"
        ):
            jobs = {}
            for name in ("tide", "summit"):
                project = json.loads((root / name / "interaction.json").read_text("utf-8"))
                sid, walk = await seed(app, client, project)
                job = await submit(client, sid, walk["ref"])
                jobs[name] = {
                    "sid": sid,
                    "job": job["id"],
                    "title": project["title"],
                    "original": walk["ref"],
                }
                (out / "runs.json").write_text(json.dumps(jobs, ensure_ascii=False), "utf-8")
                print(name, "submitted", flush=True)
            for name, row in jobs.items():
                url = BASE + "/threads/" + row["sid"]
                last = None
                async with asyncio.timeout(1600):
                    while True:
                        data = (await client.get(url + "/renders")).json()["items"]
                        status = next(s for s in data if s["id"] == row["job"])
                        if last != status["completed"]:
                            print(name, status["state"], status["completed"], flush=True)
                            last = status["completed"]
                        assert status["state"] not in {"failed", "cancelled"}, status
                        if status["state"] == "ready":
                            break
                        await asyncio.sleep(2)
                item = await save(client, row["sid"], status["ref"], row["title"])
                folder = out / name
                folder.mkdir(exist_ok=True)
                files = {}
                for role, filename in {
                    "interaction": "interaction.zip",
                    "source": "interaction.json",
                    "video": "tour.mp4",
                    "viewer": "viewer.html",
                    "page": "index.html",
                    "cover": "cover.png",
                }.items():
                    response = await client.get(
                        f"{BASE}/works/{item['workId']}/versions/{item['id']}/{role}"
                    )
                    assert response.status_code == 200, (
                        role,
                        response.status_code,
                        response.text[:80],
                    )
                    (folder / filename).write_bytes(response.content)
                    files[filename] = sha256(response.content).hexdigest()
                original = json.loads((root / name / "interaction.json").read_text("utf-8"))
                final = json.loads((folder / "interaction.json").read_text("utf-8"))
                assert original["scene"] == final["scene"] and original["views"] == final["views"]
                row.update(
                    {
                        "work": item["workId"],
                        "version": item["id"],
                        "files": files,
                        "result": status,
                    }
                )
                (out / "runs.json").write_text(
                    json.dumps(jobs, ensure_ascii=False, indent=2), "utf-8"
                )
                print(name, "saved", flush=True)
            async with asyncio.timeout(3600):
                while not marker.exists() or marker.stat().st_mtime_ns < started:
                    if serving.done():
                        await serving
                        raise AssertionError("临时浏览器接口已退出")
                    await asyncio.sleep(1)
    finally:
        server.should_exit = True
        await serving
