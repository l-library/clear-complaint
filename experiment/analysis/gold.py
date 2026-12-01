"""金标准一致率（gold-accuracy）：模型输出对人工标注金标准的符合程度。

这个指标为什么来得晚：阶段一的整条验收链测的都是**一致性**，不是准确率——
变体对 V1（V2–V5 一致率），后端对 frozen_sample 的 expected_triage
（档位一致率门槛当时为 0.85，PR #67 换尺为金标准准确率后于 2026-12-01
重校准至 0.75，见 handoff/constraints.md）。而 expected_triage 本身是
阶段一模型输出的众数（tools.build_handoff）：如果整批模型输出带一个系统性
的档位偏置（如一律往门诊偏），偏置会原样进入「期望值」，一致性指标对它
结构性盲——V2–V5 与 V1 一致、后端与 consensus 一致，数字全绿，而两边可能
一起错。docs/narrative-layer.md 的 N5 测量同样只测两臂之间的一致率，测不出
对金标准的系统性偏离；该盲点由 issue #56 接走处理。金标准为三名工科生合议
标注（非临床背景），口径见 cases/ 签核记录。

口径：分母只算给出合法档位的格（澄清、解析失败、枚举外值不进分母），
与 analysis.narrative 的逐格一致同规则；科室一致按受控科室表面精确匹配，
金标准未带科室的例不计入分母。

用法：
    uv run python -m analysis.gold runs/families-5010ee30.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from analysis.metrics import dedupe, load

HERE = Path(__file__).resolve().parent.parent
TRIAGE_LEVELS = ("emergency", "clinic", "self_observe")


def _triage(record: dict[str, object]) -> str | None:
    # 与 metrics._triage 同口径：枚举外的值等于没有档位
    value = record.get("triage")
    return value if isinstance(value, str) and value in TRIAGE_LEVELS else None


def _department(record: dict[str, object]) -> str | None:
    value = record.get("department")
    return value if isinstance(value, str) and value != "" else None


def load_gold(path: Path) -> dict[str, dict[str, object]]:
    """cases/families.jsonl 的金标准：gold.triage 与 gold.department。"""
    return {
        str(row["case_id"]): row["gold"]
        for row in (
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if row.get("gold")
    }


def gold_agreement(
    records: list[dict[str, object]],
    gold: dict[str, dict[str, object]],
    field: str,
) -> tuple[int, int]:
    """对金标准的一致格数与可比对格数。分母只算给出该字段的格。"""
    pick = _triage if field == "triage" else _department
    matched = total = 0
    for record in records:
        case_gold = gold.get(str(record["case_id"]))
        if case_gold is None:
            continue
        expected = case_gold.get(field)
        if not isinstance(expected, str) or not expected:
            continue
        value = pick(record)
        if value is None:
            continue
        total += 1
        matched += int(value == expected)
    return matched, total


def _arms(records: list[dict[str, object]]) -> list[str]:
    return sorted({str(record["arm"]) for record in records})


def _models(records: list[dict[str, object]]) -> list[str]:
    return sorted({str(record["model"]) for record in records})


def agreement_table(records: list[dict[str, object]], gold: dict[str, dict[str, object]]) -> None:
    print("## 档位金标准一致率（分母：给出合法档位的格）\n")
    print("| 臂 | 模型 | 一致格 | 档位格 | 一致率 |")
    print("| --- | --- | --- | --- | --- |")
    for field in ("triage", "department"):
        label = "档位" if field == "triage" else "科室"
        if field == "department":
            print(f"\n## {label}金标准一致率（金标准带科室的格，受控表面精确匹配）\n")
            print("| 臂 | 一致格 | 可比对格 | 一致率 |")
            print("| --- | --- | --- | --- |")
        for arm in _arms(records):
            units = [record for record in records if str(record["arm"]) == arm]
            if field == "triage":
                for model in _models(records):
                    subset = [r for r in units if str(r["model"]) == model]
                    matched, total = gold_agreement(subset, gold, field)
                    print(f"| {arm} | {model} | {matched} | {total} | {matched / total:.3f} |")
            else:
                matched, total = gold_agreement(units, gold, field)
                print(f"| {arm} | {matched} | {total} | {matched / total:.3f} |")
        if field == "triage":
            matched, total = gold_agreement(records, gold, field)
            print(f"| 合并 | — | {matched} | {total} | {matched / total:.3f} |")


def tier_table(records: list[dict[str, object]], gold: dict[str, dict[str, object]]) -> None:
    """按金标准档位分解：系统性偏置在这里现形（clinic 档几乎全对，
    self_observe 档大面积打成 clinic）。"""
    print("\n## 按金标准档位分解（发现所在）\n")
    print("| 臂 | 金标准档位 | 一致 | 档位格 | 一致率 | 预测分布 |")
    print("| --- | --- | --- | --- | --- | --- |")
    for arm in _arms(records):
        units = [record for record in records if str(record["arm"]) == arm]
        for gold_tier in TRIAGE_LEVELS:
            subset = [
                record
                for record in units
                if str(gold.get(str(record["case_id"]), {}).get("triage")) == gold_tier
            ]
            tiered = [record for record in subset if _triage(record)]
            if not tiered:
                continue
            matched = sum(1 for record in tiered if _triage(record) == gold_tier)
            dist = Counter(_triage(record) for record in tiered)
            detail = "，".join(f"{tier} {dist[tier]}" for tier in TRIAGE_LEVELS if dist[tier])
            print(
                f"| {arm} | {gold_tier} | {matched} | {len(tiered)} | "
                f"{matched / len(tiered):.3f} | {detail} |"
            )


def confusion_table(records: list[dict[str, object]], gold: dict[str, dict[str, object]]) -> None:
    """金标准档位 × 预测档位的混淆表（两臂并池）：偏置的方向与规模一眼可见。"""
    cells: Counter[tuple[str, str]] = Counter()
    for record in records:
        value = _triage(record)
        if value is None:
            continue
        case_gold = gold.get(str(record["case_id"]))
        expected = case_gold.get("triage") if case_gold else None
        if not isinstance(expected, str):
            continue
        cells[(expected, value)] += 1
    print("\n## 混淆表（金标准 × 预测，两臂并池）\n")
    head = " | ".join(TRIAGE_LEVELS)
    print(f"| 金标准 \\ 预测 | {head} |")
    print(f"| --- | {'--- | ' * len(TRIAGE_LEVELS)}".rstrip())
    for gold_tier in TRIAGE_LEVELS:
        row = " | ".join(str(cells[(gold_tier, tier)]) for tier in TRIAGE_LEVELS)
        print(f"| {gold_tier} | {row} |")


def never_self_observe(
    records: list[dict[str, object]], gold: dict[str, dict[str, object]]
) -> list[str]:
    """金标准为 self_observe、而全部格中预测 self_observe 计数为 0 的例。"""
    never: list[str] = []
    for case_id, case_gold in gold.items():
        if case_gold.get("triage") != "self_observe":
            continue
        predicted = [
            record
            for record in records
            if str(record["case_id"]) == case_id and _triage(record) == "self_observe"
        ]
        if not predicted:
            never.append(case_id)
    return sorted(never)


def self_observe_table(
    records: list[dict[str, object]], gold: dict[str, dict[str, object]]
) -> None:
    print("\n## 金标准 self_observe 的逐例预测计数\n")
    so_cases = sorted(
        case_id for case_id, case_gold in gold.items() if case_gold.get("triage") == "self_observe"
    )
    for case_id in so_cases:
        units = [record for record in records if str(record["case_id"]) == case_id]
        tiered = [record for record in units if _triage(record)]
        hits = sum(1 for record in tiered if _triage(record) == "self_observe")
        print(f"- {case_id}：预测 self_observe {hits}/{len(tiered)} 档位格")
    never = never_self_observe(records, gold)
    print(f"- 从未 self_observe（全臂全模型全重复零命中）：{'、'.join(never) if never else '无'}")


def main(argv: list[str] | None = None) -> int:
    args_list = argv if argv is not None else sys.argv[1:]
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="+", help="族矩阵 run 文件")
    parser.add_argument(
        "--cases",
        default=str(HERE / "cases" / "families.jsonl"),
        help="带 gold 标注的病例文件",
    )
    args = parser.parse_args(args_list)

    gold = load_gold(Path(args.cases))
    if not gold:
        print(f"[error] {args.cases} 里没有 gold 标注")
        return 1
    records = dedupe([record for path in map(Path, args.runs) for record in load(path)])
    missing = {str(record["case_id"]) for record in records} - set(gold)
    if missing:
        print(f"[error] run 里有病例不在金标准里：{sorted(missing)}")
        return 1
    agreement_table(records, gold)
    tier_table(records, gold)
    confusion_table(records, gold)
    self_observe_table(records, gold)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
