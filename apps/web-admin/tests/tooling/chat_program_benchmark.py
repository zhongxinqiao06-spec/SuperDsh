"""同一套程序封包和 Chromium 试玩的独立对照入口。只接受验证目录内的本地工作稿。"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[4]
_VALIDATION = (_REPO / ".superdsh-work/web-admin-validation").resolve()
sys.path.insert(0, str(_REPO / "apps/web-admin/backend"))
sys.dont_write_bytecode = True


def _folder(parent: Path, name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name):
        raise ValueError("只接受验证子目录名")
    child = (parent / name).resolve(strict=True)
    if child.parent != parent or not child.is_dir():
        raise ValueError("工作目录无效")
    return child


@contextmanager
def render_slot(suite: Path, wait: float = 420) -> Iterator[None]:
    """只对本次验收的 CPU 试玩串行，不占用业务服务或其他题材的创作时间。"""
    path = suite / "render.lock"
    if path.resolve().parent != suite:
        raise ValueError("锁路径无效")
    with path.open("a+b") as f:
        if not f.tell():
            f.write(b"1")
            f.flush()
        deadline = time.monotonic() + wait
        while True:
            try:
                f.seek(0)
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("未取得本机渲染时段") from exc
                time.sleep(0.5)
        try:
            yield
        finally:
            f.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)


def _save(file: Path, data: object) -> None:
    file.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")


def _render_processors() -> None:
    """只限制 Windows 一次性基准进程及其子进程，给本机服务保留响应时间。"""
    if sys.platform != "win32" or (os.cpu_count() or 1) <= 8:
        return
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    current = ctypes.c_void_p(kernel.GetCurrentProcess())
    allowed, system = ctypes.c_size_t(), ctypes.c_size_t()
    if kernel.GetProcessAffinityMask(current, ctypes.byref(allowed), ctypes.byref(system)):
        mask = allowed.value & 0xFF
        if mask:
            kernel.SetProcessAffinityMask(current, ctypes.c_size_t(mask))


def _read_modules(folder: Path) -> list[list[str]]:
    files = sorted(folder.glob("*.js"))
    if not 1 <= len(files) <= 28:
        raise ValueError("需要 1 到 28 个模块")
    contents = []
    for path in files:
        if path.resolve().parent != folder or path.stat().st_size > 128000:
            raise ValueError("无效模块")
        contents.append([path.stem, path.read_text("utf-8-sig")])
    return contents


def _steps(raw: list[str], width: int, height: int) -> list[dict[str, Any]]:
    from toolkits.studio_chat.program_candidate import _steps as validate

    result = []
    for value in raw:
        key, ms, field = value.split(":")
        result.append({"key": key, "ms": int(ms), "expect": field})
    return validate(result, width, height)


def benchmark(suite: Path, group: str, case: str, title: str, inputs: list[str]) -> None:
    """将模块组成独立作品，冻结首次完整检查流程，记录所有通过和失败的试跑。"""
    project = _folder(_folder(suite, group), case)
    brief = _folder(suite, "briefs") / f"{case}.txt"
    if brief.resolve().parent != brief.parent or not brief.is_file():
        raise ValueError("缺少原任务书")
    parts = _read_modules(_folder(project, "parts"))
    attempts = [p for p in project.glob("run-*") if re.fullmatch(r"run-\d+", p.name)]
    out = project / f"run-{len(attempts) + 1:02d}"
    out.mkdir()
    os.environ.update(
        WEB_ADMIN_VALIDATION_DIR=str(out), TMP=str(out), TEMP=str(out), TMPDIR=str(out)
    )
    from toolkits.studio_chat.program import program
    from toolkits.studio_chat.program_pack import pack
    from toolkits.studio_chat.workspace import Workspace, sha

    width, height = 960, 540
    steps = _steps(inputs, width, height)
    record = {
        "title": title,
        "width": width,
        "height": height,
        "briefSha256": hashlib.sha256(brief.read_bytes()).hexdigest(),
    }
    contract = project / "contract.json"
    if contract.exists():
        previous = json.loads(contract.read_bytes())
        required = previous.pop("steps")
        if previous != record or steps[: len(required)] != required:
            raise ValueError("须保留原任务书、标题、尺寸、按键、时长与断言")
    else:
        _save(contract, {**record, "steps": steps})
    space = Workspace(out, sha(brief.read_bytes()))
    draft = space.put("draft", {**record, "brief": brief.read_text("utf8")})
    ref = {"draftRef": draft}
    for name, code in parts:
        data = program(space, {"action": "write", "name": name, "code": code, **ref})
        ref = {"projectRef": data["projectRef"]}
    source = {"action": "program", "title": title, "parts": parts}
    initial = pack(source)
    _save(out / "source.json", source)
    (out / "tested.html").write_bytes(initial)
    with render_slot(suite):
        _render_processors()
        t = time.monotonic()
        result = program(space, {"action": "test", "steps": steps, **ref})
        result["elapsed"] = round(time.monotonic() - t, 3)
    for i, key in enumerate(result.get("screenshots", [])):
        (out / f"screen-{i:02d}.png").write_bytes(space.preview(key))
    if result["passed"]:
        html = pack(source, space.preview(result["parentRef"]))
        if sha(html) != result["htmlSha256"]:
            raise ValueError("封包不一致")
        (out / "agent.html").write_bytes(html)
    _save(out / "report.json", result)
    print(out)
    print(
        json.dumps(
            {k: result.get(k) for k in ("passed", "issues", "errorsAt", "observations", "elapsed")},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case")
    parser.add_argument("--suite", default=os.environ.get("STUDIO_BENCHMARK_SUITE"))
    parser.add_argument("--group", default="gpt")
    parser.add_argument("--title", required=True)
    parser.add_argument("--step", action="append", required=True)
    args = parser.parse_args()
    if not args.suite:
        parser.error("请通过 --suite 指定本次验证目录名")
    benchmark(_folder(_VALIDATION, args.suite), args.group, args.case, args.title, args.step)
