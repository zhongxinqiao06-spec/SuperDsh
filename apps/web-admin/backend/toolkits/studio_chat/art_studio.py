"""无固定题材和几何预设的 Flash 创作流程。每个阶段只接收数据契约允许的输入和输出。"""

from math import dist
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from toolkits.studio_chat import art_direction as prompts
from toolkits.studio_chat.art_framing import Subject, frame_subject, locked_parts
from toolkits.studio_chat.art_project import Direction, assemble, revise
from toolkits.studio_chat.art_projection import compile_layer
from toolkits.studio_chat.creative_session import CreativeSession, Record
from toolkits.studio_chat.scene import render_scene, scene_report
from toolkits.studio_chat.workspace import encode, sha


class Verdict(BaseModel):
    """模型偏好与成品通过分开，保留未解决项。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    choice: Literal["A", "B"]
    reason: str = Field(min_length=1, max_length=1500)
    passed: bool
    remaining: list[str] = Field(max_length=24)


def _layout(spec: Record) -> Record:
    report = scene_report({**spec, "width": 384, "height": 224, "samples": 1})
    rows = report["objects"]
    assert isinstance(rows, list)
    return {
        "三角形": report["triangles"],
        "实例": len(rows),
        "几何摘要": report["geometrySha256"],
        "384x224画面最大可见物件xywh": {
            r["id"]: r["bounds"]
            for r in sorted(rows, key=lambda x: -x["coverage"])[:18]
            if r["bounds"]
        },
    }


def _preview(task: CreativeSession, label: str, spec: Record) -> bytes:
    png = render_scene(spec)
    task.journal(label + ".png", png)
    task.save(label, {"spec": spec, "imageSHA256": sha(png), "layout": _layout(spec)})
    return png


def _direction(result: Record) -> None:
    Direction.model_validate(result)


def _verdict(result: Record) -> None:
    Verdict.model_validate(result)


def design(task: CreativeSession) -> Record:
    """各阶段只追加资源，先组成世界并回看像素，再决定末层细节。"""
    plan = task.ask("direction", prompts.DIRECTION, {}, _direction)
    base = {**plan["world"], "width": 768, "height": 448, "samples": 1}
    blueprint = plan["direction"]
    camera = base["camera"]

    def focus_check(data: Record) -> None:
        Subject.model_validate(data)

    focus = task.ask("focus", prompts.FOCUS, {"蓝图": blueprint, "镜头": camera}, focus_check)
    subject = Subject.model_validate(focus)
    locked: list[str] = []
    layers: list[Record] = []
    views: tuple[tuple[str, bytes], ...] = ()
    for stage, guide in (
        ("sculpt", prompts.SCULPT),
        ("environment", prompts.ENVIRONMENT),
        ("detail", prompts.DETAIL),
    ):
        context = {
            "蓝图": blueprint,
            "环境": plan["world"],
            "主体构图": focus,
            "相机到目标的深度": round(dist(camera["eye"], camera["target"]), 3),
            "已生成画板层": layers,
        }
        if "objects" in base:
            context["统计"] = _layout(base)

        def validate(
            result: Record, current: Record = base, hero: bool = stage == "sculpt"
        ) -> None:
            assembled = assemble(current, compile_layer(current, result))
            if hero:
                frame_subject(assembled, subject)

        additions = task.ask(stage, guide, context, validate, views)
        base = assemble(base, compile_layer(base, additions))
        layers.append(additions)
        if stage == "sculpt":
            base = frame_subject(base, subject)
            locked = locked_parts(base)
            views = (("主体实拍", _preview(task, "model", base)),)
        if stage == "environment":
            views = (("当前实拍", _preview(task, "assembly", base)),)
    return {
        "title": plan["title"],
        "direction": blueprint,
        "spec": base,
        "locked": locked,
        "focus": focus,
        "world": {**plan["world"], "width": 768, "height": 448, "samples": 1},
    }


def create_scene(task: CreativeSession, *, rounds: int = 2) -> Record:
    """自动比较候选图，只有同模型盲评胜出才更新工程；通过或达到上限后停止。"""
    if not 1 <= rounds <= 4:
        raise ValueError("自动返修轮数须为 1 至 4")
    project = design(task)
    base = project["spec"]
    locked = tuple(project["locked"])
    picture = _preview(task, "draft", base)
    history: list[Record] = []
    for index in range(1, rounds + 1):

        def validate(result: Record, current: Record = base) -> None:
            revise(current, result, locked)

        patch = task.ask(
            f"revision-{index}",
            prompts.REVISE,
            {
                "当前工程": base,
                "主体装配体锁定清单": locked,
                "主体构图": project["focus"],
                "可见性": _layout(base),
                "上轮判断": history[-1:],
            },
            validate,
            (("当前实拍", picture),),
        )
        proposal = revise(base, patch, locked)
        revised = _preview(task, f"candidate-{index}", proposal)
        old_first = sha(picture) < sha(revised)
        a, b = (picture, revised) if old_first else (revised, picture)
        vote = task.ask(f"review-{index}", prompts.COMPARE, {}, _verdict, (("A", a), ("B", b)))
        changed = (vote["choice"] == "B") == old_first and picture != revised
        if changed:
            base, picture = proposal, revised
        history.append(
            {
                **vote,
                "changed": changed,
                "critique": patch["critique"],
                "selectedImage": sha(picture),
                "selectedSpec": sha(encode(base)),
            }
        )
        task.save(f"decision-{index}", history[-1])
        if vote["passed"] and not vote["remaining"]:
            break
    result = {**project, "spec": base, "history": history, "calls": task.calls}
    task.save("selected", result)
    return result
