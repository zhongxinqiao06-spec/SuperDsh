"""对本地验证目录中的历史主体合同重跑网格前规则。无模型、无制网、无审批副作用。"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from toolkits.studio_chat.craft_plan import validated_plan
from toolkits.studio_chat.craft_plan_checks import commitments
from toolkits.studio_chat.craft_preflight import propose_design
from toolkits.studio_chat.craft_targets import Structure
from toolkits.studio_chat.creative_session import Record
from toolkits.studio_chat.workspace import encode, sha

_VALIDATION = (
    Path(__file__).resolve().parents[4] / ".superdsh-work/web-admin-validation"
).resolve()


def _read(path: Path) -> Record:
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("非法验证输入")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("证据必须是 JSON 对象")
    return data


def _inspect(folder: Path) -> Record:
    job = _read(folder / "job.json")
    contract = _read(folder / "subject-contract.json")
    plan = validated_plan(contract["plan"])
    targets = Structure.model_validate(contract["structure"])
    if targets != Structure.model_validate(_read(folder / "core-targets.json")):
        raise ValueError("目标与冻结合同不一致")
    decision = folder / "subject-decision.json"
    if decision.exists() and _read(decision)["targets"] != sha(encode(contract)):
        raise ValueError("结构合同与原有回执不一致")
    brief = job["brief"]
    if not isinstance(brief, str) or not 1 <= len(brief) <= 4000:
        raise ValueError("缺少题意")
    claims = commitments(brief, plan)
    after, proposed, local = propose_design(brief, plan, targets, claims)
    if plan != contract["plan"] or targets.model_dump() != contract["structure"]:
        raise ValueError("输入已改变，请核对合同字段和原始证据")
    name = folder.name
    if (folder / "proof.json").exists():
        name = _read(folder / "proof.json").get("title", name)
    if not isinstance(name, str) or not re.fullmatch(r"[\w 。·《》-]{1,90}", name):
        name = folder.name
    candidate = {"plan": after, "structure": proposed.model_dump()}
    return {
        "case": folder.name,
        "title": name,
        "core": len(targets.forms),
        "claims": claims,
        "source": contract,
        "sourceSHA256": sha(encode(contract)),
        "candidate": candidate,
        "candidateSHA256": sha(encode(candidate)),
        **local,
        "modelReview": None,
        "approved": False,
        "meshStarted": False,
    }


def _summarize(cases: list[Record]) -> Record:
    return {
        "cases": len(cases),
        "originalCore": sum(r["core"] for r in cases),
        "beforeCases": sum(bool(r["before"]) for r in cases),
        "afterCases": sum(bool(r["after"]) for r in cases),
        "before": sum(len(r["before"]) for r in cases),
        "after": sum(len(r["after"]) for r in cases),
        "categories": dict(Counter(i["code"] for r in cases for i in r["before"])),
        "axisProposals": sum(len(r["axisProposals"]) for r in cases),
        "forkProposals": sum(len(r["forkProposals"]) for r in cases),
    }


def compare(source: Path, output: Path) -> Record:
    """目录必须位于仓库隔离的验证根内，不覆盖历史材料或此前的结果。"""
    source = source.resolve(strict=True)
    output = output.resolve()
    if (
        not all(p.is_relative_to(_VALIDATION) and p != _VALIDATION for p in (source, output))
        or source.is_relative_to(output)
        or output.is_relative_to(source)
        or output.exists()
    ):
        raise ValueError("请指定独立且未占用的验证输出目录")
    paths = sorted(p.parent for p in source.glob("*/subject-contract.json"))
    if not paths or any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", p.name) for p in paths):
        raise ValueError("缺少合法的对照工程")
    cases = [_inspect(p) for p in paths]
    totals = _summarize(cases)
    output.mkdir(parents=True)
    rows = [
        "# 主体结构预检对照",
        "",
        f"共 {len(cases)} 份历史结构方案、{totals['originalCore']} 个原始核心件。"
        f"静态提示从 {totals['before']} 条变为 {totals['after']} 条，涉及方案从 {totals['beforeCases']} 份变为 {totals['afterCases']} 份。",
        "",
        "下表只比较相同输入在自动提议前后的规则提示。未调用模型，未生成新网格。未触发提示的方案仍需独立审查。",
        "",
        "| 原稿及候选记录 | 修订前 | 换轴 | 拆分 | 待解 | 原有提示类型 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for case in cases:
        filename = case["case"] + ".json"
        (output / filename).write_bytes(encode(case))
        codes = "、".join(dict.fromkeys(r["code"] for r in case["before"])) or "—"
        rows.append(
            f"| [{case['title']}]({filename}) | {len(case['before'])} | "
            f"{len(case['axisProposals'])} | {len(case['forkProposals'])} | "
            f"{len(case['after'])} | {codes} |"
        )
    (output / "汇总.json").write_bytes(encode(totals))
    (output / "结构预检对照.md").write_text("\n".join(rows) + "\n", encoding="utf8")
    return totals


def main() -> None:
    """从本地旧合同生成待审候选，输出汇总计数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(compare(args.source, args.output), ensure_ascii=False))


if __name__ == "__main__":
    main()
