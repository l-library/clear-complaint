"""把阶段一实验汇总成前端只读的系统评估快照。

只读 experiment/runs 的 JSONL；不访问后端、数据库或 AgentArts。前端展示的是
离线实验指标，不是某个用户单次问诊的置信度。

快照里的 evaluated_at 是**数据产出**的日期，不是这份快照生成的日期：卡片把它当作
数据日期展示，写成生成日会让读者以为指标比数据新。
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date
from pathlib import Path

from analysis import metrics
from harness.arms import arm

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUN = ROOT / "experiment" / "runs" / "families-5010ee30.jsonl"
DEFAULT_OUTPUT = ROOT / "frontend" / "src" / "data" / "system-evaluation.json"
ARM = "A-narr"


def _run_date(run_path: Path) -> str:
    """数据产出的日期：先问 git，取不到再退回文件修改时间。

    浅克隆、worktree 或未纳入版本控制的 run 文件上 git 给不出日期，mtime 是此刻
    唯一能拿到的事实。
    """
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ad", "--date=short", "--", str(run_path.resolve())],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except OSError, subprocess.CalledProcessError:
        pass
    else:
        stamp = result.stdout.strip()
        if stamp:
            return stamp
    return date.fromtimestamp(run_path.stat().st_mtime).isoformat()


def build_snapshot(run_path: Path, evaluated_at: str | None = None) -> dict[str, object]:
    records = metrics.dedupe(metrics.load(run_path))
    subset = [record for record in records if str(record.get("arm")) == ARM]
    if not subset:
        raise ValueError(f"{run_path} 中没有 {ARM} 实验臂")

    consistency_specs = (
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
    metric_rows: list[dict[str, object]] = []
    for key, label, field, description in consistency_specs:
        matched, comparable = metrics.consistency_counts(subset, field)
        metric_rows.append(
            {
                "key": key,
                "label": label,
                "value": matched / comparable if comparable else None,
                "comparable_pairs": comparable,
                "denominator_label": f"{comparable} 对表述",
                "description": description,
            }
        )

    kept, proposed = metrics.citation_counts(subset, arm(ARM).citation_gate)
    metric_rows.append(
        {
            "key": "citation_pass_rate",
            "label": "引用通过率",
            "value": kept / proposed if proposed else None,
            "comparable_pairs": proposed,
            "denominator_label": f"{kept}/{proposed} 条候选保留",
            "description": "候选经引用门后保留下来的比例（被删掉的会被判为无依据）",
        }
    )

    rows = metrics.summary(subset)
    units = sum(row.units for row in rows)
    effective_units = sum(row.effective_units for row in rows)
    metric_rows.append(
        {
            "key": "effective_rate",
            "label": "有效率",
            "value": effective_units / units if units else None,
            "comparable_pairs": units,
            "denominator_label": f"{effective_units}/{units} 次运行给出结论",
            "description": "给出结论而没有停在追问的比例，部分表述变体按设计会进澄清",
        }
    )

    case_model_groups = {
        (str(record.get("model")), str(record.get("case_id"))) for record in subset
    }
    return {
        "title": "系统评估",
        "evaluated_at": evaluated_at if evaluated_at is not None else _run_date(run_path),
        "sample_size": len(subset),
        "case_model_groups": len(case_model_groups),
        "arm": ARM,
        "dataset": run_path.name,
        "models": sorted({str(record.get("model")) for record in subset}),
        "disclaimer": "这五项衡量同一病例换种说法后结论是否稳定；"
        "样本是 20 个病例 × 5 种表述 × 2 个模型。",
        "metrics": metric_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    parser.add_argument(
        "--evaluated-at",
        default=None,
        help="数据日期（YYYY-MM-DD）；缺省从 run 文件的 git 历史或 mtime 推断",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    snapshot = build_snapshot(args.run, args.evaluated_at)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
