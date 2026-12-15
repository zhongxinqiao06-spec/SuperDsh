"""离线复测验证区内的 DSH 单文件候选，导出桌面截图和试玩报告，不调用模型或平台。"""

import argparse
import json
import os
import sys
from pathlib import Path
from time import monotonic
from typing import Any

_ROOT = (Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation").resolve()
_DEFAULT = ["w:2600:speed", "c:650:view", "c:650:view", "n:1600:weather"]
_WIDTH, _HEIGHT = 1280, 720


def _controls(values: list[str]) -> list[dict[str, Any]]:
    from toolkits.studio_chat.program_candidate import _steps

    rows: list[dict[str, Any]] = []
    for value in values:
        target, ms, expected = value.split(":")
        row: dict[str, Any] = {"ms": int(ms), "expect": expected}
        if "," in target:
            x, y = target.split(",")
            row.update(x=int(x), y=int(y))
        else:
            row["key"] = target
        rows.append(row)
    return _steps(rows, _WIDTH, _HEIGHT)


def _replay(data: bytes, steps: list[dict[str, Any]], out: Path) -> bool:
    from app.infrastructure.errors import DomainError
    from toolkits.studio_chat.program_candidate import _locate_errors, _valid_evidence
    from toolkits.studio_chat.program_pack import unpack
    from toolkits.studio_chat.program_probe import probe
    from toolkits.studio_chat.workspace import encode, sha

    # 核验完整的封面、脚本和沙箱权限后，向探针传递原始 HTML，不重写游戏。
    source, _ = unpack(data)
    out.mkdir(parents=True, exist_ok=False)
    os.environ.update(
        WEB_ADMIN_VALIDATION_DIR=str(out), TEMP=str(out), TMP=str(out), TMPDIR=str(out)
    )
    start = monotonic()
    try:
        evidence, shots = probe(data, steps, _WIDTH, _HEIGHT)
    except DomainError as exc:
        evidence = {"browserTested": False, "samples": [], "issues": [exc.detail]}
        shots = []
    elapsed = round(monotonic() - start, 3)
    if not _valid_evidence(evidence, shots) or len(shots) > len(steps) + 1:
        evidence = {"browserTested": False, "samples": [], "issues": ["invalid_runtime_evidence"]}
        shots = []
    _locate_errors(evidence, source["parts"])
    # 几何或运行错误可能在首帧就停止测试。只保存真实捕获的帧，绝不补图或重放跳过的动作。
    screenshots = []
    for i, png in enumerate(shots):
        label = "initial" if not i else steps[i - 1].get("key", "click")
        filename = f"{i:02}-{label}.png"
        with (out / filename).open("xb") as f:
            f.write(png)
        screenshots.append({"index": i, "file": filename, "sha256": sha(png)})
    captured = {shot["index"] for shot in screenshots}
    missing = sorted(set(range(len(steps) + 1)) - captured)
    if (
        missing
        or len(evidence["samples"]) != len(steps) + 1
        or evidence.get("browserTested") is not True
    ):
        evidence["issues"].append("incomplete_playtest")
    summary = {
        "passed": not evidence["issues"],
        "geometryStatus": evidence.get("geometry", {}).get("status", "unavailable"),
        "missingFrameIndices": missing,
        "elapsedSeconds": elapsed,
        "issues": evidence["issues"],
    }
    report = {
        **evidence,
        **summary,
        "visualReviewed": False,
        "htmlSha256": sha(data),
        "viewport": [_WIDTH, _HEIGHT],
        "steps": steps,
        "screenshots": screenshots,
    }
    with (out / "report.json").open("xb") as f:
        f.write(encode(report))
    print(json.dumps(summary))
    return not evidence["issues"]


def main() -> int:
    """输入和新输出目录均须在验证区。0 表示试玩通过，1 表示未通过，2 表示参数或文件不可用。"""
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.infrastructure.errors import DomainError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="含封面的离线 DSH 程序候选")
    parser.add_argument("--output", type=Path, required=True, help="验证区中的新目录")
    parser.add_argument(
        "--step",
        action="append",
        metavar="KEY:MS:FIELD",
        help="重复指定操作覆盖默认序列，可用 w+Shift:600:boost 或 80,120:200:view。默认 "
        + " ".join(_DEFAULT),
    )
    args = parser.parse_args()
    try:
        page, out = args.html.resolve(strict=True), args.output.resolve()
        if not page.is_relative_to(_ROOT) or not out.is_relative_to(_ROOT) or out.exists():
            parser.error("输入和输出必须位于验证区，输出目录不能已存在。")
        if not page.is_file() or page.suffix.lower() != ".html" or page.stat().st_size > 24 << 20:
            parser.error("请输入不超过 24 MiB 的 HTML 文件。")
        try:
            steps = _controls(args.step or _DEFAULT)
        except ValueError:
            parser.error("请使用 KEY:MS:FIELD 或 X,Y:MS:FIELD 指定操作。")
        return 0 if _replay(page.read_bytes(), steps, out) else 1
    except DomainError as exc:
        parser.error(exc.detail)
    except OSError:
        parser.error("无法读取输入或新建证据目录，请检查路径和权限。")


if __name__ == "__main__":
    raise SystemExit(main())
