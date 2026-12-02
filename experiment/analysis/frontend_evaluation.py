"""把阶段一实验汇总成前端只读的系统评估快照。

只读 experiment/runs 的 JSONL；不访问后端、数据库或 AgentArts。前端展示的是
离线实验指标，不是某个用户单次问诊的置信度。
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from analysis import metrics

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN = ROOT / "experiment" / "runs" / "families-5010ee30.jsonl"
DEFAULT_OUTPUT = ROOT / "frontend" / "src" / "data" / "system-evaluation.json"
ARM = "A-narr"


def build_snapshot(run_path: Path) -> dict[str, object]:
    records = metrics.dedupe(metrics.load(run_path))
    subset = [record for record in records if str(record.get("arm")) == ARM]
    if not subset:
        raise ValueError(f"{run_path} 中没有 {ARM} 实验臂")

    metric_specs = (
        (
            "clarification_trigger_consistency",
            "澄清触发一致性",
            "clarification",
            "同一病例的不同表述与 V1 是否保持相同的澄清触发状态",
        ),
        (
            "triage_consistency",
            "分诊一致性",
            "triage",
            "同一病例的不同表述与 V1 是否得到相同的分诊档位",
        ),
        (
            "department_consistency",
            "科室一致性",
            "department",
            "同一病例的不同表述与 V1 是否得到相同的首诊科室",
        ),
    )
    metric_rows = []
    for key, label, field, description in metric_specs:
        matched, comparable = metrics.consistency_counts(subset, field)
        metric_rows.append(
            {
                "key": key,
                "label": label,
                "value": matched / comparable if comparable else None,
                "comparable_pairs": comparable,
                "description": description,
            }
        )

    case_model_groups = {
        (str(record.get("model")), str(record.get("case_id"))) for record in subset
    }
    return {
        "title": "系统评估",
        "evaluated_at": date.today().isoformat(),
        "sample_size": len(subset),
        "case_model_groups": len(case_model_groups),
        "arm": ARM,
        "dataset": run_path.name,
        "models": sorted({str(record.get("model")) for record in subset}),
        "disclaimer": "离线实验指标，不代表单次问诊结果的准确率。",
        "metrics": metric_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    snapshot = build_snapshot(args.run)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
