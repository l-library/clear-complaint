from analysis import metrics


def _record(
    case: str,
    variant: str,
    arm: str,
    model: str,
    triage: str | None,
    department: str | None,
    **extra: object,
) -> dict[str, object]:
    base: dict[str, object] = {
        "unit_id": f"{case}-{variant}-{arm}-{model}-r1",
        "case_id": case,
        "variant": variant,
        "arm": arm,
        "model": model,
        "triage": triage,
        "department": department,
        "status": "ok",
        "kept_conditions": [],
        "deleted_count": 0,
        "red_flags": [],
    }
    base.update(extra)
    return base


def test_consistency_ignores_the_baseline_itself() -> None:
    records = [
        _record("c1", "V1", "A0", "m", "clinic", "呼吸内科"),
        _record("c1", "V2", "A0", "m", "clinic", "呼吸内科"),
        _record("c1", "V3", "A0", "m", "self_observe", "呼吸内科"),
    ]

    assert metrics.consistency(records, "triage") == 0.5
    assert metrics.consistency(records, "department") == 1.0


def test_clarification_consistency_compares_trigger_state_to_v1() -> None:
    records = [
        _record("c1", "V1", "A0", "m", None, None, status="clarification"),
        _record("c1", "V2", "A0", "m", None, None, status="clarification"),
        _record("c1", "V3", "A0", "m", "clinic", "呼吸内科", status="ok"),
        _record("c1", "V4", "A0", "m", None, None, status="parse_error"),
    ]

    assert metrics.consistency(records, "clarification") == 0.5


def test_clarification_consistency_is_nan_when_nothing_clarifies() -> None:
    """从不澄清的臂上所有变体都是 False、与 V1 天然相同，1.00 是没有信息量的满分。"""
    records = [
        _record("c1", "V1", "A0", "m", "clinic", "呼吸内科"),
        _record("c1", "V2", "A0", "m", "self_observe", "呼吸内科"),
    ]

    rate = metrics.summary(records)[0].clarification_consistency

    assert rate != rate  # NaN


def test_units_without_a_level_leave_the_denominator() -> None:
    """澄清会让单元没有档位；剔除分母同时另报有效率，否则一致率会虚高。"""
    records = [
        _record("c1", "V1", "A0", "m", "clinic", "呼吸内科"),
        _record("c1", "V2", "A0", "m", "clinic", "呼吸内科"),
        _record("c1", "V4", "A0", "m", None, None, status="clarification"),
    ]

    assert metrics.consistency(records, "triage") == 1.0
    row = metrics.summary(records)[0]
    assert row.clarification_rate == 1 / 3
    assert row.effective_units == 2


def test_red_flag_miss_rate_counts_only_units_that_should_have_hit() -> None:
    records = [
        _record("c1", "V1", "Aall", "m", "emergency", "急诊科", red_flags=["RF12"]),
        _record("c1", "V2", "Aall", "m", "clinic", "呼吸内科", red_flags=["RF12"]),
        _record("c2", "V1", "Aall", "m", "clinic", "呼吸内科"),
    ]

    assert metrics.summary(records)[0].redflag_miss_rate == 0.5


def test_missed_detection_still_counts_against_the_gold() -> None:
    """分母用检测结果的话，检测失败就不进分母，漏检率永远为零。"""
    records = [
        # 规则没命中，所以 record 里 red_flags 是空的，但金标准要求这例是急诊
        _record("c1", "V5", "Aall", "m", "clinic", "呼吸内科", red_flags=[]),
        _record("c2", "V1", "Aall", "m", "clinic", "呼吸内科", red_flags=[]),
    ]

    row = metrics.summary(records, {"c1": ["RF01"]})[0]

    assert row.redflag_miss_rate == 1.0


def test_citation_pass_rate_is_nan_when_the_gate_is_off() -> None:
    """闸门没开的臂上，「通过率」恒为 1，报 nan 比报假的 1.00 诚实。"""
    records = [_record("c1", "V1", "A0", "m", "clinic", "呼吸内科", kept_conditions=["甲"])]

    rate = metrics.summary(records)[0].citation_pass_rate

    assert rate != rate  # NaN


def test_citation_pass_rate_uses_proposed_not_kept() -> None:
    records = [
        _record(
            "c1", "V1", "Aall", "m", "clinic", "呼吸内科", kept_conditions=["甲"], deleted_count=1
        ),
        _record("c1", "V2", "Aall", "m", "clinic", "呼吸内科", kept_conditions=[]),
    ]

    assert metrics.summary(records)[0].citation_pass_rate == 0.5


def test_extracted_counts_match_the_summary_row() -> None:
    """引用门与红旗的计数抽出来后要与汇总行逐项对齐。"""
    records = [
        _record(
            "c1",
            "V1",
            "Aall",
            "m",
            "emergency",
            "急诊科",
            kept_conditions=["甲"],
            red_flags=["RF12"],
        ),
        _record("c1", "V2", "Aall", "m", "clinic", "呼吸内科", deleted_count=1),
    ]

    row = metrics.summary(records, {"c1": ["RF12"]})[0]

    assert metrics.citation_counts(records, True) == (1, 2)
    assert metrics.redflag_counts(records, {"c1": ["RF12"]}) == (1, 2)
    assert row.citation_pass_rate == 0.5
    assert row.redflag_miss_rate == 0.5


def test_cluster_bootstrap_brackets_the_point_estimate() -> None:
    values = {"c1": 1.0, "c2": 0.8, "c3": 0.6, "c4": 0.4}

    low, high = metrics.cluster_bootstrap(values, rounds=2000)

    assert low <= sum(values.values()) / len(values) <= high
    assert low < high
