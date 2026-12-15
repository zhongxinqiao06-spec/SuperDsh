"""已核验的静帧、短片和交互作品共用私有双文件交付。执行时重新计算完整计划。"""

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.workspace import Workspace, encode, sha


def delivery(
    workspace: Workspace,
    phase: object,
    approval: object,
    ref: str,
    draft: dict[str, object],
    content: bytes,
    source: dict[str, object],
    report: dict[str, object],
) -> dict[str, object]:
    """复核只返回证据，准备不产生正式文件，确认时只交付已核对的源稿和结果。"""
    if phase == "inspect":
        return {"ref": ref, **report}
    if (
        report.get("passed") is not True
        or report.get("sourceReopened") is not True
        or report.get("sha256") != sha(content)
    ):
        raise DomainError(409, "候选未通过本轮检查，请先核对并返修")
    video = source["action"] == "video"
    if source["action"] == "program":
        from toolkits.studio_chat.program_pack import delivery_source

        parent = report.get("parentRef")
        if (
            report.get("browserTested") is not True
            or report.get("issues") != []
            or not isinstance(parent, str)
        ):
            raise DomainError(409, "需要对当前程序完成独立浏览器试玩")
        source = delivery_source(source, workspace.preview(parent), report.get("htmlSha256"))
        name, ext, mime, role = "离线交互程序", "zip", "application/zip", "interaction"
        notice = "已在独立浏览器执行记录内的操作。下载 HTML 即可离线打开，也可解压程序包后打开 index.html。"
    elif source["action"] == "interaction":
        name, ext, mime, role = "离线交互包", "zip", "application/zip", "interaction"
        notice = "已核验各机位和离线页面结构，未实测浏览器。解压后在本地打开 index.html。"
    elif video:
        name, ext, mime, role = "短片", "mp4", "video/mp4", "video"
        notice = "视频已逐帧解码，源稿按首中尾帧核对。"
    else:
        name, ext, mime, role = "图片", "png", "image/png", "image"
        notice = "已核验文件和源稿。"
    embedded = source.get("document") if video else source
    includes_base = isinstance(embedded, dict) and "basePng" in embedded
    document = encode(source)
    plan = {
        "title": f"交付{name}与可编辑源稿",
        "summary": f"{draft['title']} · {draft['width']} × {draft['height']} · 保存两份私人文件。"
        + ("源稿包含修改前底图的完整像素。" if includes_base else "")
        + notice
        + "未包含模型语义审图凭据。",
        "ref": ref,
        "sha256": sha(content),
        "sourceSha256": sha(document),
        "includesBase": includes_base,
        "mediaType": mime,
    }
    plan_hash = sha(encode(plan))
    if phase == "prepare":
        return {"plan": plan, "planHash": plan_hash}
    if phase != "execute" or approval != plan_hash:
        raise DomainError(409, "请重新核对本次交付计划")
    outputs = []
    for kind, blob, suffix, media_type in (
        (role, content, ext, mime),
        ("source", document, "json", "application/json"),
    ):
        key = workspace.store(blob, suffix)
        outputs.append(
            {
                "objectKey": (workspace.directory / key).relative_to(workspace.root).as_posix(),
                "filename": f"creation-{ref[-12:]}.{suffix}",
                "mediaType": media_type,
                "sha256": sha(blob),
                "metadata": {"role": kind, "candidateRef": ref},
            }
        )
    return {
        "ref": ref,
        "sourceReopened": True,
        "visualReviewed": False,
        "_pendingArtifacts": outputs,
    }
