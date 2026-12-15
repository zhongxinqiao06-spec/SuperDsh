"""显式真实办公验收，使用一次性数据库及本机合成账号。仅确认本用例的原生文档写入。"""

import asyncio
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
from conftest import bootstrap, grant_studio_points
from fastapi import FastAPI
from httpx import AsyncClient
from studio_chat_live import live_settings, receipts  # noqa: F401
from test_chat_creation import configure

from app.modules.identity.entity.bo.models import Account

CASES = {
    "brief": (
        "docx",
        "为虚构的栖川零售写可编辑Word决策备忘录，题目《华东冷链改造决策》。需要作出推荐且说明何时反转。现状每月损耗24万元，A方案一次投入108万元、月运营增量2万元、损耗下降50%，B投入66万元、月运营增量1万元、损耗下降35%。不考虑折现。核算两方案月净节约、静态回收月数、24个月净收益、损耗降幅只兑现七成的敏感性。比较表放前面，附分阶段试点、负责人、时间、量化停止与扩围条件。三至四节，约550字，阅读清晰。所有信息已给出，不需附件，不要问问题，直接调用办公工具申请生成。",
    ),
    "analysis": (
        "xlsx",
        "请生成可下载可编辑的Excel经营分析工作簿，题目《北辰区域经营复盘》。用下列模拟数据作为内联表，列为季度、区域、收入、成本、目标，金额单位万元。数据为 Q1东区120,82,130；Q1西区90,63,100；Q1南区88,70,80；Q2东区142,94,135；Q2西区101,74,105；Q2南区86,64,90；Q3东区137,96,150；Q3西区123,80,115；Q3南区95,65,95；Q4东区156,105,160；Q4西区149,99,130；Q4南区114,83,110。至少3张工作表。原始明细表通过公式列计算毛利和目标差额；按区域汇总收入成本目标，含原生柱状图；按季度汇总并用原生折线图比较收入与目标。用分组运算从明细表派生，不能把计算结果写成常数。输入已经完整，请直接调用工具提交计划。",
    ),
    "prince": (
        "pptx",
        "给初中生做一份可编辑的《小王子》阅读分享PPT，像一本在星空中展开的精致绘本。必须有清楚可见的金发男孩、绿色外套和金色围巾，人物在不同场景保持同一造型，动作和配景随叙事变化。请用原生人物插画 story 页制作6页，每页独立叙事、短标题、1至2行有洞察的中文正文，备注里写一段引导讲解。讲小星球、照料玫瑰、旅行、狐狸、告别与责任，结尾留一个可以讨论的问题。不要照抄原文，人物和文字都可编辑。无需外部图片或附件，直接调用工具提交计划。",
    ),
}


@pytest.fixture
def platform_settings() -> dict[str, object]:
    return {
        "provider_allowed_origins": os.environ["STUDIO_ALLOWED_ORIGINS"],
        "public_origin": "http://localhost:5186",
    }


async def execute(
    app: FastAPI, client: AsyncClient, account: Account, key: str, folder: Path
) -> None:
    """限定为该合成会话、当前准备中的文档工具及单次确认。"""
    services = app.state.services
    kind, prompt = CASES[key]
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    (folder / "prompt.txt").write_text(prompt, "utf-8")
    response = await client.post(
        "/api/office/chat/threads", json={"text": prompt, "clientMessageId": uuid4().hex}
    )
    assert response.status_code == 200, response.text[:250]
    sid = response.json()["session"]["id"]
    base = f"/api/sessions/{sid}"
    (folder / "session.txt").write_text(sid, "utf-8")
    print(key, "已提交", flush=True)
    answered = set()
    previous = ""
    async with asyncio.timeout(600):
        while True:
            await asyncio.sleep(2)
            snap = (await client.get(base + "/snapshot")).json()
            rows = await receipts(app, sid)
            state = snap["session"]["status"]
            notices = [
                n
                for n in snap.get("notices", [])
                if n.get("status", "open") == "open" and n["id"] not in answered
            ]
            progress = str((state, [r["state"] for r in rows], len(notices)))
            if progress != previous:
                print(key, progress, flush=True)
                previous = progress
            if notices:
                binding = await services.agent_execution.binding.frozen(account, sid)
                allowed = next(
                    t["id"]
                    for t in binding.snapshots
                    if t.get("logicalId")
                    == {
                        "pptx": "presentation_report",
                        "docx": "document_report",
                        "xlsx": "spreadsheet_report",
                    }[kind]
                )
                for notice in notices:
                    print(
                        "待确认",
                        notice.get("interactionKind"),
                        [(a.get("id"), a.get("label")) for a in notice.get("actions", [])],
                        flush=True,
                    )
                    assert rows and rows[-1]["tool_id"] == allowed, "仅允许确认本用例的办公文件"
                    assert rows[-1]["state"] == "waiting-user", rows[-1]["state"]
                    action = next(
                        a
                        for a in notice["actions"]
                        if (a.get("actionId") or a.get("id")) == "submit"
                    )
                    (q,) = action["input"]["uiSchema"]["questions"]
                    assert q["intent"]["kind"] == "plan-review" and q["id"].startswith("call_")
                    plan = (await client.get(base + "/plans/" + q["id"])).json()["plan"]
                    assert (
                        plan["sessionId"] == sid
                        and plan["state"] == "prepared"
                        and plan["id"] == q["id"]
                    )
                    assert {"pptx": "slides", "xlsx": "sheets", "docx": "sections"}[kind] in plan[
                        "document"
                    ], list(plan["document"])
                    (folder / "approved.json").write_text(
                        json.dumps(plan["document"], ensure_ascii=False, indent=2), "utf-8"
                    )
                    decision = await client.post(
                        base + "/runtime/notices/" + notice["id"] + "/respond",
                        json={
                            "actionId": "submit",
                            "input": {
                                "answers": {
                                    q["id"]: {"optionIds": [q["intent"]["approveOptionId"]]}
                                }
                            },
                        },
                    )
                    assert decision.status_code == 200, decision.text[:200]
                    answered.add(notice["id"])
            if state == "error" or state == "idle" and snap["timeline"]["items"]:
                break
    items = (await services.evidence.listing(account, sid))["items"]
    if not items:
        print("收据", [(r["state"], list((r["result"] or {}).keys())) for r in rows], flush=True)
        for item in snap["timeline"]["items"][-6:]:
            print(item.get("type"), str(item.get("content", ""))[:350], flush=True)
    assert items and state != "error"
    result = items[-1]
    artifact, path = await services.evidence.resolve_artifact(account, result["id"])
    assert path.suffix == "." + kind
    purpose = (await services.conversations.own(account, sid)).source["purpose"]
    selected = await services.office_chat.models.require_current(account, sid, purpose=purpose)
    target = await services.office_chat.models.check_configuration(account, purpose=purpose)
    metadata = artifact.metadata_json
    folder.joinpath("result." + kind).write_bytes(path.read_bytes())
    for preview in [path.parent / "preview.pdf", *(path.parent / "pages").glob("*.png")]:
        (folder / preview.name).write_bytes(preview.read_bytes())
    (folder / "checks.json").write_text(
        json.dumps(
            {
                "quality": metadata["renderedQuality"],
                "editable": metadata.get("editable"),
                "model": target.model_id,
                "selection": selected,
                "actions": [r["state"] for r in rows],
                "sha256": artifact.sha256,
                "plan": metadata.get("plan"),
                "deliverable": metadata.get("deliverable"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        "utf-8",
    )
    print(key, "已登记", metadata.get("deliverable"), flush=True)
    assert metadata["deliverable"]
    assert metadata["editable"]["reopened"]


async def test_office_live(
    live_settings: tuple[str, str, str],  # noqa: F811
    platform: tuple[FastAPI, AsyncClient],
) -> None:
    app, client = platform
    client.headers["Origin"] = "http://localhost:5186"
    client.base_url = "http://localhost:5186"
    admin = await bootstrap(client)
    await configure(app, *live_settings)
    await grant_studio_points(client, str(admin["userId"]), 4000)
    services = app.state.services
    account = await services.identity.authenticate(str(admin["accessToken"]))
    resp = await client.get("/api/office/chat/capabilities")
    assert resp.status_code == 200, resp.text[:240]
    assert resp.json()["modelId"] == live_settings[1]
    print("产品授权", resp.json(), flush=True)
    await services.runtime.prepare(account.user_id)
    async with asyncio.timeout(100):
        while (await services.runtime.view(account.user_id))["status"] != "running":  # noqa: ASYNC110
            await asyncio.sleep(1)
    out = Path(os.environ["WEB_ADMIN_VALIDATION_DIR"])
    for key in os.getenv("OFFICE_CASES", "brief,analysis,prince").split(","):
        await execute(app, client, account, key, out / key)
    if os.getenv("OFFICE_BROWSER"):
        started = time.time_ns()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=18092, lifespan="off", access_log=False)
        )
        serving = asyncio.create_task(server.serve())
        try:
            marker = out / "office-finished"
            async with asyncio.timeout(2400):
                while not marker.is_file() or marker.stat().st_mtime_ns < started:  # noqa: ASYNC110
                    await asyncio.sleep(1)
        finally:
            server.should_exit = True
            await serving
