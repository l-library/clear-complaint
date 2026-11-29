from pathlib import Path

from analysis.gold import (
    _department,
    _triage,
    gold_agreement,
    load_gold,
    never_self_observe,
)


def _record(
    case: str,
    arm: str,
    triage: str | None,
    department: str | None,
    **extra: object,
) -> dict[str, object]:
    base: dict[str, object] = {
        "unit_id": f"{case}-{arm}-r1",
        "case_id": case,
        "arm": arm,
        "model": "m",
        "variant": "V1",
        "repetition": 1,
        "triage": triage,
        "department": department,
        "status": "ok",
    }
    base.update(extra)
    return base


def test_triage_only_counts_enum_values() -> None:
    """枚举外的档位与中文值等于没给出档位，不进分母。"""
    assert _triage({"triage": "clinic"}) == "clinic"
    assert _triage({"triage": "门诊"}) is None
    assert _triage({"triage": None}) is None


def test_gold_agreement_denominator_is_tiered_cells_only() -> None:
    """澄清格没有档位：不进分母；金标准缺失的例整例跳过。"""
    gold: dict[str, dict[str, object]] = {
        "c1": {"triage": "self_observe", "department": "呼吸内科"}
    }
    records = [
        _record("c1", "A", "self_observe", "呼吸内科"),
        _record("c1", "A", "clinic", "呼吸内科"),
        _record("c1", "A", None, None, status="clarification"),
        _record("c2", "A", "clinic", "呼吸内科"),
    ]

    assert gold_agreement(records, gold, "triage") == (1, 2)
    assert gold_agreement(records, gold, "department") == (2, 2)


def test_gold_agreement_skips_cases_without_gold_department() -> None:
    """金标准没带科室的例不计入科室分母。"""
    gold: dict[str, dict[str, object]] = {
        "c1": {"triage": "clinic"},
        "c2": {"triage": "clinic", "department": "皮肤科"},
    }
    records = [
        _record("c1", "A", "clinic", "呼吸内科"),
        _record("c2", "A", "clinic", "皮肤科"),
    ]

    assert gold_agreement(records, gold, "department") == (1, 1)


def test_never_self_observe_lists_zero_hit_cases_only() -> None:
    gold: dict[str, dict[str, object]] = {
        "c1": {"triage": "self_observe", "department": "呼吸内科"},
        "c2": {"triage": "self_observe", "department": "皮肤科"},
        "c3": {"triage": "clinic", "department": "儿科"},
    }
    records = [
        _record("c1", "A", "self_observe", "呼吸内科"),
        _record("c2", "A", "clinic", "皮肤科"),
        _record("c2", "B", "emergency", "皮肤科"),
    ]

    assert never_self_observe(records, gold) == ["c2"]


def test_department_empty_string_is_absent() -> None:
    assert _department({"department": ""}) is None
    assert _department({"department": "呼吸内科"}) == "呼吸内科"


def test_load_gold_reads_families_annotation(tmp_path: Path) -> None:
    path = tmp_path / "families.jsonl"
    path.write_text(
        '{"case_id": "F01A", "gold": {"triage": "clinic", "department": "呼吸内科",'
        ' "red_flags": []}}\n'
        '{"case_id": "F01B"}\n',
        encoding="utf-8",
    )

    gold = load_gold(path)

    assert gold == {"F01A": {"triage": "clinic", "department": "呼吸内科", "red_flags": []}}
