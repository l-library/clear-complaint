"""前端系统评估快照的守门测试。

提交的 JSON 是前端唯一的数据来源，没有接口、没有运行时重算：它一旦与 run 文件
漂移，卡片上的数字就是没人复核过的。这里用同一个构造函数重算一遍来钉住。
"""

from __future__ import annotations

import json
from pathlib import Path

from analysis import frontend_evaluation

SNAPSHOT = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "data" / "system-evaluation.json"
)

METRIC_KEYS = (
    "clarification_trigger_consistency",
    "triage_consistency",
    "department_consistency",
    "citation_pass_rate",
    "effective_rate",
)


def test_committed_snapshot_matches_the_run_file() -> None:
    """对比时排除 evaluated_at：它是数据日期，来自本机 git 历史或文件 mtime，
    浅克隆下取不到；必须对得上的是数值部分。"""
    built = frontend_evaluation.build_snapshot(frontend_evaluation.DEFAULT_RUN)
    committed: dict[str, object] = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    built.pop("evaluated_at", None)
    committed.pop("evaluated_at", None)

    assert built == committed


def test_every_metric_shows_its_denominator_and_what_it_compares() -> None:
    snapshot = frontend_evaluation.build_snapshot(frontend_evaluation.DEFAULT_RUN)
    rows = snapshot["metrics"]
    assert isinstance(rows, list)
    assert [str(row["key"]) for row in rows] == list(METRIC_KEYS)

    for row in rows:
        value = row["value"]
        assert isinstance(value, float), f"{row['key']} 的 value 不是数值"
        assert 0.0 <= value <= 1.0
        pairs = row["comparable_pairs"]
        assert isinstance(pairs, int) and pairs > 0
        assert str(row["denominator_label"]).strip()
        assert str(row["description"]).strip()
