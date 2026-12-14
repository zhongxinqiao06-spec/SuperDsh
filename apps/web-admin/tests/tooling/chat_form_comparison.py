"""离线复算独立创作案例的剪影与遮挡，保留同题对照图，不读取模型配置。"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat.art_similarity import reference_distance
from toolkits.studio_chat.craft_silhouette import silhouette
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.media import image_view
from toolkits.studio_chat.media_decode import MAX_BYTES, decode_image
from toolkits.studio_chat.scene_geometry import expand_arrays
from toolkits.studio_chat.scene_occlusion import occlusion_report
from toolkits.studio_chat.workspace import encode, sha

_ROOT = Path(__file__).resolve().parents[4]
_VALIDATION = (_ROOT / ".superdsh-work/web-admin-validation").resolve()
_WIDTH, _HEIGHT = 360, 210
_MIN_AREA = 12


def _input(path: Path, limit: int = MAX_BYTES) -> bytes:
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"输入越界或超过读取上限 {path.name}")
    return path.read_bytes()


def _read(folder: Path, filename: str) -> Record:
    value = json.loads(_input(folder / filename))
    if not isinstance(value, dict):
        raise ValueError(f"{filename} 需要 JSON 对象")
    return value


def _write(destination: Path, data: bytes) -> None:
    if destination.resolve() != destination or destination.is_symlink():
        raise ValueError("不允许通过链接覆盖其他文件")
    # 只替换固定名称的交付物。原文件即使有硬链接也不就地改写。
    temp = destination.with_name(destination.name + ".part")
    with temp.open("xb") as target:
        target.write(data)
    temp.replace(destination)


def _measure(spec: Record, ids: set[str]) -> Record:
    rows = occlusion_report(spec, ids, width=_WIDTH, height=_HEIGHT)["objects"]
    selected = [r for r in rows if r["projected"] >= _MIN_AREA]
    area = sum(r["projected"] for r in selected)
    light = sum(r["transmission"] * r["projected"] for r in selected)
    return {
        "count": len(selected),
        "pixels": area,
        "effective": round(light / area, 6) if area else None,
        "underTenPercent": [r["id"] for r in selected if r["transmission"] < 0.1],
        "parts": selected,
    }


def _visibility(hero: Record, full: Record) -> Record:
    hero_instances = expand_arrays(hero)["objects"]
    world_instances = expand_arrays(full)["objects"]
    if not isinstance(hero_instances, list) or not isinstance(world_instances, list):
        raise ValueError("缺少几何实例列表")
    ids = {part["id"] for part in hero_instances}
    # 最终动画、镜头和材质可能已变。用同一份定稿去掉环境几何和水面，隔离外部遮挡。
    isolated = {
        **full,
        "arrays": [],
        "effects": {},
        "objects": [p for p in world_instances if p["id"] in ids],
        "motions": [
            {**motion, "objects": [i for i in motion["objects"] if i in ids]}
            for motion in full.get("motions", [])
            if ids.intersection(motion["objects"])
        ],
    }
    alone = _measure(isolated, ids)
    all_parts = _measure(full, ids)
    if {p["id"]: p["projected"] for p in alone["parts"]} != {
        p["id"]: p["projected"] for p in all_parts["parts"]
    }:
        raise ValueError("移除环境后主体几何投影发生变化，不能比较")
    fraction = alone["effective"]
    return {
        "instances": len(ids),
        "calibrated": _measure({**hero, "effects": {}}, ids),
        "isolated": alone,
        "full": all_parts,
        "selfLoss": round(1 - fraction, 6) if fraction is not None else None,
        "environmentLoss": round(fraction - all_parts["effective"], 6)
        if fraction is not None
        else None,
    }


def _sample(
    folder: Path, dest: Path, image_name: str, raw: bytes | None, window: list[float]
) -> Record:
    hero = _read(folder, "calibrated.json")["spec"]
    full = _read(folder, "master.json")["spec"]
    pixels = _input(folder / "view-0.png")
    with decode_image(pixels):
        pass
    if (folder / "delivery.json").exists():
        delivery = _read(folder, "delivery.json")
        view_names = delivery["interaction"]["viewNames"]
        if (
            sha(encode(full)) != delivery["project"]
            or not view_names
            or sha(pixels) != delivery["views"][view_names[0]]
        ):
            raise ValueError(f"{folder.name} 的主图或定稿摘要未通过")
    result: Record = {
        "image": "comparison-images/" + image_name,
        "imageSHA256": sha(pixels),
        "heroSHA256": sha(encode(hero)),
        "masterSHA256": sha(encode(full)),
        "visibility": _visibility(hero, full),
    }
    if raw is not None:
        result["distance"] = reference_distance(raw, pixels)
        result["silhouette"] = silhouette(image_view(raw, max_side=1152), window, hero)
    _write(dest / result["image"], pixels)
    return result


def _number(number: float | None, fmt: str = ".4f") -> str:
    return format(number, fmt) if number is not None else "—"


def _difference(old: Record, new: Record) -> Record:
    """本轮减上轮。透光量差值以比例记录，显示时换算为百分点。"""
    delta: Record = {}
    for field in ("calibrated", "isolated", "full"):
        before = old["visibility"][field]["effective"]
        after = new["visibility"][field]["effective"]
        delta[field] = None if before is None or after is None else round(after - before, 6)
    if "distance" in new:
        delta["distance"] = {k: new["distance"][k] - v for k, v in old["distance"].items()}
        if old["silhouette"] and new["silhouette"]:
            delta["error"] = round(new["silhouette"]["error"] - old["silhouette"]["error"], 5)
    return delta


def _md(value: str) -> str:
    return re.sub(r"([\\|*_`\[\]#<>])", r"\\\1", html.escape(" ".join(value.split())))


def _case(case: Record) -> list[str]:
    samples = [("本轮", case["current"])]
    lines = [
        "## " + _md(case["title"]) + "（" + _md(case["key"]) + "）",
        "",
        "> " + _md(case["brief"]),
        "",
    ]
    if "baseline" in case:
        samples.insert(0, ("上轮", case["baseline"]))
        lines += [
            "| 上轮主图 | 本轮主图 |",
            "|---|---|",
            "| " + " | ".join(f"![{tag}]({item['image']})" for tag, item in samples) + " |",
            "",
        ]
    else:
        lines += ["新题材，仅有本轮作品。", "", f"![本轮主图]({case['current']['image']})", ""]
    if case.get("referenceSHA256"):
        lines += [
            f"测量窗为 {case['window']}，坐标基于 1200 × 700 画板。",
            "",
            "| 稿件 | 剪影误差 ↓ | 主体面积比 | 布局 | 调色 | 对比 | 总偏差 ↓ |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for tag, item in samples:
            shape = item["silhouette"]
            fields = [
                shape.get("error"),
                shape.get("areaRatio"),
                *(item["distance"][k] for k in ("layout", "palette", "contrast", "total")),
            ]
            lines.append(f"| {tag} | " + " | ".join(_number(v) for v in fields) + " |")
        lines.append("")
    lines += [
        "| 稿件 | 主体计入 / 全部 | 校准稿可见率 | 同机位独立 | 整景 | 自遮挡损失 | 环境损失 | 严重遮挡件 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for tag, item in samples:
        v = item["visibility"]
        values = [v[k]["effective"] for k in ("calibrated", "isolated", "full")] + [
            v["selfLoss"],
            v["environmentLoss"],
        ]
        lines.append(
            f"| {tag} | {v['full']['count']} / {v['instances']} | "
            + " | ".join(_number(f, ".1%") for f in values)
            + f" | {len(v['full']['underTenPercent'])} |"
        )
    if "delta" in case:
        delta = case["delta"]
        notes = [
            f"{label}可见率变化 {delta[key] * 100:+.1f} 个百分点"
            for key, label in (("isolated", "同机位独立"), ("full", "整景"))
            if delta[key] is not None
        ]
        if "distance" in delta:
            notes.append(f"主图总偏差变化 {delta['distance']['total']:+.4f}")
        if "error" in delta:
            notes.append(f"剪影误差变化 {delta['error']:+.4f}")
        if notes:
            lines += ["", "本轮相较上轮，" + "，".join(notes) + "。"]
    return [*lines, ""]


def compare(baseline: Path, current: Path, reference: Path, output: Path) -> Record:
    """仅比较两个验证目录中按目录名匹配且题意、参考摘要相同的案例。"""
    baseline, current, reference = (p.resolve(strict=True) for p in (baseline, current, reference))
    output = output.resolve()
    for p in (baseline, current, output):
        if not p.is_relative_to(_VALIDATION) or p == _VALIDATION:
            raise ValueError("工程或输出目录必须在独立验证目录中")
    if output.is_relative_to(current) or output.is_relative_to(baseline):
        raise ValueError("禁止在输入作品目录中写入")
    images = output / "comparison-images"
    if images.resolve() != images or any(p.is_relative_to(images) for p in (current, baseline)):
        raise ValueError("图片输出目录异常")
    images.mkdir(parents=True, exist_ok=True)
    cases: list[Record] = []
    for folder in sorted(current.iterdir()):
        if not folder.is_dir():
            continue
        if folder.resolve() != folder:
            raise ValueError("不允许从链接读取案例")
        job = _read(folder, "job.json")
        digest = job["referenceSHA256"]
        raw = None
        window = []
        if digest:
            raw = _input(reference)
            if sha(raw) != digest:
                raise ValueError("原始参考图摘要与任务不符")
            saved = (
                _read(folder, "silhouette.json") if (folder / "silhouette.json").exists() else {}
            )
            window = saved.get("window") or _read(folder, "lens-1.json")["result"]["rect"]
        key = folder.name
        title = _read(folder, "chosen.json")["title"]
        case: Record = {
            "key": key,
            "title": title,
            "brief": job["brief"],
            "referenceSHA256": digest,
            "window": window,
        }
        old = baseline / key
        if old.is_dir():
            if old.resolve() != old or old.name != key:
                raise ValueError("基准路径异常")
            previous = _read(old, "job.json")
            if previous["brief"] != job["brief"] or previous["referenceSHA256"] != digest:
                raise ValueError(f"{key} 前后两版任务不一致")
            case["baseline"] = _sample(old, output, f"{len(cases) + 1:02}-before.png", raw, window)
        case["current"] = _sample(folder, output, f"{len(cases) + 1:02}-after.png", raw, window)
        if "baseline" in case:
            case["delta"] = _difference(case["baseline"], case["current"])
        cases.append(case)
    if not cases:
        raise ValueError("当前目录没有可比作品")
    summary = {"projection": [_WIDTH, _HEIGHT], "minimumPixels": _MIN_AREA, "cases": cases}
    lines = [
        "# 主图与几何实测对照",
        "",
        f"本轮共 {len(cases)} 组，其中 {sum('baseline' in case for case in cases)} 组沿用上轮题意与参考输入。图片为各自的主机位原图。",
        "",
        "## 读数说明",
        "",
        "- 剪影误差为 1 减交并比。原始参考图按创作流程缩至最长边 1152，再用本轮同一窗口提取剪影，与两版校准稿主体投影分别比较。面积比为主体投影面积除以估算的参考剪影面积，接近 1 仅表示面积接近。剪影为近似分割，可能包含背景或漏掉透明边缘。",
        "- 主图总偏差为原始参考图与主图的布局、调色和对比三项差异之和，越低表示统计分布更接近。无图题材不计算这些分数。",
        f"- 遮挡检查按 {_WIDTH} × {_HEIGHT} 光栅逐件测量，剔除画幅内投影不足 {_MIN_AREA} 像素的实例。可见率为到每件首层表面的累计透光量之和除以各自孤立投影像素总和。重叠的部件分别计入。严重遮挡指整景中该件可见率不足 10%。无可靠样本用横线表示。",
        "- 校准稿移除水面后独立测量。定稿固定主机位、姿态和材质，分别测量仅有主体时及加入布景与水面后的可见率。自遮挡损失为 1 减同机位独立可见率，环境损失为同机位独立值减整景值。环境损失可能来自正常浸水、玻璃和前景遮挡。",
        "- 两次生成的部件拆分、形状和取景可能不同，遮挡变化不能直接等同于画质提升。仅测首帧几何，未评价自然运动或美术完成度。详见 [逐件数据](comparison.json)。",
        "",
    ]
    for case in sorted(
        cases, key=lambda row: (not row["referenceSHA256"], "baseline" not in row, row["key"])
    ):
        lines.extend(_case(case))
    _write(
        output / "comparison.json",
        json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False).encode(),
    )
    _write(output / "前后对照.md", "\n".join(lines).encode())
    return summary


def main() -> None:
    """命令行入口。路径均由调用者显式提供。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "current", "reference", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    records = compare(args.baseline, args.current, args.reference, args.output)
    print(f"已生成 {len(records['cases'])} 组对照")


if __name__ == "__main__":
    main()
