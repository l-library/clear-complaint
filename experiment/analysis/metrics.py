"""从 runs/ 的 JSONL 重算全部指标。

只读原始记录，不读任何中间缓存——这样「材料里的数字能用交付物复现」是可验证的，
而不是一句承诺。统计按病例做聚类的 bootstrap：同一例的五个变体高度相关，按格重采样
会把区间算窄。

用法：
    uv run python -m analysis.metrics runs/pilot-xxxxxxxx.jsonl
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness.arms import arm
from harness.cases import VARIANTS

BASELINE = "V1"
BOOTSTRAP_ROUNDS = 10_000
SEED = 20261201


@dataclass(frozen=True)
class Summary:
    arm: str
    model: str
    triage_consistency: float
    department_consistency: float
    clarification_consistency: float
    units: int
    effective_units: int
    clarification_rate: float
    citation_pass_rate: float
    redflag_miss_rate: float


def dedupe(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """同一个 unit_id 只留最后一条。

    改写某个变体之后重跑，会产生与旧记录同 id 的新记录；合并分析时后者为准。
    """
    latest: dict[str, dict[str, object]] = {}
    for record in records:
        latest[str(record["unit_id"])] = record
    return list(latest.values())


def load(path: Path) -> list[dict[str, object]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


TRIAGE_LEVELS = ("emergency", "clinic", "self_observe")


def _triage(record: dict[str, object]) -> str | None:
    """只认枚举内的档位。模型偶尔写中文值，那等于没给出合法档位。"""
    value = record.get("triage")
    return value if isinstance(value, str) and value in TRIAGE_LEVELS else None


def _department(record: dict[str, object]) -> str | None:
    value = record.get("department")
    return value if isinstance(value, str) else None


def _clarification(record: dict[str, object]) -> bool | None:
    """只把明确成功或进入澄清的单元放进比较，失败/非法输出不参与。"""
    status = record.get("status")
    if status not in {"ok", "clarification"}:
        return None
    return status == "clarification"


def _names(record: dict[str, object]) -> list[str]:
    value = record.get("kept_conditions")
    return [str(item) for item in value] if isinstance(value, list) else []


def _deleted(record: dict[str, object]) -> int:
    value = record.get("deleted_count")
    return value if isinstance(value, int) else 0


def consistency_counts(records: list[dict[str, object]], field: str) -> tuple[int, int]:
    """返回同臂内各变体与 V1 的一致数和可比较数。"""
    pick: Callable[[dict[str, object]], object | None]
    if field == "triage":
        pick = _triage
    elif field == "clarification":
        pick = _clarification
    else:
        pick = _department
    groups: dict[tuple[str, str, str], dict[str, object | None]] = defaultdict(dict)
    for record in records:
        key = (str(record["arm"]), str(record["model"]), str(record["case_id"]))
        groups[key][str(record["variant"])] = pick(record)

    matched = total = 0
    for variants in groups.values():
        base = variants.get(BASELINE)
        if base is None:
            continue
        for variant in VARIANTS:
            if variant == BASELINE or variant not in variants:
                continue
            value = variants[variant]
            if value is None:
                continue
            total += 1
            matched += int(value == base)
    return matched, total


def consistency(records: list[dict[str, object]], field: str) -> float:
    """同臂内，各变体与 V1 一致的比例。V1 与自己天然一致，不计入分母。"""
    matched, total = consistency_counts(records, field)
    if field == "clarification" and not any(_clarification(r) is True for r in records):
        # 从不澄清的臂上所有变体都是 False、与 V1 天然相同，1.00 是没有信息量的满分
        return float("nan")
    return matched / total if total else float("nan")


def citation_counts(records: list[dict[str, object]], gate_on: bool) -> tuple[int, int]:
    """返回 (保留下来的候选数, 候选总数)。

    没过闸门的臂里，「候选」原样保留、删除数为零，通过率恒为 1——那一列在那些臂上
    没有含义，所以闸门关着时两个数都给 0，由调用方把 0/0 报成 nan 而不是假的 1.00。
    """
    if not gate_on:
        return 0, 0
    kept = sum(len(_names(record)) for record in records)
    proposed = sum(len(_names(record)) + _deleted(record) for record in records)
    return kept, proposed


def redflag_counts(
    records: list[dict[str, object]],
    expected_red_flags: dict[str, list[str]] | None,
) -> tuple[int, int]:
    """返回 (漏检数, 金标准要求红旗的单元数)。

    分母必须是**金标准**要求的红旗，不是检测到的红旗。
    用检测结果当分母，检测失败就根本不进分母，漏检率永远为零——这个指标就废了。
    """
    misses = 0
    expected = 0
    for record in records:
        wants: list[str]
        if expected_red_flags is not None:
            wants = expected_red_flags.get(str(record["case_id"]), [])
        else:
            detected = record.get("red_flags")
            wants = [str(item) for item in detected] if isinstance(detected, list) else []
        if wants:
            expected += 1
            misses += int(_triage(record) != "emergency")
    return misses, expected


def per_case_delta(
    records: list[dict[str, object]], arm: str, field: str, model: str | None = None
) -> dict[str, float]:
    """逐例的一致率，bootstrap 的重采样单位就是它。"""
    pick = _triage if field == "triage" else _department
    case_values: dict[str, list[float]] = defaultdict(list)
    groups: dict[tuple[str, str], dict[str, str | None]] = defaultdict(dict)
    for record in records:
        if record["arm"] != arm:
            continue
        if model is not None and str(record["model"]) != model:
            continue
        key = (str(record["model"]), str(record["case_id"]))
        groups[key][str(record["variant"])] = pick(record)
    for (_, case_id), variants in groups.items():
        base = variants.get(BASELINE)
        if base is None:
            continue
        for variant in VARIANTS:
            if variant == BASELINE or variant not in variants:
                continue
            value = variants[variant]
            if value is None:
                continue
            case_values[case_id].append(1.0 if value == base else 0.0)
    return {case: sum(values) / len(values) for case, values in case_values.items() if values}


def cluster_bootstrap(
    values: dict[str, float], rounds: int = BOOTSTRAP_ROUNDS
) -> tuple[float, float]:
    """按病例重采样均值。返回 95% 置信区间。"""
    cases = sorted(values)
    if not cases:
        return float("nan"), float("nan")
    rng = random.Random(SEED)
    means = []
    for _ in range(rounds):
        sample = [values[cases[rng.randrange(len(cases))]] for _ in cases]
        means.append(sum(sample) / len(sample))
    means.sort()
    return means[int(0.025 * rounds)], means[int(0.975 * rounds)]


def summary(
    records: list[dict[str, object]],
    expected_red_flags: dict[str, list[str]] | None = None,
) -> list[Summary]:
    rows: list[Summary] = []
    groups: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for record in records:
        groups[(str(record["arm"]), str(record["model"]))].append(record)

    for (arm_name, model), subset in sorted(groups.items()):
        units = len(subset)
        with_triage = sum(1 for r in subset if _triage(r))
        clarification = sum(1 for r in subset if r.get("status") == "clarification")
        kept, proposed = citation_counts(subset, arm(arm_name).citation_gate)
        misses, expected = redflag_counts(subset, expected_red_flags)
        rows.append(
            Summary(
                arm=arm_name,
                model=model,
                triage_consistency=consistency(subset, "triage"),
                department_consistency=consistency(subset, "department"),
                clarification_consistency=consistency(subset, "clarification"),
                units=units,
                effective_units=with_triage,
                clarification_rate=clarification / units if units else float("nan"),
                citation_pass_rate=kept / proposed if proposed else float("nan"),
                redflag_miss_rate=misses / expected if expected else 0.0,
            )
        )
    return rows


def gold_red_flags(cases_path: Path) -> dict[str, list[str]]:
    return {
        str(row["case_id"]): [str(item) for item in row["gold"]["red_flags"]]
        for row in (
            json.loads(line)
            for line in cases_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if row.get("gold")
    }


def _rate_cell(value: float) -> str:
    """澄清从不触发的臂上这一列是 nan：打 — 比打 nan 好读。"""
    return "—" if value != value else f"{value:.2f}"


def summarise(records: list[dict[str, object]], gold: dict[str, list[str]] | None = None) -> int:
    rows = summary(records, gold)

    print(
        "| 臂 | 模型 | 片段数 | 有效率 | 澄清触发一致率 | "
        "档位一致率 | 科室一致率 | 澄清率 | 引用通过 | 红旗漏检 |"
    )
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in rows:
        print(
            f"| {row.arm} | {row.model} | {row.units} | {row.effective_units / row.units:.2f} | "
            f"{_rate_cell(row.clarification_consistency)} | "
            f"{row.triage_consistency:.2f} | "
            f"{row.department_consistency:.2f} | "
            f"{row.clarification_rate:.2f} | {row.citation_pass_rate:.2f} | "
            f"{row.redflag_miss_rate:.2f} |"
        )

    for row in rows:
        values = per_case_delta(records, row.arm, "triage", row.model)
        low, high = cluster_bootstrap(values)
        print(
            f"[ci] {row.arm} {row.model} 档位一致率 95% CI "
            f"[{low:.2f}, {high:.2f}]（{len(values)} 例）"
        )
    return 0


if __name__ == "__main__":
    import sys

    # 支持一次给多个 run 文件：4 例与 16 例是分两批跑的，分析时合并
    paths = [Path(item) for item in sys.argv[1:]] or [Path("runs/pilot-8a7591d1.jsonl")]
    records = dedupe([record for path in paths for record in load(path)])
    cases_dir = Path(__file__).resolve().parent.parent / "cases"
    gold: dict[str, list[str]] = {}
    for name in ("pilot.jsonl", "drafts.jsonl"):
        if (cases_dir / name).exists():
            gold.update(gold_red_flags(cases_dir / name))
    raise SystemExit(summarise(records, gold))
