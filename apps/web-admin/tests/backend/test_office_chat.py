"""P4 办公专属授权、可编辑文件及跨表联动回归。隔离 PostgreSQL，不调用真实模型。"""

from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

import pytest
from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient
from openpyxl import load_workbook
from pptx import Presentation
from test_chat_creation import MODEL_ID, configure_flash

from app.infrastructure.errors import DomainError
from app.modules.skills.service.office_chat_service import OFFICE_PACKAGE, TOOLS
from toolkits.office.editable import check_editable
from toolkits.office.formula_import import FormulaWorkbook
from toolkits.office.presentation import create_presentation
from toolkits.office.spreadsheet import create_workbook

BASE = "/api/office/chat"


async def test_office_domain(platform: tuple[FastAPI, AsyncClient]) -> None:
    app, client = platform
    actor = await bootstrap(client)
    services = app.state.services
    chat = services.office_chat
    assert (await client.get(BASE + "/capabilities")).json() == {"enabled": False}
    await configure_flash(app)
    account = await services.identity.authenticate(actor["accessToken"])
    target = await chat.models.check_configuration(account)
    purpose = target.purpose(OFFICE_PACKAGE)
    with patch.object(chat.previews, "command", return_value="test"):
        assert (await client.get(BASE + "/capabilities")).json()["modelId"] == MODEL_ID
        bad = await client.post(
            BASE + "/threads",
            json={
                "clientMessageId": "rejected",
                "text": "文档",
                "selections": {"model": "unapproved"},
            },
        )
        assert bad.status_code == 422
    ids = await services.resources.initialize_office_chat(account, chat.package)
    assert ids == await services.resources.initialize_office_chat(account, chat.package)
    bundle = await services.resources.published_bundle(account, ids["creator"])
    assert {x["implementation"]["toolId"] for x in bundle["tools"]} == TOOLS
    assert len(bundle["skills"]) == 2 and not bundle["knowledgeBases"]
    await services.resources.validate_product_binding(account, chat.package, bundle)
    await chat.policy(account, purpose, "", "create", bundle, {})
    for attempted, action, binding, params in [
        ("", "create", bundle, {}),
        ("", "rebind", {}, bundle),
        (purpose, "create", {}, {}),
        (purpose, "rebind", bundle, {}),
        (purpose, "message", bundle, {"runtimeOptions": {"x": "y"}}),
        (purpose + "changed", "create", bundle, {}),
    ]:
        with pytest.raises(DomainError):
            await chat.policy(account, attempted, "", action, binding, params)
    limited = replace(
        account, permissions=tuple(k for k in account.permissions if k != "files.write")
    )
    with pytest.raises(DomainError):
        await chat.policy(limited, purpose, "", "notice", bundle, {})


def test_book_and_chart_roundtrip() -> None:
    page = {
        "id": "entry",
        "kind": "story",
        "title": "码头",
        "body": ["候船的人向远处挥手。"],
        "art": {"setting": "coast", "motif": "house", "actor": {"pose": "reach"}},
    }
    plan = {
        "title": "清晨",
        "slides": [
            page,
            {
                "id": "chart",
                "kind": "chart",
                "title": "客流",
                "chart": {
                    "type": "bar",
                    "categories": ["甲", "乙"],
                    "series": [{"name": "人次", "values": [2, 5]}],
                },
            },
        ],
    }
    artifact = create_presentation(plan)
    details = check_editable(artifact.filename, artifact.content)
    assert details["charts"] == 1 and details["freeforms"] > 8
    slides = Presentation(BytesIO(artifact.content)).slides
    assert {"场景", "人物", "配景"} <= {shape.name for shape in slides[0].shapes}
    assert all(
        not shape.has_chart or tuple(shape.chart.series[0].values) == (2, 5)
        for shape in slides[1].shapes
    )
    page["art"] = {"actor": {"script": "unknown"}}
    with pytest.raises(DomainError):
        create_presentation(plan)


def test_linked_sums_are_live_and_bounded() -> None:
    rows = [["甲", 2], ["甲", 3], ["乙", 1]]
    source = {"columns": ["组", "值"], "rows": rows}
    plan = {
        "title": "分析",
        "sheets": [
            {"name": "源'表", "source": source},
            {
                "name": "汇总",
                "source": source,
                "operations": [
                    {
                        "type": "group",
                        "by": ["组"],
                        "aggregates": [{"as": "合计", "column": "值", "operation": "sum"}],
                    }
                ],
                "charts": [
                    {"title": "比较", "category": "组", "values": ["合计"], "type": "column"}
                ],
            },
        ],
    }
    artifact = create_workbook(plan, [], linked=True)
    assert check_editable(artifact.filename, artifact.content)["charts"] == 1
    book = load_workbook(BytesIO(artifact.content))
    assert book["汇总"]["B2"].value.startswith("=SUMIF(")
    book["源'表"]["B2"] = 10
    assert FormulaWorkbook(book).cell("汇总", "B2") == 13
    book.close()
    assert create_workbook(plan, []).structure["formulaCount"] == 0
    rows[0][0] = "甲*"
    assert create_workbook(plan, [], linked=True).structure["formulaCount"] == 0
