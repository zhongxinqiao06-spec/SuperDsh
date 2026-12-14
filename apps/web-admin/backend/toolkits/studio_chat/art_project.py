"""生成式三维工程的唯一合并和局部返修边界。原稿保持不可变，任何改动均需重新验证全场景。"""

from copy import deepcopy

from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat.art_framing import Subject, frame_subject
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_effects import SceneEffects
from toolkits.studio_chat.scene_geometry import Camera, Light, Scene, prepare


class World(BaseModel):
    """环境和主机位在建模前独立校验。"""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    background: str = Field(pattern="^#[a-fA-F0-9]{6}$")
    horizon: str = Field(pattern="^#[a-fA-F0-9]{6}$")
    ambient: float = Field(ge=0, le=1)
    camera: Camera
    light: Light
    effects: SceneEffects


class Direction(BaseModel):
    """分步生成始终共享同一画幅、光照和空间蓝图。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    title: str = Field(min_length=1, max_length=90)
    direction: str = Field(min_length=1, max_length=2000)
    world: World


_COLLECTIONS = {"mesh": "meshes", "object": "objects", "material": "materials", "array": "arrays"}


def assemble(base: Record, parts: Record) -> Record:
    """保留紧凑阵列声明供后续修订，按展开后几何量而非模型估计值限制预算。"""
    if not isinstance(parts, dict) or parts.keys() - set(_COLLECTIONS.values()):
        raise ValueError("只允许新增 meshes、materials、objects 和 arrays")
    result = deepcopy(base)
    for name, items in parts.items():
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise ValueError(name + " 应为对象数组")
        result.setdefault(name, []).extend(deepcopy(items))
    Scene.model_validate(result)
    prepare(result)
    return result


def revise(base: Record, patch: Record, locked: tuple[str, ...] = ()) -> Record:
    """只对指定的实体做一次浅层替换，禁止任意 JSON 路径或改变实体身份。"""
    changes = patch.get("changes", [])
    if (
        patch.keys() - {"changes", "critique", "add"}
        or not isinstance(patch.get("critique"), str)
        or not patch["critique"].strip()
    ):
        raise ValueError("须有明确的返修依据")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 48:
        raise ValueError("需要 1 到 48 项局部修改")
    result = deepcopy(base)
    for change in changes:
        if (
            not isinstance(change, dict)
            or set(change) != {"target", "set"}
            or not isinstance(change["target"], str)
        ):
            raise ValueError("修改项应只包含 target 和 set")
        key, sep, name = change["target"].partition(":")
        fields = change["set"]
        if not isinstance(fields, dict) or not fields or "id" in fields:
            raise ValueError("禁止修改 id 或空替换")
        if change["target"] in locked:
            raise ValueError(
                "装配体禁止单独修改 " + change["target"] + "，请改用 subject 整体移动或只调整材质"
            )
        if key == "subject" and not sep and locked:
            anchor = Subject.model_validate({**fields, "silhouette": "统一变换"})
            group = deepcopy(result)
            for category, collection in (("array", "arrays"), ("object", "objects")):
                group[collection] = [
                    o for o in group.get(collection, []) if category + ":" + o["id"] in locked
                ]
            transformed = frame_subject(group, anchor)
            for collection in ("arrays", "objects"):
                updates = {o["id"]: o for o in transformed[collection]}
                if collection in result:
                    result[collection] = [updates.get(o["id"], o) for o in result[collection]]
            continue
        if sep and key in _COLLECTIONS:
            row = next(
                (item for item in result.get(_COLLECTIONS[key], []) if item["id"] == name), None
            )
            if row is None:
                raise ValueError("无法定位修改项 " + name)
        elif not sep and key in {"camera", "effects", "light"}:
            row = result.setdefault(key, {})
        elif (
            not sep and key == "scene" and not fields.keys() - {"ambient", "background", "horizon"}
        ):
            row = result
        else:
            raise ValueError("不支持该返修目标 " + key)
        row.update(deepcopy(fields))
    result = assemble(result, patch.get("add", {}))
    if result == base:
        raise ValueError("返修不能与原稿完全相同")
    return result
