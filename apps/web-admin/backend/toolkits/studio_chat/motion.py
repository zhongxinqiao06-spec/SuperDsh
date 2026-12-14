"""短片候选从已验证的源稿逐帧渲染。时间线绑定父稿，成片、抽帧与源稿分别核对。"""

import json
from typing import cast

from PIL import Image, ImageChops, ImageStat

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.document import reopen_document, source_document
from toolkits.studio_chat.media_decode import decode_image
from toolkits.studio_chat.video import (
    frame_document,
    render_video,
    review_video,
    sample_video,
    validate_timeline,
)
from toolkits.studio_chat.workspace import Workspace, encode, sha


def editable(space: Workspace, record: dict[str, object]) -> dict[str, object]:
    """从会话内不可变记录取场景、图层或保留原像素的局部工程。"""
    if record.get("action") not in ("draw", "edit", "scene"):
        raise ValueError("需要可复编的原稿")
    base = space.read(str(record["base"])) if "base" in record else None
    return source_document(record, base)


def _timeline_guard(draft: dict[str, object], timeline: dict[str, object]) -> None:
    if (timeline["width"], timeline["height"]) != (draft["width"], draft["height"]):
        raise ValueError("时间线画幅与父稿不符")
    policy = cast(dict[str, object], draft.get("policy", {}))
    locked = cast(list[str], policy.get("lockedIds", []))
    for track in cast(list[dict[str, object]], timeline["tracks"]):
        if str(track["target"]).partition(":")[2] in locked:
            raise ValueError("时间线不能操作已锁定对象")


def animate(space: Workspace, args: dict[str, object], directory: str) -> dict[str, object]:
    """仅接受受管源稿，不接收外部媒体地址、命令行或文件名。"""
    parent = str(args["ref"])
    record = space.get(parent, "image")
    if sha(space.preview(parent)) != args["sha256"]:
        raise DomainError(409, "父稿已变化，请重新核对")
    document = editable(space, record)
    timeline = validate_timeline(cast(dict[str, object], args["timeline"]))
    draft = space.get(str(record["draftRef"]), "draft")
    _timeline_guard(draft, timeline)
    from toolkits.studio_chat.scene_mesh_cache import geometry_cache

    with geometry_cache():
        data = render_video(document, timeline, directory, timeout=44)
    ref = space.put(
        "video",
        {
            "parentRef": parent,
            "draftRef": record["draftRef"],
            "timeline": timeline,
            "mp4": space.store(data, "mp4"),
        },
    )
    return {
        "ref": ref,
        "sha256": sha(data),
        "parentRef": parent,
        "mediaType": "video/mp4",
        "frames": timeline["frames"],
        "fps": timeline["fps"],
        "candidate": True,
        "width": timeline["width"],
        "height": timeline["height"],
    }


def _distance(png: bytes, sample: bytes) -> float:
    """H.264 有损，重绘与解码帧按 RGB 平均绝对误差比较。透明通道按编码黑底合成。"""
    with decode_image(png) as image, decode_image(sample) as frame:
        if image.size != frame.size:
            raise ValueError("重绘帧与解码尺寸不符")
        with Image.new("RGB", image.size) as background, frame.convert("RGB") as decoded:
            background.paste(image, mask=image.getchannel("A"))
            with ImageChops.difference(background, decoded) as delta:
                return round(sum(ImageStat.Stat(delta).mean) / 3, 3)


def audit_motion(
    space: Workspace, ref: str, directory: str
) -> tuple[dict[str, object], bytes, dict[str, object], dict[str, object]]:
    """检查全片时间基，重新载入将要交付的工程，核对真实解码帧、标题及主体可见性。"""
    from toolkits.studio_chat.candidate import quality

    item = space.get(ref, "video")
    draft = space.get(str(item["draftRef"]), "draft")
    parent = space.get(str(item["parentRef"]), "image")
    data = space.read(str(item["mp4"]))
    timeline = cast(dict[str, object], item["timeline"])
    _timeline_guard(draft, timeline)
    source: dict[str, object] = {
        "action": "video",
        "document": editable(space, parent),
        "timeline": timeline,
    }
    reopened = json.loads(encode(source))
    report = review_video(data, timeline, directory)
    checks = []
    issues = cast(list[str], report["issues"])
    for row in cast(list[dict[str, object]], report["samples"]):
        index = cast(int, row["frame"])
        frame = frame_document(reopened["document"], reopened["timeline"], index)
        png = reopen_document(frame).png
        check = quality(png, frame, draft)
        sample = sample_video(data, index, directory)
        distance = _distance(png, sample)
        if sha(sample) != row["sha256"] or distance > 12:
            issues.append("decoded_frame_mismatch")
        if not check["passed"]:
            issues.append("frame_quality_failed")
        evidence: dict[str, object] = {
            "frame": index,
            "meanAbsoluteError": distance,
            "issues": check["issues"],
        }
        if check.get("missing"):
            # 只报告冻结工作稿里的保护对象，供模型定位出画的物件和时间点。
            evidence["missing"] = check["missing"]
        checks.append(evidence)
    report.update(sourceReopened=True, passed=not issues, frameChecks=checks)
    return draft, data, source, report
