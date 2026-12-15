"""对话创作无头浏览器测试服务。只允许合成账号、独立库及本机端口。"""

import asyncio
import os
import time
from pathlib import Path

import pytest
import uvicorn
from conftest import bootstrap, grant_studio_points
from fastapi import FastAPI
from httpx import AsyncClient
from studio_chat_live import live_settings  # noqa: F401
from studio_director_live import login_creator
from test_chat_creation import configure


@pytest.fixture
def platform_settings() -> dict[str, object]:
    return {
        "public_origin": "http://localhost:5186",
        "provider_allowed_origins": os.environ["STUDIO_ALLOWED_ORIGINS"],
    }


async def test_browser_service(
    live_settings: tuple[str, str, str],  # noqa: F811 - 通过 pytest 注入共享的模型配置
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    app, client = platform
    client.headers["Origin"] = "http://localhost:5186"
    client.base_url = "http://localhost:5186"
    await bootstrap(client)
    await configure(app, *live_settings)
    admin = client.headers["Authorization"]
    await login_creator(client)
    creator = await app.state.services.identity.authenticate(
        client.headers["Authorization"].removeprefix("Bearer ")
    )
    target = await app.state.services.studio_chat.models.check_configuration(creator)
    assert target.model_id == live_settings[1]
    client.headers["Authorization"] = admin
    await grant_studio_points(client, creator.user_id, 4000)
    out = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"])
    marker = out / "browser-finished"
    started = time.time_ns()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=18092, lifespan="off", access_log=False)
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(3600):
            while not marker.exists() or marker.stat().st_mtime_ns < started:
                if serving.done():
                    await serving
                    raise AssertionError("临时浏览器接口提前结束")
                await asyncio.sleep(1)
    finally:
        server.should_exit = True
        await serving
