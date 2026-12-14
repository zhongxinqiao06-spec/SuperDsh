"""共享静帧验收条件和三维局部修订。只对受控数据操作，外部无法提供文件位置。"""

from collections import Counter
from copy import deepcopy
from typing import cast

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.placement import placement_report
from toolkits.studio_chat.quality import checked_policy, quality_review
from toolkits.studio_chat.scene import render_scene, scene_report, validate_scene
from toolkits.studio_chat.scene_geometry import Scene, geometry_cache
from toolkits.studio_chat.scene_occlusion import occlusion_summary
from toolkits.studio_chat.workspace import Workspace, sha


def _needs_text(policy: dict[str, object]) -> bool:
    # 未传 minContrast 时平面有默认值，不能据此误拒普通三维稿。
    return bool(
        policy.get("titleId")
        or policy.get("expectedTitle")
        or policy.get("safeMargin")
        or "minContrast" in policy
    )


def quality(png: bytes, document: dict[str, object], draft: dict[str, object]) -> dict[str, object]:
    """按工作稿所绑定的同一条件检查候选，复核时不接收新的放宽条件。"""
    policy = cast(dict[str, object], draft.get("policy", {}))
    if document["action"] != "scene":
        return quality_review(png, document, policy)
    report = scene_report(cast(dict[str, object], document["spec"]))
    rules = checked_policy(policy)
    visible = cast(list[str], report["visibleObjects"])
    missing = sorted(set(rules.visibleIds) - set(visible))
    issues = (["empty_view"] if not visible else []) + (["hidden_object"] if missing else [])
    if _needs_text(policy):
        issues.append("requires_text_layers")
    contact = placement_report(report, draft.get("supports", []))
    if contact:
        issues.append("support_mismatch")
    return {
        "passed": not issues,
        "issues": issues,
        "missing": missing,
        "projection": report,
        "supportFindings": contact,
    }


def _patch_scene(
    spec: dict[str, object], changes: list[dict[str, object]], locked: set[str]
) -> dict[str, object]:
    copy = deepcopy(spec)
    objects = cast(list[dict[str, object]], copy["objects"])
    materials = cast(list[dict[str, object]], copy["materials"])
    protected = {str(row["material"]) for row in objects if row["id"] in locked}
    meshes = cast(list[dict[str, object]], copy["meshes"])
    frozen_meshes = {str(row["mesh"]) for row in objects if row["id"] in locked}
    seen: set[str] = set()
    for change in changes:
        target, values = change.get("target"), change.get("set")
        if (
            not isinstance(target, str)
            or target in seen
            or not isinstance(values, dict)
            or not values
        ):
            raise ValueError("需逐项指定唯一的场景修改目标")
        seen.add(target)
        if target in ("camera", "light"):
            current = cast(dict[str, object], copy[target])
        else:
            kind, _, key = target.partition(":")
            if kind == "mesh" and values.keys() - {
                "grid",
                "sections",
                "profile",
                "path",
                "twist",
                "thickness",
                "roundStart",
                "roundEnd",
            }:
                raise ValueError("网格修订仅允许控制点、截面、薄壳厚度与扭转等几何字段")
            if (
                kind not in ("object", "material", "mesh")
                or key in {"object": locked, "material": protected, "mesh": frozen_meshes}[kind]
            ):
                raise ValueError("未知或受保护的目标")
            items = {"object": objects, "material": materials, "mesh": meshes}[kind]
            current = next((row for row in items if row["id"] == key), {})
        if "id" in values or values.keys() - current.keys() or set(change) != {"target", "set"}:
            raise ValueError("不能改名、增加未知字段或修改不存在的对象")
        current.update(values)
    return validate_scene(copy)


def _build_scene(raw: dict[str, object]) -> dict[str, object]:
    """仅在超出面数预算时压缩自动细分，先处理复用网格，显式指定的精度和连接约束始终保留。"""
    with geometry_cache():
        try:
            return validate_scene(raw)
        except ValueError as exc:
            if str(exc) not in {"实例展开后面数超限", "网格面数超限"}:
                raise
        scene = Scene.model_validate(raw)
        if scene.seams or scene.forks:
            raise ValueError("实例展开后面数超限")
        uses = Counter(obj.mesh for obj in scene.objects)
        for repeated, divisor in ((True, 2), (True, 4), (False, 2), (False, 4)):
            meshes = []
            for mesh in scene.meshes:
                entry = mesh.model_dump(mode="json", exclude_unset=True)
                if not repeated or uses[mesh.id] > 1:
                    for name in ("segments", "steps"):
                        default = getattr(mesh, name, None)
                        if name not in entry and isinstance(default, int):
                            minimum = 8 if name == "segments" else 3 if mesh.type == "patch" else 1
                            entry[name] = max(minimum, default // divisor)
                meshes.append(entry)
            try:
                return validate_scene({**raw, "meshes": meshes})
            except ValueError as exc:
                if str(exc) not in {"实例展开后面数超限", "网格面数超限"}:
                    raise
    raise ValueError("实例展开后面数超限")


def make_scene(space: Workspace, args: dict[str, object]) -> dict[str, object]:
    """从新规格生成，或沿同一源稿实际变换相机、对象或材质，保留历史机位。"""
    action = args["action"]
    if action == "build":
        draft_ref = str(args["draftRef"])
        spec = _build_scene(cast(dict[str, object], args["spec"]))
    elif action == "patch":
        ref = str(args["ref"])
        record = space.get(ref, "image")
        if record.get("action") != "scene":
            raise ValueError("无效的场景候选")
        if sha(space.preview(ref)) != args["sha256"]:
            raise DomainError(409, "场景摘要已变化，请重新核对")
        draft_ref = str(record["draftRef"])
        spec = cast(dict[str, object], record["source"])
    else:
        raise ValueError("场景动作无效")
    draft = space.get(draft_ref, "draft")
    if (spec["width"], spec["height"]) != (draft["width"], draft["height"]):
        raise ValueError("场景尺寸与工作稿不符")
    conditions = cast(dict[str, object], draft.get("policy", {}))
    policy = checked_policy(conditions)
    if _needs_text(conditions):
        # 保留旧稿与原有复核判定。避免明知无法交付仍消耗整段动画的渲染预算。
        raise DomainError(
            422,
            "三维稿无法检查平面文字。请保留原稿，核对要求后重建工作稿。三维 policy 仅用 visibleIds、lockedIds。",
            "studio_scene_text_policy",
        )
    ids = {item["id"] for item in cast(list[dict[str, object]], spec["objects"])}
    if set(policy.lockedIds) - ids:
        raise ValueError("需保护的场景实例缺失")
    if action == "patch":
        spec = _patch_scene(
            spec, cast(list[dict[str, object]], args["changes"]), set(policy.lockedIds)
        )
    png = render_scene(spec)
    key = space.store(png, "png")
    data: dict[str, object] = {"action": "scene", "source": spec, "png": key, "draftRef": draft_ref}
    if action == "patch":
        if sha(png) == args["sha256"]:
            raise ValueError("本次修改未产生可见变化")
        data["parentRef"] = args["ref"]
    projection = scene_report(spec)
    obscuration = occlusion_summary(spec, policy.visibleIds)
    return {
        "ref": space.put("image", data),
        "sha256": sha(png),
        "width": spec["width"],
        "height": spec["height"],
        "candidate": True,
        "parentRef": data.get("parentRef"),
        "projection": projection,
        "occlusion": obscuration,
        "supportFindings": placement_report(projection, draft.get("supports", [])),
    }
