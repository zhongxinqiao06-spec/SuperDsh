"""按原题匹配前后两版工程，复算静止姿态的装配间距。离线运行，不访问模型或用户配置。"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from tooling.chat_form_comparison import _VALIDATION, _md, _read, _write
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.scene_contacts import contact_report, joint_gaps
from toolkits.studio_chat.scene_geometry import expand_arrays
from toolkits.studio_chat.workspace import encode, sha

type Pair = tuple[str, str]
_TOLERANCE = 0.005
_FIELDS = (
    "planned",
    "direct",
    "resolved",
    "unverified",
    "verified",
    "satisfied",
    "instancePairs",
    "overTolerance",
    "fitPairs",
    "fitBefore",
    "fitAfter",
)


def _pair(value: object) -> Pair:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(isinstance(key, str) and key for key in value)
        or value[0] == value[1]
    ):
        raise ValueError("连接需要两个不同的非空实例 ID")
    return value[0], value[1]


def _ends(item: Record) -> Pair:
    return _pair([item["child"], item["parent"]])


def _fit(folder: Path, name: str) -> dict[Pair, float]:
    rows = _read(folder, name)["joints"]
    values = {_ends(r): float(r["relative"]) for r in rows}
    if len(values) != len(rows) or any(v < 0 or not math.isfinite(v) for v in values.values()):
        raise ValueError(f"{folder.name} 接合记录出现重复或间距非法")
    return values


def _plan(folder: Path) -> list[Pair] | None:
    sources = [
        f"assembly-plan-{i}.json"
        for i in range(1, 5)
        if (folder / f"assembly-plan-{i}.json").exists()
    ]
    if len(sources) > 1:
        raise ValueError("同一工程出现多个通过的装配图")
    if sources:
        members = _read(folder, sources[0])["result"]["members"]
        return [_pair([m["id"], m["parent"]]) for m in members if m.get("joint") == "touch"]
    if (folder / "joint-audit.json").exists():
        return [_pair(r) for r in _read(folder, "joint-audit.json")["planned"]]
    if (folder / "assembly-unavailable.json").exists():
        return None
    raise ValueError(f"{folder.name} 缺少原始装配图和计划关系")


def _links(folder: Path, plan: list[Pair], fitted: dict[Pair, float]) -> tuple[str, list[Record]]:
    if (folder / "identity-final.json").exists():
        identity = _read(folder, "identity-final.json")
        records = identity["links"]
        if [_ends(r) for r in records] != plan:
            raise ValueError(f"{folder.name} 冻结身份与原始装配图不符")
        pairs = [_pair(p) for row in records for p in row["instances"]]
        if pairs != [_pair(p) for p in identity["pairs"]]:
            raise ValueError(f"{folder.name} 身份明细与实例列表不符")
        return "identity", records
    if (folder / "identity.json").exists() or not set(fitted) <= set(plan):
        raise ValueError(f"{folder.name} 缺少定稿身份复查")
    return "sameId", [
        {
            "child": a,
            "parent": b,
            "status": "direct" if (a, b) in fitted else "unverified",
            "instances": [[a, b]] if (a, b) in fitted else [],
            "reason": "" if (a, b) in fitted else "旧稿无同名接合记录",
        }
        for a, b in plan
    ]


def _ids(spec: Record) -> set[str]:
    objects = expand_arrays(spec)["objects"]
    if not isinstance(objects, list):
        raise ValueError("缺少实例清单")
    return {o["id"] for o in objects}


def _measure(full: Record, hero: Record, links: list[Record]) -> list[Record]:
    # 同名布景不能代替已删除的主体。任一分拆实例丢失时不计整条设计关系。
    allowed = _ids(hero) & _ids(full)
    pairs: list[Pair] = []
    for row in links:
        members = [_pair(r) for r in row["instances"]]
        if row["status"] not in {"direct", "resolved", "unverified"} or (
            (row["status"] == "unverified") == bool(members)
        ):
            raise ValueError("关系状态与实例数量不一致")
        if row["status"] == "direct" and members != [_ends(row)]:
            raise ValueError("同名关系不能替换成其他实例")
        if any(not set(pair) <= allowed for pair in members):
            row.update(status="unverified", reason="定稿中缺件", instances=[])
            continue
        pairs.extend(members)
    if len(pairs) != len(set(pairs)) or len(pairs) > 32:
        raise ValueError("重复连接或超出接合预算")
    if not pairs:
        return []
    parts = contact_report(full, {key for pair in pairs for key in pair})["parts"]
    size = {item["id"]: item["size"] for item in parts}
    result: list[Record] = []
    for (child, parent), gap in zip(pairs, joint_gaps(full, pairs), strict=True):
        span = max(1e-6, min(size[child], size[parent]))
        ratio = gap / span
        result.append(
            dict(
                child=child,
                parent=parent,
                gap=gap,
                scale=span,
                relative=ratio,
                over=ratio > _TOLERANCE,
            )
        )
    return result


def _sample(folder: Path) -> Record:
    project = _read(folder, "directed.json")["project"]
    spec = project["spec"]
    digest = sha(encode(spec))
    if (folder / "delivery.json").exists() and digest != _read(folder, "delivery.json")["project"]:
        raise ValueError(f"{folder.name} 最终工程摘要与交付不符")
    calibrated = _read(folder, "calibrated.json")
    hero = calibrated["spec"]
    if "sceneSHA256" in calibrated and calibrated["sceneSHA256"] != sha(encode(hero)):
        raise ValueError(f"{folder.name} 校准稿摘要不符")
    plan = _plan(folder)
    if plan is not None and len(plan) != len(set(plan)):
        raise ValueError(f"{folder.name} 存在重复的设计关系")
    before = _fit(folder, "fit-before.json")
    after = _fit(folder, "fit-result.json")
    common = sorted(before.keys() & after.keys())
    source, links = _links(folder, plan or [], after)
    measured = _measure(spec, hero, links)
    over = {_ends(row) for row in measured if row["over"]}
    for row in links:
        checks = [_pair(p) not in over for p in row["instances"]]
        row["withinTolerance"] = all(checks) if checks else None
        row["overCount"] = checks.count(False)
    counts = {
        "planned": len(links),
        "verified": sum(bool(row["instances"]) for row in links),
        "satisfied": sum(row["withinTolerance"] is True for row in links),
        "instancePairs": len(measured),
        "overTolerance": len(over),
        "fitPairs": len(common),
        "fitBefore": sum(before[p] > _TOLERANCE for p in common),
        "fitAfter": sum(after[p] > _TOLERANCE for p in common),
        **{
            tag: sum(row["status"] == tag for row in links)
            for tag in ("direct", "resolved", "unverified")
        },
    }
    return {
        "counts": counts,
        "source": source,
        "hasPlan": plan is not None,
        "sceneSHA256": digest,
        "title": project["title"],
        "links": links,
        "joints": measured,
        "fitIntersection": [
            dict(child=p[0], parent=p[1], before=before[p], after=after[p]) for p in common
        ],
        "onlyBefore": sorted(before.keys() - after.keys()),
        "onlyAfter": sorted(after.keys() - before.keys()),
    }


def _total(samples: list[Record]) -> Record:
    return {
        "cases": len(samples),
        "withPlan": sum(r["hasPlan"] for r in samples),
        **{name: sum(sample["counts"][name] for sample in samples) for name in _FIELDS},
    }


def _line(label: str, c: Record) -> str:
    return (
        f"| {label} | {c['verified']} / {c['planned']} | {c['direct']} | {c['resolved']} | "
        f"{c['unverified']} | {c['satisfied']} | {c['fitBefore']} → {c['fitAfter']} "
        f"（{c['fitPairs']} 对） | {c['overTolerance']} / {c['instancePairs']} |"
    )


def _markdown(data: Record) -> str:
    lines = [
        "# 设计关系与实际接合复测",
        "",
        "- 设计关系只统计装配图明确要求接触的子件与父件。两版均优先核对冻结身份，包括改名、拆分和阵列。没有身份记录的旧稿只取接合记录中同名的两端。合并、缺失、冲突和未核实的关系不计达标。没有有效装配图的案例无法评估覆盖率。",
        "- 一条设计关系可能对应多对实例。只有全部可复测且都在容差内，这条设计关系才计入达标。身份映射本身仍可能有语义错误。",
        "- 接合前后仅比较同一版两次记录中均有的实例对。定稿从实际镜头工程的静止网格重测表面间隙上界，除以较小件的尺度。比值超过 0.5% 记为超差。接合记录有舍入，定稿用未舍入比值。未测穿插和运动期间的接触。",
        "- 跨版本按目录名、题意与参考摘要对齐。造型和部件拆分可能不同，不能把两版总数的差值当作修好的零件数。详见[逐条数据](connections.json)。",
        "",
        "| 题材和版本 | 可核验 / 计划 | 同名 | 映射 | 未核验 | 达标设计条数 | 本版接合前后超差 | 定稿超差 / 实例对 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    totals = data["totals"]
    for key, name in (
        ("baseline", "上轮同题"),
        ("pairedCurrent", "本轮同题"),
        ("current", "本轮全部"),
    ):
        lines.append(_line(f"{name}（{totals[key]['cases']} 组）", totals[key]))
    details = ["", "## 定稿超差和可比范围", ""]
    for case in data["cases"]:
        name = _md(case["title"]) + "（" + _md(case["key"]) + "）"
        if "baseline" in case:
            lines.append(_line(name + " 上轮", case["baseline"]["counts"]))
            scope = (
                "两版拆分或可测集合不同"
                if not case["samePairSet"]
                else "两版可测 ID 集合相同，几何可能不同"
            )
        else:
            scope = "仅有本轮"
        current = case["current"]
        lines.append(_line(name + " 本轮", current["counts"]))
        issues = [
            _md(row["child"])
            + " → "
            + _md(row["parent"])
            + f"（{row['overCount']} / {len(row['instances'])} 对超差）"
            for row in current["links"]
            if row["overCount"]
        ]
        result = (
            "超差集中在 " + "、".join(issues)
            if issues
            else ("可测范围内无超差" if current["joints"] else "无可测实例")
        )
        if not current["hasPlan"]:
            result = "缺少有效设计图"
        details.append(f"- {name}，{scope}。本轮{result}。")
    return "\n".join([*lines, *details, ""])


def compare(baseline: Path, current: Path, output: Path) -> Record:
    """只读两个独立验证目录。按任务与参考摘要配对，拒绝写回输入和跨链接访问。"""
    baseline, current = (p.resolve(strict=True) for p in (baseline, current))
    output = output.resolve()
    if any(
        p == _VALIDATION or not p.is_relative_to(_VALIDATION) for p in (baseline, current, output)
    ):
        raise ValueError("必须使用独立验证目录")
    if any(output.is_relative_to(p) or p.is_relative_to(output) for p in (baseline, current)):
        raise ValueError("输出目录不能与输入目录重叠")
    cases: list[Record] = []
    for folder in sorted(current.iterdir()):
        if not folder.is_dir():
            continue
        if folder.resolve() != folder:
            raise ValueError("不允许从链接读取案例")
        if folder.name == "comparison-images" and not (folder / "job.json").exists():
            continue
        job = _read(folder, "job.json")
        key = folder.name
        current_sample = _sample(folder)
        case: Record = {"key": key, "title": current_sample["title"], "current": current_sample}
        old = baseline / key
        if old.is_dir():
            if old.resolve() != old:
                raise ValueError("基准目录跳转异常")
            previous = _read(old, "job.json")
            if any(previous[field] != job[field] for field in ("brief", "referenceSHA256")):
                raise ValueError(f"{key} 两版任务不一致")
            case["baseline"] = _sample(old)
            case["samePairSet"] = {_ends(r) for r in case["baseline"]["joints"]} == {
                _ends(r) for r in current_sample["joints"]
            }
        cases.append(case)
    if not cases:
        raise ValueError("缺少可复测工程")
    paired = [r for r in cases if "baseline" in r]
    totals = {
        "baseline": _total([r["baseline"] for r in paired]),
        "pairedCurrent": _total([r["current"] for r in paired]),
        "current": _total([r["current"] for r in cases]),
    }
    data = {"tolerance": _TOLERANCE, "cases": cases, "totals": totals}
    output.mkdir(parents=True, exist_ok=True)
    _write(
        output / "connections.json",
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False).encode(),
    )
    _write(output / "连接对照.md", _markdown(data).encode())
    return data


def main() -> None:
    """命令行仅接受本地验证目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "current", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    report = compare(args.baseline, args.current, args.output)
    print(json.dumps(report["totals"], ensure_ascii=False))


if __name__ == "__main__":
    main()
