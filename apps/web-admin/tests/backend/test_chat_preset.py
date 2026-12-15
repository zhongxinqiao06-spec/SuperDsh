"""用同一绑定安装器检查对话创作实际发给 DSH 的内容，不启动模型或使用真实用户目录。"""

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.infrastructure.errors import DomainError
from app.modules.identity.entity.bo.models import Account
from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.service.binding_service import AgentBindingService, engine_tool
from app.modules.studio.service.chat_model_service import ChatModelService
from app.modules.studio.service.chat_tool_service import ChatToolService, load_chat_package
from toolkits.studio_chat.creation_guide import CREATOR, SKILL_GUIDES
from toolkits.studio_chat.program_guide import PROGRAM_ENTRY, PROGRAM_GUIDE

OWNER = "temporary-creator"
MANIFEST = Path(__file__).parents[2] / "backend/resources/extensions/builtin-studio-chat.json"


def _binding(*, modern: bool, program: bool = True) -> tuple[Binding, dict[str, dict[str, Any]]]:
    """模拟真正的资源存储，移除声明 key 并以账号下的 UUID 替换引用。"""
    package = load_chat_package(for_creation=modern)
    resources = package["resources"]
    assert isinstance(resources, list)
    tools = {t["id"]: t for t in json.loads(MANIFEST.read_bytes())["tools"]}
    ids = {
        r["key"]: str(uuid5(NAMESPACE_URL, f"{OWNER}:{package['id']}:{r['key']}"))
        for r in resources
    }
    if not program:
        ids.pop("studio_chat_program")
    rows = {}
    for item in resources:
        key = item.pop("key")
        if key not in ids:
            continue
        item.update(id=ids[key], version=1, resourceOwnerId=OWNER)
        if item["kind"] == "tool":
            item["descriptor"] = tools[key]
        for field in ("requiredToolIds", "skillIds", "toolIds"):
            if field in item:
                item[field] = [ids[value] for value in item[field] if value in ids]
        rows[key] = item
    return Binding("binding", OWNER, "session", 1, list(rows.values())), rows


def _service(binding: Binding) -> ChatToolService:
    operations = frozenset(
        str(t["logicalId"])
        for t in binding.snapshots
        if t["kind"] == "tool"
        and t["logicalId"] not in ("studio_chat_humanmake", "studio_chat_publish")
    )
    return ChatToolService(
        Mock(),
        Mock(),
        Mock(),
        AsyncMock(return_value="purpose"),
        AsyncMock(spec=ChatModelService),
        operations,
    )


@pytest.mark.parametrize(("modern", "program"), [(True, True), (False, True), (False, False)])
async def test_actual_installed_prompt_and_tool_mapping(modern: bool, program: bool) -> None:
    frozen, rows = _binding(modern=modern, program=program)
    owner = Account(OWNER, "creator", (), (), 1)
    service = _service(frozen)
    before = deepcopy(frozen)
    preset = await service.preset_for(owner, frozen)
    runtime, conversations = AsyncMock(), AsyncMock()
    conversations.get_session.return_value = {}
    await AgentBindingService(Mock(), conversations, lambda: runtime)._install(owner, preset)
    installed = runtime.install_preset.await_args.args[1]
    prompt = installed["prompt"]
    assert CREATOR in prompt and (PROGRAM_ENTRY in prompt) == program
    assert PROGRAM_GUIDE not in prompt and "Studio.terrain" not in prompt
    assert "结构预检尚未通过时" not in prompt
    assert set(re.findall("studio_chat_[a-z_]+", prompt)) == service.allowed_operations
    assert len(installed["toolIds"]) == (10 if program else 9)
    assert all(prompt.count(name) == 1 for name in installed["toolIds"])
    agent = next(row for row in preset.snapshots if row["kind"] == "agent")
    for field, kind in (("toolIds", "tool"), ("skillIds", "skill")):
        refs = agent[field]
        assert isinstance(refs, list)
        assert set(refs) == {r["id"] for r in preset.snapshots if r["kind"] == kind}
    marker = rows["studio_chat_program" if program else "studio_chat_draft"]
    assert isinstance(service.models, Mock)
    service.models.register_program.assert_called_once_with(
        OWNER, engine_tool(frozen.id, marker["id"]), service.models.check_configuration.return_value
    )
    assert frozen == before
    service.allowed_operations = None
    assert await service.preset_for(owner, frozen) is frozen


async def test_edited_resource_content_and_dependencies_survive_projection() -> None:
    frozen, rows = _binding(modern=False)
    rows["creator"]["instructions"] += "\n保留原作标题。"
    rows["creator"]["description"] = "管理端说明"
    rows["art-direct"]["instructions"] = "所有机位遵循统一镜头轴。"
    rows["intent-organize"]["name"] = "自定义技能名"
    rows["draw-edit"]["requiredToolIds"].append(rows["studio_chat_publish"]["id"])
    rows["build-world"]["requiredToolIds"] = []
    before = deepcopy(frozen)
    owner = Account(OWNER, "creator", (), (), 1)
    service = _service(frozen)
    preset = await service.preset_for(owner, frozen)
    active = {r["id"]: r for r in preset.snapshots}
    agent = active[rows["creator"]["id"]]
    assert agent["description"] == "管理端说明"
    assert CREATOR + "\n保留原作标题。" in str(agent["instructions"])
    assert active[rows["art-direct"]["id"]]["instructions"] == "所有机位遵循统一镜头轴。"
    intent = active[rows["intent-organize"]["id"]]
    assert (
        intent["name"] == "自定义技能名"
        and intent["instructions"] == SKILL_GUIDES["intent-organize"]
    )
    assert rows["draw-edit"]["id"] not in active and rows["build-world"]["id"] not in active
    assert frozen == before
    rows["intent-organize"]["id"] = "untrusted"
    with pytest.raises(DomainError, match="未获准"):
        await service.preset_for(owner, frozen)


async def test_program_only_does_not_inherit_structured_scene_budgets() -> None:
    frozen, _ = _binding(modern=True)
    service = _service(frozen)
    service.allowed_operations = frozenset({"studio_chat_draft", "studio_chat_program"})
    preset = await service.preset_for(Account(OWNER, "creator", (), (), 1), frozen)
    prompt = "\n".join(str(row.get("instructions", "")) for row in preset.snapshots)
    assert PROGRAM_ENTRY in prompt
    assert not any(key in prompt for key in ("40000面", "studio_chat_scene", "studio_chat_review"))
