"""对话创作的受管 CPU 入口。参数先由扩展 Schema 校验，可信路径只来自产品装配。"""

import json
from pathlib import Path
from typing import cast

from app.infrastructure.errors import DomainError
from toolkits.studio_chat.candidate import make_scene, quality
from toolkits.studio_chat.delivery import delivery
from toolkits.studio_chat.document import normalized_png, reopen_document
from toolkits.studio_chat.drawing_input import align_edges
from toolkits.studio_chat.graphic_layers import MAX_PIXELS
from toolkits.studio_chat.graphics import graphic_draw, proof_sheet, raster_edit
from toolkits.studio_chat.interaction_candidate import audit_interaction, make_interaction
from toolkits.studio_chat.media import (
    image_diff,
    image_locate,
    image_measure,
    image_view,
    media_ingest,
    review_media,
)
from toolkits.studio_chat.motion import animate, audit_motion, editable
from toolkits.studio_chat.placement import supports
from toolkits.studio_chat.quality import checked_policy
from toolkits.studio_chat.revision import repaired_candidate
from toolkits.studio_chat.scene_occlusion import occlusion_summary
from toolkits.studio_chat.video import sample_video
from toolkits.studio_chat.vision import image_evidence
from toolkits.studio_chat.workspace import Workspace, sha

_PARAMETER_HINTS = {
    "studio_chat_interaction": "请提供同一工作稿的不同三维机位和纯文字名称，视频须与机位来自同一场景。",
    "studio_chat_repair": "请核对候选摘要和未锁定图层 ID，逐层给出属性修改或完整替换层。",
    "studio_chat_scene": "请核对相机、变换、网格索引和材质引用，并检查场景预算。",
    "studio_chat_humanmake": "请核对工作稿尺寸、人体自身左右、关节角度及动作目标。仅提交 draftRef 和人物 design。",
    "studio_chat_video": "请核对原稿版本、偶数画幅、动画目标、首尾帧、帧数和时长。",
    "studio_chat_media": "请使用能正常解码、格式与声明一致的静态 PNG、JPEG 或 WebP 附件。",
    "studio_chat_inspect": "请核对图片、颜色和整数选区范围。差异比较要求两图尺寸一致。",
    "studio_chat_draft": "标题和范围不能为空，宽高须为正整数，画布不得超过 4194304 像素。",
    "studio_chat_draw": "请检查图层字段、坐标和文字边界，局部稿尺寸应与选区一致。",
    "studio_chat_review": "请复核可重绘的原创或修改候选。对照图、裁片无法交付。",
    "studio_chat_publish": "候选无法重新核验。停止交付，检查源稿和底图。",
}


class Creation:
    """单次工具调用，只保有本次已授权输入和本会话工作区。"""

    def __init__(self, payload: dict[str, object], directory: str) -> None:
        self.directory = directory
        self.files = cast(dict[str, str], payload["files"])
        self.workspace = Workspace(Path(str(payload["root"])), str(payload["scope"]))
        self.args = cast(dict[str, object], payload["arguments"])
        self.phase = payload["phase"]
        self.approval = payload.get("approval")

    def image(self, ref: str) -> bytes:
        if ref in self.files:
            return Path(self.files[ref]).read_bytes()
        return self.workspace.preview(ref)

    def inspect(self) -> dict[str, object]:
        args = self.args
        ref = str(args["ref"])
        action = args["action"]
        if action == "frame":
            item = self.workspace.get(ref, "video")
            data = self.workspace.read(str(item["mp4"]))
            png = sample_video(data, cast(int, args["frame"]), self.directory)
            key = self.workspace.store(png, "png")
            frame = self.workspace.put(
                "image", {"action": "frame", "parentRef": ref, "frame": args["frame"], "png": key}
            )
            return {
                "ref": frame,
                "parentRef": ref,
                "frame": args["frame"],
                **media_ingest(png),
                "visualReviewed": False,
            }
        data = self.image(ref)
        region = args.get("region")
        if action == "evidence":
            return {"ref": ref, **image_evidence(data, region), "visualReviewed": False}
        if action == "measure":
            return image_measure(data, region)
        if action == "locate":
            return image_locate(data, str(args["color"]), cast(int, args.get("tolerance", 0)))
        if action == "diff":
            return image_diff(data, self.image(str(args["otherRef"])), region)
        if action != "view":
            raise ValueError("无效的看图操作")
        png = image_view(data, region)
        key = self.workspace.store(png, "png")
        crop = self.workspace.put(
            "image", {"action": "view", "png": key, "parentRef": ref, "region": region}
        )
        return {
            "ref": crop,
            "parentRef": ref,
            "parentSha256": sha(data),
            "region": region,
            **media_ingest(png),
            "visualReviewed": False,
        }

    def draft(self) -> dict[str, object]:
        args = self.args
        if not str(args["brief"]).strip() or not str(args["title"]).strip():
            raise ValueError("工作稿须提供标题和制作范围")
        if any(type(args[key]) is not int for key in ("width", "height")):
            raise ValueError("工作稿尺寸必须是整数")
        if cast(int, args["width"]) * cast(int, args["height"]) > MAX_PIXELS:
            raise ValueError("工作稿像素超出画布预算")
        checked_policy(cast(dict[str, object], args.get("policy", {})))
        supports(args.get("supports", []))
        if parent := args.get("parentRef"):
            self.workspace.get(str(parent), "image")
        return {"draftRef": self.workspace.put("draft", args)}

    def draw(self) -> dict[str, object]:
        args = self.args
        draft = self.workspace.get(str(args["draftRef"]), "draft")
        if draft.get("supports"):
            raise ValueError("三维支撑条件仅用于三维工程")
        action = args["action"]
        spec = cast(dict[str, object], args.get("spec"))
        aligned: list[int] = []
        if args.get("alignEdges") is True and action in ("draw", "edit"):
            spec, aligned = align_edges(spec)
        record: dict[str, object] = {"draftRef": args["draftRef"], "action": action}
        if action == "draw":
            result = graphic_draw(spec)
        elif action == "edit":
            source_ref = str(args["sourceRef"])
            if draft.get("parentRef", source_ref) != source_ref:
                raise DomainError(409, "选区底图与父版本不一致")
            base = normalized_png(self.image(source_ref))
            result = raster_edit(base, cast(list[int], args["region"]), spec)
            record["base"] = self.workspace.store(base, "png")
        elif action == "sheet":
            result = proof_sheet([self.image(ref) for ref in cast(list[str], args["refs"])])
        else:
            raise ValueError("不支持的绘制操作")
        if action != "sheet" and (result.width, result.height) != (draft["width"], draft["height"]):
            raise DomainError(409, "实际图像尺寸与工作稿不一致")
        record.update({"png": self.workspace.store(result.png, "png"), "source": result.source})
        return {
            "ref": self.workspace.put("image", record),
            "sha256": sha(result.png),
            "width": result.width,
            "height": result.height,
            "candidate": action != "sheet",
            "alignedLayers": aligned,
        }

    def repair(self) -> dict[str, object]:
        """使用父版本的选择、保护条件和实际摘要，派生新的独立候选。"""
        ref = str(self.args["ref"])
        record = self.workspace.get(ref, "image")
        data = self.workspace.preview(ref)
        if sha(data) != self.args["sha256"]:
            raise DomainError(409, "原稿摘要已变化，请重新核对")
        draft = self.workspace.get(str(record.get("draftRef")), "draft")
        automatic = self.args.get("automatic") is True
        if automatic == ("changes" in self.args) or record["action"] not in ("draw", "edit"):
            raise ValueError("仅可选择一种平面稿返修方式")
        return repaired_candidate(
            self.workspace,
            ref,
            record,
            editable(self.workspace, record),
            data,
            cast(dict[str, object], draft.get("policy", {})),
            None if automatic else cast(list[dict[str, object]], self.args["changes"]),
        )

    def verify(self, publish: bool) -> dict[str, object]:
        """每次都重读候选，按同一版本的源稿与规格复核。"""
        ref = str(self.args["ref"])
        if ref.startswith("interaction_"):
            draft, data, source, report = audit_interaction(self.workspace, ref, self.directory)
        elif ref.startswith("video_"):
            draft, data, source, report = audit_motion(self.workspace, ref, self.directory)
        else:
            record = self.workspace.get(ref, "image")
            source = editable(self.workspace, record)
            draft = self.workspace.get(str(record["draftRef"]), "draft")
            data = self.image(ref)
            base = self.workspace.read(str(record["base"])) if "base" in record else None
            report = review_media(
                data,
                width=cast(int, draft["width"]),
                height=cast(int, draft["height"]),
                original=base,
                allowed_region=source.get("region"),
            )
            # 普通比图允许完全一致。局部改稿还须实际改变选区像素，复核与交付共用此门槛。
            diff = report.get("diff")
            if source["action"] == "edit" and isinstance(diff, dict) and diff["changedPixels"] == 0:
                report["passed"] = False
                cast(list[str], report["issues"]).append("no_pixel_change")
            if reopen_document(json.loads(json.dumps(source))).png != data:
                raise DomainError(409, "源稿重绘结果与候选不符，请先检查字体和底图")
            result = quality(data, source, draft)
            if not publish and source["action"] == "scene":
                # 只在独立静帧复核时加采样证据。逐帧验收、交付摘要与准入条件保持原样。
                policy = cast(dict[str, object], draft.get("policy", {}))
                result["occlusion"] = occlusion_summary(
                    cast(dict[str, object], source["spec"]),
                    cast(list[str], policy.get("visibleIds", [])),
                )
            report.update(
                quality=result,
                sourceReopened=True,
                passed=bool(report["passed"] and result["passed"]),
                issues=[*cast(list[str], report["issues"]), *cast(list[str], result["issues"])],
            )
        if publish and self.args.get("sha256") != report["sha256"]:
            raise DomainError(409, "交付的摘要与复核候选不一致")
        return delivery(
            self.workspace,
            self.phase if publish else "inspect",
            self.approval,
            ref,
            draft,
            data,
            source,
            report,
        )


def perform(payload: dict[str, object], directory: str) -> dict[str, object]:
    """只运行固定实现。用户参数不得传入工作目录、执行阶段或批准摘要。"""
    job = Creation(payload, directory)
    tool = payload["tool"]
    try:
        if tool == "studio_chat_program":
            from toolkits.studio_chat.program import program

            return program(job.workspace, job.args)
        if tool == "studio_chat_humanmake":
            from toolkits.studio_chat.humanmake import make_human

            return make_human(job.workspace, job.args)
        if tool == "studio_chat_scene":
            return make_scene(job.workspace, job.args)
        if tool == "studio_chat_interaction":
            return make_interaction(job.workspace, job.args)
        if tool == "studio_chat_video":
            return animate(job.workspace, job.args, directory)
        if tool == "studio_chat_repair":
            return job.repair()
        if tool == "studio_chat_media":
            ref = "file:" + str(job.args["attachmentId"])
            return {"ref": ref, **media_ingest(job.image(ref), str(payload["mediaType"]))}
        if tool == "studio_chat_inspect":
            return job.inspect()
        if tool == "studio_chat_draft":
            return job.draft()
        if tool == "studio_chat_draw":
            return job.draw()
        if tool in {"studio_chat_review", "studio_chat_publish"}:
            result = job.verify(tool == "studio_chat_publish")
            pending = result.pop("_pendingArtifacts", None)
            if pending is not None:
                return {"structuredContent": result, "_pendingArtifacts": pending}
            return result
    except ValueError as error:
        # DSH 只向模型透传白名单内的参数提示。严禁回传用户图层内容、文件名及底层异常。
        hint = _PARAMETER_HINTS.get(str(tool), "请检查创作工具参数")
        hints = {
            "实例展开后面数超限": "展开后超过 40000 面，请降低重复体的 segments 和 steps。",
            "网格面数超限": "模板超过 40000 面，请减少曲面细分。",
            "粒子投影面积超限，请减小粒子半径、数量或采样": "粒子过大。radius 是单颗微粒的半径，size 是整个粒子群的三维范围。",
            "遮挡测量需要已展开的物件 ID": "visibleIds 须逐个匹配 objects.id，不能使用网格名。",
            "物件引用了不存在的网格或材质": "核对 objects.mesh 和 material 与资源 ID。",
            "场景尺寸与工作稿不符": "场景 width 和 height 必须与 draftRef 的画布相等。",
            "逐帧渲染超过预算，请减少帧数、图层或场景复杂度": "本轮渲染超时，请缩短时间线和末帧，保留真实运镜。",
            "所有机位及视频父稿必须使用同一场景": "从视频父稿仅 patch camera 得到其他机位，再制作漫游。",
        }
        hint = hints.get(str(error), hint)
        raise DomainError(422, hint, "studio_tool_arguments_invalid") from None
    raise DomainError(422, "对话创作工具未开放")
