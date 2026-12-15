"""受管多机位作品。只接受当前创作空间内同一场景的引用，不接收网页或媒体文件。"""

import json
from io import BytesIO
from typing import Annotated, cast
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.candidate import quality
from toolkits.studio_chat.document import reopen_document
from toolkits.studio_chat.interaction import build_interaction, check_interaction
from toolkits.studio_chat.motion import audit_motion
from toolkits.studio_chat.workspace import Workspace, encode, sha


class _View(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=40)
    ref: str = Field(pattern=r"^image_[0-9a-f]{64}$")


class _Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: str = Field(pattern="^interaction$")
    title: str = Field(min_length=1, max_length=90)
    views: list[_View] = Field(min_length=2, max_length=12, fail_fast=True)
    movieRef: Annotated[str, Field(pattern=r"^video_[0-9a-f]{64}$")] | None = None


def _zip(html: bytes) -> bytes:
    # 固定成员名、时间和权限，审批摘要不会因为重试或机器时区而改变。
    with BytesIO() as buffer:
        entry = ZipInfo("index.html", date_time=(1980, 1, 1, 0, 0, 0))
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        with ZipFile(buffer, "w") as archive:
            archive.writestr(entry, html, compress_type=ZIP_DEFLATED, compresslevel=1)
        return buffer.getvalue()


def _assemble(
    space: Workspace, args: dict[str, object], directory: str | None
) -> tuple[dict[str, object], bytes, dict[str, object], dict[str, object]]:
    """从不可变记录提取一次公共几何、材质及灯光。只有机位可以不同。"""
    try:
        request = _Request.model_validate(args)
    except ValidationError:
        raise ValueError("交互作品需要标题、机位名称和受管候选引用") from None
    first = space.get(request.views[0].ref, "image")
    draft_ref = str(first.get("draftRef"))
    draft = space.get(draft_ref, "draft")
    common: dict[str, object] = {}
    cameras: list[dict[str, object]] = []
    images: list[tuple[str, bytes]] = []
    total = 0
    issues: list[str] = []
    scene_hash = ""

    def camera(record: dict[str, object]) -> dict[str, object]:
        nonlocal scene_hash
        spec = record.get("source")
        if (
            record.get("action") != "scene"
            or record.get("draftRef") != draft_ref
            or not isinstance(spec, dict)
            or not isinstance(spec.get("camera"), dict)
        ):
            raise ValueError("请选择同一工作稿的三维机位")
        current = {key: value for key, value in spec.items() if key != "camera"}
        digest = sha(encode(current))
        if not scene_hash:
            if (current.get("width"), current.get("height")) != (draft["width"], draft["height"]):
                raise ValueError("机位画幅和工作稿不一致")
            common.update(current)
            scene_hash = digest
        elif digest != scene_hash:
            raise ValueError("所有机位及视频父稿必须使用同一场景")
        return cast(dict[str, object], spec["camera"])

    for view in request.views:
        viewpoint = camera(space.get(view.ref, "image"))
        if any(item["camera"] == viewpoint for item in cameras):
            raise ValueError("机位不能重复")
        cameras.append({"name": view.name.strip(), "camera": viewpoint})
        png = space.preview(view.ref)
        total += len(png)
        if total > 35 * 1024 * 1024:
            raise ValueError("机位图像总量超限")
        images.append((view.name, png))
    source: dict[str, object] = {
        "action": "interaction",
        "title": request.title.strip(),
        "scene": common,
        "views": cameras,
    }
    movie = None
    if request.movieRef:
        item = space.get(request.movieRef, "video")
        if item.get("draftRef") != draft_ref:
            raise ValueError("视频工作稿不同")
        parent = camera(space.get(str(item["parentRef"]), "image"))
        source["movie"] = {"camera": parent, "timeline": item["timeline"]}
        if directory is None:
            movie = space.read(str(item["mp4"]))
        else:
            _, movie, _, video_report = audit_motion(space, request.movieRef, directory)
            if video_report["passed"] is not True:
                issues.append("movie_quality_failed")
    scene = {**common, "camera": cameras[0]["camera"]}
    html = build_interaction(request.title, images, movie, scene=scene)
    report: dict[str, object] = {
        "mediaType": "application/zip",
        "views": len(cameras),
        "hasVideo": movie is not None,
        "hasRoam": True,
        "width": draft["width"],
        "height": draft["height"],
        "browserTested": False,
        "visualReviewed": False,
    }
    if directory is not None:
        # 重开将要交付的源稿，逐机位检查真实图像及原稿中的可见性、支撑约束。
        reopened = json.loads(encode(source))
        hidden = []
        for index, (row, (_, png)) in enumerate(zip(reopened["views"], images, strict=True)):
            doc: dict[str, object] = {
                "action": "scene",
                "spec": {**reopened["scene"], "camera": row["camera"]},
            }
            if reopen_document(doc).png != png:
                raise DomainError(409, "交互机位与场景重绘结果不符")
            check = quality(png, doc, draft)
            if check.get("missing"):
                hidden.append({"view": index + 1, "missing": check["missing"]})
            issues.extend(f"view_{index + 1}:{code}" for code in cast(list[str], check["issues"]))
        if hidden:
            report["hiddenByView"] = hidden
        evidence = check_interaction(html)
        if evidence.get("passed") is not True or evidence.get("hasRoam") is not True:
            raise ValueError("离线页面静态检查失败")
        report.update(
            htmlSha256=evidence["sha256"],
            hasAudio=evidence["hasAudio"],
            triangles=evidence["triangles"],
            viewNames=evidence["viewNames"],
            viewSha256=evidence["viewSha256"],
            videoSha256=evidence["videoSha256"],
            passed=not issues,
            issues=issues,
            sourceReopened=True,
        )
    archive = _zip(html)
    report["sha256"] = sha(archive)
    return {**draft, "title": source["title"]}, archive, source, report


def make_interaction(space: Workspace, args: dict[str, object]) -> dict[str, object]:
    """候选仅固化输入引用和输出摘要，不在审批前发布可执行页面。"""
    _, _, _, report = _assemble(space, args, None)
    ref = space.put("interaction", {"request": args, "sha256": report["sha256"]})
    first = cast(list[dict[str, str]], args["views"])[0]["ref"]
    return {
        **report,
        "ref": ref,
        "candidate": True,
        "parentRef": first,
        "movieRef": args.get("movieRef"),
    }


def preview_interaction(
    space: Workspace, ref: str, expected: str
) -> tuple[bytes, dict[str, object]]:
    """预览仅在内存重建，绝不写包。不提供审批所需的完整质量报告。"""
    item = space.get(ref, "interaction")
    if "program" in item:
        from toolkits.studio_chat.program_candidate import reopen

        _, archive, source, report = reopen(space, item)
        if report["sha256"] != expected:
            raise DomainError(409, "程序候选摘要不匹配")
        return archive, source
    _, archive, source, report = _assemble(space, cast(dict[str, object], item["request"]), None)
    if report["sha256"] != item["sha256"] or report["sha256"] != expected:
        raise DomainError(409, "漫游包摘要不匹配")
    return archive, source


def audit_interaction(
    space: Workspace, ref: str, directory: str
) -> tuple[dict[str, object], bytes, dict[str, object], dict[str, object]]:
    """审图、准备与批准执行时均重新生成离线包，不加载或解压外部压缩文件。"""
    item = space.get(ref, "interaction")
    if "program" in item:
        from toolkits.studio_chat.program_candidate import reopen

        return reopen(space, item)
    result = _assemble(space, cast(dict[str, object], item["request"]), directory)
    if result[3]["sha256"] != item["sha256"]:
        raise DomainError(409, "交互作品摘要已变化，请重新生成并核对")
    return result
