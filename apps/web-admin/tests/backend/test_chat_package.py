"""验证对话创作资源从静态声明到 DSH 会话绑定的全过程，进程边界使用隔离替身。"""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from conftest import bootstrap
from fastapi import FastAPI
from httpx import AsyncClient

from app.infrastructure.errors import DomainError
from app.infrastructure.schema_validation import JsonSchemaValidator
from app.modules.agents.entity.vo.agent_vo import AgentInput
from app.modules.agents.service.readiness import check_readiness
from app.modules.conversations.entity.vo.conversation_dto import CreateSessionInput
from app.modules.extensions.service.validation import manifest_definition
from app.modules.identity.entity.bo.product_roles import CREATOR_GRANTS, OFFICE_USER_GRANTS
from app.modules.skills.entity.vo.management import SkillInput
from app.modules.skills.service.binding_service import engine_tool, parameters
from app.modules.studio.service.chat_model_service import ChatModelService
from app.modules.studio.service.chat_tool_service import load_chat_package, register_chat_tools
from app.workers.processes import ProcessWorkers
from toolkits.studio_chat.candidate import _patch_scene
from toolkits.studio_chat.humanmake_design import HumanDesign
from toolkits.studio_chat.humanmake_pose import Pose, SidePose

RESOURCES = Path(__file__).resolve().parents[2] / "backend/resources"
ACTIVE_SKILLS = {
    "intent-organize",
    "inspect-media",
    "art-direct",
    "draw-edit",
    "verify-revise",
    "build-world",
    "direct-motion",
    "light-effects",
    "ship-interactive",
}


def test_chat_tool_guides_survive_engine_parameter_projection() -> None:
    """DSH 保留字段说明，完整枚举和嵌套 Schema 由服务端复核。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    for tool in manifest["tools"]:
        schema = tool["inputSchema"]
        projected = parameters(schema)
        for key, field in schema["properties"].items():
            entry = projected[key]
            assert isinstance(entry, dict)
            assert entry["description"] != key
            assert bool(entry.get("required")) == (key in schema["required"])
            if field["type"] in {"array", "object", "integer"}:
                assert entry["type"] == "json"
            for option in field.get("enum", []):
                assert option in entry["description"]


def test_chat_package_matches_manifest_and_management_contracts() -> None:
    """生产加载器负责注入版本，资源还必须能通过后台编辑使用的严格输入合同。"""
    raw = json.loads((RESOURCES / "studio-chat-package.json").read_text("utf-8"))
    manifest = manifest_definition(
        json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    )
    assert raw["id"] == "studio-chat-creation"
    assert manifest["version"] == "1.19.0"
    instructions = {r["key"]: r.get("instructions", "") for r in raw["resources"]}
    assert "先冻结主体设计" in instructions["build-world"]
    assert "以换色代替重建" in instructions["verify-revise"]
    assert "先验主体，后布景" in instructions["creator"]
    assert "独立提取必要角色" in instructions["build-world"]
    assert "insertPose" in instructions["build-world"]
    assert "累计节长" in instructions["build-world"]
    assert "空间锚点" in instructions["build-world"]
    assert "粗模" in instructions["verify-revise"]
    assert "lineage" in instructions["verify-revise"]
    assert "先审设计，再审真实网格" in instructions["verify-revise"]
    assert "结构预检尚未通过时" in instructions["creator"]
    assert all(
        "version" not in row["implementation"] for row in raw["resources"] if row["kind"] == "tool"
    )
    descriptors = manifest["tools"]
    assert isinstance(descriptors, list)
    tools = {row["id"]: row for row in descriptors}
    assert len(tools) == 11
    assert tools["studio_chat_humanmake"]["mode"] == "draft"
    assert (
        tools["studio_chat_humanmake"]["permissions"] == tools["studio_chat_scene"]["permissions"]
    )
    assert tools["studio_chat_interaction"]["mode"] == "draft"
    assert "application/zip" in tools["studio_chat_publish"]["artifactTypes"]
    assert all(set(row["permissions"]) <= set(CREATOR_GRANTS) for row in descriptors)
    assert tools["studio_chat_publish"]["supportsPreparation"] is True
    assert {key for key, row in tools.items() if row["mode"] == "action"} == {"studio_chat_publish"}

    rows = load_chat_package()["resources"]
    assert isinstance(rows, list)
    assert len(rows) == len({row["key"] for row in rows}) == 21
    assert {row["key"] for row in rows if row["kind"] == "tool"} == set(tools)
    assert {row["key"] for row in rows if row["kind"] == "skill"} == ACTIVE_SKILLS
    for row in rows:
        key = row["key"]
        assert row["product"] == "entertainment"
        assert row["enabled"] is True
        if row["kind"] == "tool":
            assert row["logicalId"] == key
            assert row["implementation"] == {
                "sourceId": manifest["id"],
                "toolId": key,
                "version": manifest["version"],
            }
        elif row["kind"] == "skill":
            skip = {"key", "kind", "logicalId", "published"}
            skill = SkillInput.model_validate({k: v for k, v in row.items() if k not in skip})
            assert set(skill.requiredToolIds) <= tools.keys()
            assert (skill.program is not None) is (key == "verify-revise")
            if skill.program:
                assert [stage.operation for stage in skill.program.stages] == [
                    "inspect",
                    "prepare",
                    "execute",
                    "review",
                ]
                assert [stage.toolIds for stage in skill.program.stages] == [
                    ["studio_chat_review"],
                    ["studio_chat_publish"],
                    ["studio_chat_publish"],
                    [],
                ]
                assert "artifact" in skill.program.stages[-1].checks
        else:
            assert row["kind"] == "agent" and key == "creator"
            agent = AgentInput.model_validate(
                {k: v for k, v in row.items() if k not in {"key", "kind", "enabled"}}
            )
            assert agent.published and agent.skillPolicy and agent.skillPolicy.mode == "auto"
            assert set(agent.skillIds) == ACTIVE_SKILLS
            assert set(agent.toolIds) == tools.keys()


def test_chat_humanmake_is_scoped_to_design_and_draft() -> None:
    """仅人物主体走专用草稿工具，模型收到关节边界，嵌套数据仍需通过后端逐字段验证。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    tool_id = "studio_chat_humanmake"
    schema = next(row["inputSchema"] for row in manifest["tools"] if row["id"] == tool_id)
    assert set(schema["properties"]) == set(schema["required"]) == {"draftRef", "design"}
    projection = parameters(schema)["design"]
    assert isinstance(projection, dict) and projection["type"] == "json"
    design = schema["properties"]["design"]["properties"]
    description = projection["description"]
    assert isinstance(description, str)
    assert all(key in description for key in design)
    sides = design["pose"]["properties"]
    assert sides["left"] == sides["right"]
    assert all(key in description for key in (*sides, *sides["left"]["properties"]))
    for section, contract in (
        (design, HumanDesign),
        (sides, Pose),
        (sides["left"]["properties"], SidePose),
    ):
        fields = contract.model_json_schema()["properties"]
        assert fields.keys() == section.keys()
        for key, model in fields.items():
            if "enum" in model:
                assert set(section[key]["enum"]) == set(model["enum"])
            if model.get("type") == "number":
                assert all(
                    section[key][attr] == model[attr] for attr in ("type", "minimum", "maximum")
                )
    rows = load_chat_package()["resources"]
    assert isinstance(rows, list)
    items = {row["key"]: row for row in rows}
    assert {tool_id, "studio_chat_scene"} <= set(items["build-world"]["requiredToolIds"])
    for key in ("creator", "intent-organize", "build-world"):
        assert tool_id in items[key]["instructions"]
    validator = JsonSchemaValidator()
    args: dict[str, object] = {"draftRef": "draft_" + "a" * 64, "design": {}}
    validator.validate_tool_arguments(args, schema)
    valid = {
        "stature": 175,
        "goal": "gesture",
        "view": "threeQuarter",
        "outfit": "sport",
        "hair": "swept",
        "skin": "#cA926b",
        "top": "#007744",
        "build": 1.12,
        "pose": {"turn": -65, "left": {"raiseSide": 120, "elbow": 34}, "right": {"knee": 15}},
    }
    validator.validate_tool_arguments({**args, "design": valid}, schema)
    HumanDesign.model_validate(valid)
    # 扩展清单禁止正则，颜色长度在扩展层限制，十六进制语义由执行契约核验。
    with pytest.raises(ValueError):
        HumanDesign.model_validate({"hairColor": "#gggggg"})
    for section in (sides, sides["left"]["properties"]):
        for key, rule in section.items():
            if rule["type"] != "number":
                continue
            for bound, delta in (("minimum", -1), ("maximum", 1)):
                for offset in (0, delta):
                    change: dict[str, object] = {key: rule[bound] + offset}
                    if section is not sides:
                        change = {"right": change}
                    payload = {**args, "design": {"pose": change}}
                    if offset == 0:
                        validator.validate_tool_arguments(payload, schema)
                    else:
                        with pytest.raises(DomainError):
                            validator.validate_tool_arguments(payload, schema)
    invalid: list[dict[str, object]] = [
        {"design": valid},
        {"draftRef": args["draftRef"]},
        {**args, "phase": "execute"},
        {**args, "design": {"spec": {}}},
        {**args, "design": {"meshPath": "x"}},
        {**args, "design": {"pose": {"left": {"joint": "override"}}}},
        {**args, "design": {"goal": "other"}},
        {**args, "design": {"stature": 206}},
        {**args, "design": {"build": 0.84}},
        {**args, "design": {"skin": "#000"}},
        {**args, "design": {"background": "#ffffff\n"}},
        {**args, "design": {"view": "firstPerson"}},
        {**args, "design": {"pose": {"bend": True}}},
    ]
    for raw in invalid:
        with pytest.raises(DomainError) as rejected:
            validator.validate_tool_arguments(raw, schema)
        assert rejected.value.code == "tool_arguments_invalid"


def test_chat_scene_video_and_interaction_input_contracts() -> None:
    """扩展边界能传递真实三维、时间轨与多机位参数，拒绝额外脚本及失配动作。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    schemas = {row["id"]: row["inputSchema"] for row in manifest["tools"]}
    validator = JsonSchemaValidator()
    surface = {"kind": "label", "text": "入口", "color": "#23faee", "repeat": [1, 2]}
    item = {"id": "display", "mesh": "curve", "material": "metal", "position": [0, 0, 0]}
    scene = {
        "width": 320,
        "height": 180,
        "camera": {"eye": [0, 1, 6], "target": [0, 0, 0]},
        "materials": [{"id": "metal", "color": "#183345", "surface": surface}],
        "meshes": [
            {
                "id": "curve",
                "type": "loft",
                "sections": [[0, 0, 0, 1, 1], [0, 1, 0, 0.5, 0.5]],
                "steps": 4,
            },
            {
                "id": "path",
                "type": "tube",
                "path": [[0, 0, 0], [1, 0, 0]],
                "radius": 0.2,
                "segments": 6,
            },
        ],
        "arrays": [{**item, "count": 2, "step": [1, 0, 0]}],
        "time": 1.2,
        "effects": {
            "water": {"level": 0, "bounds": [-3, -3, 3, 3]},
            "fog": {"color": "#87afff", "density": 0.3},
            "pointLights": [{"color": "#224aff", "position": [1, 0, 0], "radius": 3}],
            "particles": [
                {"center": [0, 0, 0], "size": [2, 2, 2], "count": 24, "color": "#34ffaa"}
            ],
            "hologram": ["metal"],
            "bloom": 0.1,
        },
    }
    build: dict[str, object] = {"action": "build", "draftRef": "draft_" + "a" * 64, "spec": scene}
    first, second = "image_" + "a" * 64, "image_" + "b" * 64
    track = {
        "target": "camera",
        "property": "eye",
        "easing": "spline",
        "keys": [[0, 1, 1, 6], [9, 1, 2, 6]],
    }
    timeline = {"width": 320, "height": 180, "fps": 10, "frames": 10, "tracks": [track]}
    video: dict[str, object] = {"ref": first, "sha256": "a" * 64, "timeline": timeline}
    interaction: dict[str, object] = {
        "action": "interaction",
        "title": "展览",
        "views": [
            {"name": "入口", "ref": first},
            {"name": "侧面", "ref": second},
        ],
        "movieRef": "video_" + "c" * 64,
    }
    for name, arguments in (("scene", build), ("video", video), ("interaction", interaction)):
        validator.validate_tool_arguments(arguments, schemas["studio_chat_" + name])
    invalid: list[tuple[str, dict[str, object]]] = [
        ("scene", {**build, "spec": {**scene, "effects": {"water": {"level": 1, "wave": 2}}}}),
        ("scene", {**build, "spec": {**scene, "meshes": [{"id": "curve", "type": "loft"}]}}),
        (
            "video",
            {**video, "timeline": {**timeline, "tracks": [{**track, "target": "object:display"}]}},
        ),
        ("interaction", {**interaction, "script": "untrusted"}),
        ("interaction", {**interaction, "movieRef": "bad"}),
        ("interaction", {**interaction, "views": []}),
    ]
    for name, arguments in invalid:
        with pytest.raises(DomainError) as rejected:
            validator.validate_tool_arguments(arguments, schemas["studio_chat_" + name])
        assert rejected.value.code == "tool_arguments_invalid"


def test_chat_motion_parameters_and_free_roam_survive_official_projection() -> None:
    """从正式声明读取工具和技能。DSH 只透传顶层说明，嵌套参数须同时保留服务端约束。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    schemas = {row["id"]: row["inputSchema"] for row in manifest["tools"]}
    scene, video, interaction = (
        schemas[f"studio_chat_{key}"] for key in ("scene", "video", "interaction")
    )
    for schema, key, required in (
        (
            scene,
            "spec",
            (
                "motions",
                "wave",
                "rigid",
                "radial",
                "gradient",
                "grid",
                "opacity",
                "roundStart",
                "roundEnd",
            ),
        ),
        (scene, "changes", ("mesh:", "thickness", "sections", "profile", "path", "twist")),
        (video, "timeline", ("useMotions", "tracks")),
        (interaction, "views", ("自由漫游", "初始机位")),
    ):
        projected = parameters(schema)[key]
        assert isinstance(projected, dict) and projected["type"] == "json"
        assert all(name in projected["description"] for name in required)
    assert set(interaction["properties"]) == {"action", "title", "views", "movieRef"}
    rows = load_chat_package()["resources"]
    assert isinstance(rows, list)
    skills = {row["key"]: row for row in rows if row["kind"] == "skill"}
    assert "studio_chat_scene" in skills["direct-motion"]["requiredToolIds"]
    for key, fields in (
        ("direct-motion", ("wave", "rigid", "followers", "anchor", "useMotions", "travel")),
        ("build-world", ("mesh:ID", "grid", "roundStart", "roundEnd", "thickness")),
        ("light-effects", ("gradient", "radial", "opacity", "散射")),
        ("ship-interactive", ("自由漫游", "hasRoam", "triangles", "四层")),
    ):
        assert all(field in skills[key]["instructions"] for field in fields)


def test_chat_surface_and_mesh_patch_schema_match_declared_fields() -> None:
    """曲面与放样各自约束采样范围，局部修改不能向其他类型注入新字段。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    schema = next(t["inputSchema"] for t in manifest["tools"] if t["id"] == "studio_chat_scene")
    validator = JsonSchemaValidator()
    grid = [[[x, y, x * y * 0.1] for x in range(3)] for y in range(4)]
    panel = {"id": "panel", "type": "patch", "grid": grid, "steps": 24, "thickness": 0.01}
    loft = {
        "id": "shell",
        "type": "loft",
        "roundStart": True,
        "roundEnd": False,
        "sections": [[0, 0, 0, 1, 1], [1, 0, 0, 1, 1]],
        "steps": 12,
    }
    coat = {"id": "coat", "color": "#334455", "opacity": 0.05}
    scene: dict[str, object] = {
        "width": 128,
        "height": 80,
        "camera": {"eye": [0, 0, 8], "target": [0, 0, 0]},
        "materials": [coat],
        "meshes": [panel, loft],
        "objects": [{"id": "item", "mesh": "panel", "material": "coat", "position": [0, 0, 0]}],
    }
    build = {"action": "build", "draftRef": "draft_" + "b" * 64, "spec": scene}
    validator.validate_tool_arguments(build, schema)
    for bad in (
        {**panel, "steps": 2},
        {**panel, "steps": 25},
        {**panel, "thickness": -1},
        {**panel, "grid": [grid[0], grid[1], grid[2] + [[0, 0, 1]]]},
        {**panel, "roundStart": True},
        {**loft, "steps": 13},
        {**loft, "roundEnd": 1},
        {"id": "panel", "type": "patch"},
    ):
        with pytest.raises(DomainError):
            validator.validate_tool_arguments({**build, "spec": {**scene, "meshes": [bad]}}, schema)

    def patch(target: str, values: dict[str, object]) -> dict[str, object]:
        return {
            "action": "patch",
            "ref": "image_" + "a" * 64,
            "sha256": "a" * 64,
            "changes": [{"target": target, "set": values}],
        }

    validator.validate_tool_arguments(patch("material:coat", {"opacity": 0.38}), schema)
    band = {"kind": "band", "color": "#D95555", "span": [0.4, 0.6]}
    for surface, allowed in [
        (band, True),
        ({"kind": "band", "color": "#334455"}, False),
        ({**band, "span": [-1, 1]}, False),
        ({**band, "kind": "grid"}, False),
    ]:
        with_band = {**scene, "materials": [{**coat, "surface": surface}]}
        for args in ({**build, "spec": with_band}, patch("material:coat", {"surface": surface})):
            if allowed:
                validator.validate_tool_arguments(args, schema)
            else:
                with pytest.raises(DomainError):
                    validator.validate_tool_arguments(args, schema)
    validator.validate_tool_arguments(patch("mesh:panel", {"grid": grid, "thickness": 0.2}), schema)
    validator.validate_tool_arguments(patch("mesh:shell", {"roundEnd": True, "twist": 85}), schema)
    for invalid in (
        patch("material:coat", {"opacity": 0.049}),
        patch("material:coat", {"opacity": 1.1}),
        patch("mesh:panel", {"steps": 18}),
        patch("mesh:panel", {"grid": grid, "opacity": 0.6}),
        patch("object:item", {"position": [0, 0, 1], "grid": grid}),
        patch("mesh:", {"roundStart": True}),
        patch("mesh:panel", {"grid": grid[:2]}),
        patch("camera", {"twist": 15}),
    ):
        with pytest.raises(DomainError):
            validator.validate_tool_arguments(invalid, schema)
    # 扩展 Schema 禁止任意正则，动态 ID 与共享依赖在工具边界按真实工程校验。
    for target, properties, locked in (
        ("object:item", {"grid": grid}, set()),
        ("mesh:panel", {"opacity": 0.6}, set()),
        ("mesh:panel", {"thickness": 0.1}, {"item"}),
    ):
        with pytest.raises(ValueError):
            _patch_scene(scene, [{"target": target, "set": properties}], locked)


def test_chat_motion_schema_accepts_only_declared_variants() -> None:
    """保留旧版镜头和静帧输入，只对明确声明场景动作的短片放行空轨道。"""
    manifest = json.loads((RESOURCES / "extensions/builtin-studio-chat.json").read_text("utf-8"))
    schemas = {row["id"]: row["inputSchema"] for row in manifest["tools"]}
    validator = JsonSchemaValidator()
    scene, video = schemas["studio_chat_scene"], schemas["studio_chat_video"]
    ids = ["base", "detail", "other"]
    wave = {
        "type": "wave",
        "objects": ["base"],
        "period": 2,
        "phase": 30,
        "start": [0, 0, 0],
        "end": [1, 0, 0],
        "direction": [0, 1, 0],
        "angle": 22,
        "cycles": 0.5,
        "ramp": 1.5,
        "followers": [{"id": "detail", "anchor": [1, 0, 0]}],
    }
    rigid = {
        "type": "rigid",
        "objects": ["other"],
        "period": 1.6,
        "pivot": [0, 1, 0],
        "axis": [0, 0, 1],
        "angle": 30,
        "offset": [0.1, 0, 0],
        "travel": [0.1, 0, 0],
    }
    spec = {
        "width": 128,
        "height": 80,
        "camera": {"eye": [0, 0, 4], "target": [0, 0, 0]},
        "meshes": [{"id": "box", "type": "box"}],
        "objects": [
            {"id": name, "material": "paint", "mesh": "box", "position": [i, 0, 0]}
            for i, name in enumerate(ids)
        ],
        "motions": [wave, rigid],
    }
    parent = {"ref": "image_" + "a" * 64, "sha256": "b" * 64}
    for kind in ("gradient", "radial"):
        surface = {"kind": kind, "color": "#aaccee"}
        spec["materials"] = [{"id": "paint", "color": "#123456", "surface": surface}]
        validator.validate_tool_arguments(
            {"action": "build", "draftRef": "draft_" + "a" * 64, "spec": spec}, scene
        )
        validator.validate_tool_arguments(
            {
                **parent,
                "action": "patch",
                "changes": [{"target": "material:paint", "set": {"surface": surface}}],
            },
            scene,
        )
    timeline = {"width": 128, "height": 80, "fps": 6, "frames": 6, "tracks": []}
    validator.validate_tool_arguments(
        {**parent, "timeline": {**timeline, "useMotions": True}}, video
    )
    for bad in (timeline, {**timeline, "useMotions": False}, {**timeline, "useMotions": "true"}):
        with pytest.raises(DomainError):
            validator.validate_tool_arguments({**parent, "timeline": bad}, video)
    for invalid_motions in (
        [{"type": "wave", "objects": ["base"], "period": 1}],
        [{**wave, "period": 0}],
        [{**wave, "followers": [{"id": "detail", "anchor": [0, 1]}]}],
        [{**wave, "objects": ["base", "base"]}],
        [{**wave, "cycles": 4}],
        [{**wave, "script": "untrusted"}],
        [{**rigid, "start": [0, 0, 0]}],
        [{"type": "rigid", "objects": ["base"], "period": 2, "angle": 0}],
        [wave] * 13,
    ):
        with pytest.raises(DomainError) as error:
            validator.validate_tool_arguments(
                {
                    "action": "build",
                    "draftRef": "draft_" + "a" * 64,
                    "spec": {**spec, "motions": invalid_motions},
                },
                scene,
            )
        assert error.value.code == "tool_arguments_invalid"


async def test_chat_binding_is_opt_in_and_delivery_is_staged(
    platform: tuple[FastAPI, AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """使用真实数据库与创作者权限导入资源，验证旧导演隔离、冻结范围和交付顺序。"""
    app, client = platform
    services = app.state.services
    login = await bootstrap(client)
    actor = await services.identity.authenticate(login["accessToken"])
    account = replace(actor, permissions=CREATOR_GRANTS, roles=("entertainment_creator",))
    resources = services.resources
    execution = services.agent_execution
    package = load_chat_package()
    director = await resources.initialize_product(account, services.studio_agent.package)
    previous = await resources.published_bundle(account, director["director"])
    with pytest.raises(DomainError) as denied:
        await resources.initialize_product(
            replace(account, permissions=OFFICE_USER_GRANTS), package
        )
    assert denied.value.status == 403

    authorize = AsyncMock()
    register_chat_tools(
        services.extensions,
        execution.binding,
        services.evidence,
        ProcessWorkers(services.evidence.object_root / "test-workers"),
        authorize,
        AsyncMock(spec=ChatModelService),
    )
    ids = await resources.initialize_product(account, package)
    assert ids == await resources.initialize_product(account, package)
    assert set(ids.values()).isdisjoint(director.values())
    assert previous == await resources.published_bundle(account, director["director"])
    bundle = await resources.published_bundle(account, ids["creator"])
    await resources.validate_product_binding(account, package, bundle)
    assert check_readiness(bundle["definition"], bundle, [])["ready"]
    assert {row["id"] for row in bundle["skills"]} == {ids[key] for key in ACTIVE_SKILLS}
    assert {row["id"] for row in bundle["tools"]} == {
        identifier for key, identifier in ids.items() if key.startswith("studio_chat_")
    }

    conversations = services.conversations
    await conversations.devices.ensure_native(account.user_id)
    await conversations.projects.ensure_native(account.user_id)
    connector, workspace = conversations.devices.native_ids(account.user_id)
    created = await conversations.create(
        account,
        CreateSessionInput(
            connectorId=connector,
            projectId=workspace,
            clientMessageId="isolated-chat",
            title="独立创作试稿",
            agentDefinitionId=ids["creator"],
        ),
        start=False,
        product="entertainment",
    )
    session_id = created["session"]["id"]
    install_tool, install_preset = AsyncMock(), AsyncMock()
    monkeypatch.setattr(services.runtime.runner, "install_tool", install_tool)
    monkeypatch.setattr(services.runtime.runner, "install_preset", install_preset)
    installed = await execution.binding.prepare(account, session_id, bundle)
    binding = await execution.binding.frozen(account, session_id)
    assert {row["id"] for row in binding.snapshots} == set(ids.values())
    expected = {engine_tool(binding.id, row["id"]) for row in bundle["tools"]}
    expected.add(engine_tool(binding.id, "skill_control"))
    assert {call.args[1]["id"] for call in install_tool.await_args_list} == expected
    assert all(call.args[1]["sessionIds"] == [session_id] for call in install_tool.await_args_list)
    install_preset.assert_awaited_once()
    assert install_preset.await_args
    preset = install_preset.await_args.args[1]
    assert preset["id"] == installed["agentPreset"]
    assert set(preset["toolIds"]) == expected
    assert all(
        row["instructions"] in preset["prompt"]
        or json.dumps(row["instructions"], ensure_ascii=False) in preset["prompt"]
        for row in bundle["skills"]
    )

    # 仅显式选择交付才启用阶段限制，普通讨论不会自动进入写入步骤。
    controls = execution.tools.controls
    assert await controls.active(account, binding) is None
    with pytest.raises(DomainError) as unbound:
        await controls.invoke(
            account, binding, "outside", {"action": "start", "skillId": director["director"]}
        )
    assert unbound.value.status == 422
    run = await controls.invoke(
        account, binding, "review", {"action": "start", "skillId": ids["verify-revise"]}
    )
    assert run["currentStage"]["toolIds"] == [ids["studio_chat_review"]]
    publish = next(row for row in bundle["tools"] if row["id"] == ids["studio_chat_publish"])
    with pytest.raises(DomainError) as blocked:
        await execution.tools.invoke(account, binding, publish, "early-publish", {}, {})
    assert blocked.value.status == 403
    authorize.assert_not_awaited()
    await controls.invoke(account, binding, "stop", {"action": "cancel", "runId": run["runId"]})
    assert await controls.active(account, binding) is None
