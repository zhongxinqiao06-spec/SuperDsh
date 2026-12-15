"""从已授权的冻结绑定投放对话创作说明，不改变资源版本、交付阶段或引擎权限。"""

from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

from app.modules.resources.entity.bo.resources import Binding
from app.modules.skills.service.binding_service import object_value
from toolkits.studio_chat.creation_guide import CREATOR, SKILL_GUIDES, creator_guide

Row = dict[str, object]


def entry_defaults(key: str) -> dict[str, str]:
    """专属入口的初始正文直接写入普通管理资源，后台修改后以保存版本为准。"""
    if key == "creator":
        return {
            "description": "从文字或参考图开始，制作图片、三维场景、短片、漫游或交互程序。",
            "instructions": CREATOR,
        }
    if key not in SKILL_GUIDES:
        return {}
    fields = {"instructions": SKILL_GUIDES[key]}
    if key == "ship-interactive":
        fields["description"] = "用同一结构化场景制作机位浏览、自动巡游和离线漫游。"
    return fields


def _compatible(snapshot: Row, original: Row) -> Row:
    """旧绑定仅转换完整匹配的内置段落。保留自定义正文、名称及前后追加的要求。"""
    result = dict(snapshot)
    for field, default in entry_defaults(str(original["key"])).items():
        text, template = snapshot.get(field), original.get(field)
        if isinstance(text, str) and isinstance(template, str) and template:
            result[field] = text.replace(template, default, 1)
    return result


class ChatPreset:
    """受限的对话入口只投放文本技能，正式交付读取未裁剪的原始绑定。"""

    def __init__(self, package_id: str, resources: list[Row]) -> None:
        self._templates = {
            package_id + ":" + str(item["key"]): item
            for item in resources
            if item["kind"] in {"agent", "skill"}
        }

    def project(self, binding: Binding, operations: frozenset[str]) -> Binding:
        """以资源身份和实际工具依赖决定可见内容，不按显示名称或用户消息分流。"""
        templates = {
            str(uuid5(NAMESPACE_URL, binding.owner_id + ":" + key)): item
            for key, item in self._templates.items()
        }
        enabled = {
            str(item["id"]): str(item["logicalId"])
            for item in binding.snapshots
            if item["kind"] == "tool"
            and object_value(item.get("implementation")).get("toolId") in operations
        }
        available = set(enabled.values())
        visible: list[Row] = []
        agent: Row | None = None
        for item in binding.snapshots:
            identity = str(item["id"])
            if item["kind"] == "tool":
                if identity in enabled:
                    visible.append(item)
                continue
            original = templates[identity]
            if item["kind"] == "agent":
                agent = _compatible(item, original)
                agent["instructions"] = str(agent["instructions"]) + "\n" + creator_guide(available)
                visible.append(agent)
                continue
            required = item.get("requiredToolIds", [])
            defaults = original.get("requiredToolIds", [])
            if (
                not isinstance(required, list)
                or not all(isinstance(value, str) and value in enabled for value in required)
                # 个人配置可增加依赖。删去依赖声明也不能让内置正文要求调用未安装的工具。
                or not isinstance(defaults, list)
                or not all(value in available for value in defaults)
                or isinstance(item.get("program"), dict)
            ):
                continue
            visible.append(_compatible(item, original))
        if agent is not None:
            # 只调整安装副本的引用，交付服务仍使用原绑定里的全部技能及工具。
            identities = {item["id"] for item in visible}
            for field in ("toolIds", "skillIds"):
                refs = agent.get(field)
                if isinstance(refs, list):
                    agent[field] = [ref for ref in refs if ref in identities]
        return replace(binding, snapshots=visible)
