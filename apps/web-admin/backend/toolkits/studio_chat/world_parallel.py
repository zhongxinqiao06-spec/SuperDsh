"""在同一父调用内并行编译局部资产和渲染机位。所有权、授权与发布仍由宿主持有。"""

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.workspace import Workspace, encode, sha

type _Work = Callable[[dict[str, object], str], dict[str, object]]
_ITEM_SECONDS = 45
_BATCH_SECONDS = 120


class WorkerPool(Protocol):
    """宿主注入共享的受管工作进程。工作目录须是 root 下独立的临时子目录。"""

    @property
    def root(self) -> Path: ...

    def submit(
        self, function: _Work, payload: dict[str, object], timeout: float = ...
    ) -> asyncio.Task[dict[str, object]]: ...


def _space(root: Path, batch: str) -> Workspace:
    # 只识别父调用生成的批次名，不接收设计稿指定的工作路径。临时目录与进程等寿命的
    # 单项目录并列，这样父调用收取结果时不会读到已被 ProcessWorkers 自动清理的文件。
    if not re.fullmatch(r"world-[a-z0-9_-]+", batch):
        raise ValueError("批次标识无效")
    path = root / batch
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise ValueError("批次工作区已失效")
    return Workspace(path, sha(batch.encode()))


def _work(payload: Record, directory: str) -> Record:
    space = _space(Path(directory).parent, payload["batch"])
    item = json.loads(space.read(payload["input"]))
    ticket = sha(encode(payload))
    try:
        if payload["scene"] is None:
            from toolkits.studio_chat.world_asset import compile_asset

            key = space.store(encode(compile_asset(**item)), "json")
        else:
            from toolkits.studio_chat.scene import render_scene

            scene = json.loads(space.read(payload["scene"]))
            key = space.store(render_scene({**scene, "camera": item}), "png")
    except ValueError as exc:
        # 仅回传声明式场景的输入校验提示，其余进程异常仍按平台规则脱敏。
        return {"ticket": ticket, "reason": str(exc)[:360]}
    return {"ticket": ticket, "key": key}


async def _run(workers: WorkerPool, space: Workspace, payloads: list[Record]) -> list[bytes]:
    pending: list[asyncio.Task[dict[str, object]]] = []
    async with asyncio.timeout(_BATCH_SECONDS):
        try:
            for payload in payloads:
                pending.append(workers.submit(_work, payload, timeout=_ITEM_SECONDS))
            receipts = await asyncio.gather(*pending)
        finally:
            # 提交中断、某个进程失败、超时和外部取消都必须等子任务退出才能回收批次。
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    results = []
    for index, (payload, receipt) in enumerate(zip(payloads, receipts, strict=True)):
        if receipt.get("ticket") != sha(encode(payload)):
            raise ValueError("拒绝过期或错位的并行任务回执")
        if "reason" in receipt:
            raise ValueError(f"第 {index + 1} 项未通过编译或渲染检查：{receipt['reason']}")
        key = receipt.get("key")
        extension = ".json" if payload["scene"] is None else ".png"
        if not isinstance(key, str) or not key.endswith(extension):
            raise ValueError("并行产物类型不符")
        results.append(space.read(key))
    return results


async def _batch(workers: WorkerPool, items: list[Record], spec: Record | None) -> list[bytes]:
    if not items:
        return []
    if len(items) > 64:
        raise ValueError("单批最多提交 64 个工作项")
    workers.root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=workers.root, prefix="world-") as folder:
        batch = Path(folder).name
        space = _space(workers.root, batch)
        # 共享场景只冻结一次。管道只传内部内容引用，避免大图或高精度网格超过消息上限。
        scene = space.store(encode(spec), "json") if spec is not None else None
        payloads = [
            {"batch": batch, "scene": scene, "input": space.store(encode(item), "json")}
            for item in items
        ]
        results = await _run(workers, space, payloads)
        if spec is not None and scene != sha(encode(spec)) + ".json":
            raise ValueError("渲染期间场景已改变，请重新取景")
        if len(items) != len(payloads) or any(
            p["input"] != sha(encode(item)) + ".json"
            for p, item in zip(payloads, items, strict=True)
        ):
            raise ValueError("分支输入已改变，拒绝拼装过期结果")
        return results


async def compile_batch(workers: WorkerPool, jobs: list[Record]) -> list[Record]:
    """按输入顺序返回独立资产。分支前缀须唯一，任一失败不返回半批产物。"""
    prefixes = [job["prefix"] for job in jobs]
    if len(set(prefixes)) != len(jobs):
        raise ValueError("分支前缀冲突")
    return [json.loads(raw) for raw in await _batch(workers, jobs, None)]


async def render_batch(workers: WorkerPool, spec: Record, cameras: list[Record]) -> list[bytes]:
    """在相同源版本、画幅与采样下按机位顺序返回经过摘要核验的 PNG。"""
    return await _batch(workers, cameras, spec)
