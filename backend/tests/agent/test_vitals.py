"""数值体征规则：三条阈值、双项同时成立、语义边界与 30 天窗口。

纯函数用例不碰数据库；服务级接线见 tests/episode/test_episodes.py。
"""

from datetime import datetime, timedelta

from app.agent import vitals

NOW = datetime.fromisoformat("2026-12-02 09:00:00+08:00")


def _reading(
    *,
    systolic: int | None = None,
    diastolic: int | None = None,
    pulse: int | None = None,
    temperature_c: float | None = None,
    spo2: int | None = None,
    days_ago: int = 0,
    kind: str = "bp",
) -> vitals.Reading:
    return vitals.Reading(
        kind=kind,
        measured_at=NOW - timedelta(days=days_ago),
        systolic=systolic,
        diastolic=diastolic,
        pulse=pulse,
        temperature_c=temperature_c,
        spo2=spo2,
    )


def _ids(hits: list[vitals.VitalHit]) -> list[str]:
    return [hit.rule_id for hit in hits]


def test_rule_registry_ids_are_stable() -> None:
    # gate.vital_alerts 与导出里的 id 直接来自这张表，改动要过评审
    assert [rule.rule_id for rule in vitals.NUMERIC_RULES] == [
        "NUM-BP-180-110",
        "NUM-PULSE-LOW-50",
        "NUM-PULSE-HIGH-130",
        "NUM-TEMP-395",
        "NUM-SPO2-93",
    ]


def test_empty_readings_hit_nothing() -> None:
    assert vitals.evaluate([], NOW) == []


def test_bp_needs_both_thresholds() -> None:
    assert _ids(vitals.evaluate([_reading(systolic=180, diastolic=110)], NOW)) == ["NUM-BP-180-110"]
    assert _ids(vitals.evaluate([_reading(systolic=185, diastolic=112)], NOW)) == ["NUM-BP-180-110"]
    # 单项越线不算命中：179/110 与 180/109 都留在阈内
    assert vitals.evaluate([_reading(systolic=179, diastolic=110)], NOW) == []
    assert vitals.evaluate([_reading(systolic=180, diastolic=109)], NOW) == []
    assert vitals.evaluate([_reading(systolic=179, diastolic=109)], NOW) == []


def test_pulse_thresholds_exclude_boundaries() -> None:
    assert _ids(vitals.evaluate([_reading(pulse=49)], NOW)) == ["NUM-PULSE-LOW-50"]
    assert _ids(vitals.evaluate([_reading(pulse=131)], NOW)) == ["NUM-PULSE-HIGH-130"]
    # 50 与 130 属于正常范围，不算命中
    assert vitals.evaluate([_reading(pulse=50)], NOW) == []
    assert vitals.evaluate([_reading(pulse=130)], NOW) == []


def test_bp_and_pulse_on_one_reading() -> None:
    hits = vitals.evaluate([_reading(systolic=180, diastolic=110, pulse=140)], NOW)
    assert _ids(hits) == ["NUM-BP-180-110", "NUM-PULSE-HIGH-130"]


def test_hit_carries_rule_values_and_measurement_time() -> None:
    hit = vitals.evaluate([_reading(systolic=190, diastolic=115, days_ago=1)], NOW)[0]
    assert hit.rule_id == "NUM-BP-180-110"
    assert hit.name == "收缩压 ≥180 且舒张压 ≥110"
    assert hit.kind == "bp"
    assert hit.measured_at == NOW - timedelta(days=1)
    assert hit.values == {"systolic": 190, "diastolic": 115}


def test_window_keeps_thirty_days_and_drops_older() -> None:
    crisis = _reading(systolic=185, diastolic=112, days_ago=31)
    assert vitals.evaluate([crisis], NOW) == []
    # 30 天整仍在窗口内
    assert _ids(vitals.evaluate([_reading(systolic=185, diastolic=112, days_ago=30)], NOW)) == [
        "NUM-BP-180-110"
    ]
    assert _ids(vitals.evaluate([_reading(systolic=185, diastolic=112, days_ago=29)], NOW)) == [
        "NUM-BP-180-110"
    ]


def test_latest_reading_per_kind_wins() -> None:
    normal_latest = _reading(systolic=128, diastolic=82, pulse=72, days_ago=1)
    crisis_older = _reading(systolic=185, diastolic=112, pulse=44, days_ago=10)
    # 同类取最新一条：今天的正常血压不会被十天前的危象顶掉
    assert vitals.evaluate([crisis_older, normal_latest], NOW) == []
    assert vitals.evaluate([normal_latest, crisis_older], NOW) == []

    crisis_latest = _reading(systolic=185, diastolic=112, pulse=44, days_ago=1)
    normal_older = _reading(systolic=128, diastolic=82, pulse=72, days_ago=10)
    assert _ids(vitals.evaluate([normal_older, crisis_latest], NOW)) == [
        "NUM-BP-180-110",
        "NUM-PULSE-LOW-50",
    ]


def test_pulse_is_not_borrowed_across_rows() -> None:
    # 脉搏与血压同属最新一行才一起判定：旧行的低心率不追认到新行上
    low_pulse_older = _reading(systolic=128, diastolic=82, pulse=44, days_ago=10)
    normal_latest = _reading(systolic=128, diastolic=82, pulse=72, days_ago=1)
    assert vitals.evaluate([low_pulse_older, normal_latest], NOW) == []


def test_temperature_threshold_includes_39_5() -> None:
    hit = vitals.evaluate([_reading(kind="temp", temperature_c=39.5)], NOW)[0]
    assert hit.rule_id == "NUM-TEMP-395"
    assert hit.name == "体温 ≥39.5"
    assert hit.kind == "temp"
    assert hit.values == {"temperature_c": 39.5}
    assert _ids(vitals.evaluate([_reading(kind="temp", temperature_c=40.2)], NOW)) == [
        "NUM-TEMP-395"
    ]
    # 39.4 属发热但未到急诊阈
    assert vitals.evaluate([_reading(kind="temp", temperature_c=39.4)], NOW) == []


def test_spo2_threshold_includes_93() -> None:
    hit = vitals.evaluate([_reading(kind="spo2", spo2=93)], NOW)[0]
    assert hit.rule_id == "NUM-SPO2-93"
    assert hit.name == "血氧 ≤93"
    assert hit.kind == "spo2"
    assert hit.values == {"spo2": 93}
    assert _ids(vitals.evaluate([_reading(kind="spo2", spo2=88)], NOW)) == ["NUM-SPO2-93"]
    # 94 在正常下限之上，不算命中
    assert vitals.evaluate([_reading(kind="spo2", spo2=94)], NOW) == []


def test_temp_and_spo2_share_the_thirty_day_window() -> None:
    assert vitals.evaluate([_reading(kind="temp", temperature_c=39.8, days_ago=31)], NOW) == []
    assert vitals.evaluate([_reading(kind="spo2", spo2=90, days_ago=31)], NOW) == []
    assert _ids(vitals.evaluate([_reading(kind="temp", temperature_c=39.8, days_ago=30)], NOW)) == [
        "NUM-TEMP-395"
    ]
    assert _ids(vitals.evaluate([_reading(kind="spo2", spo2=90, days_ago=30)], NOW)) == [
        "NUM-SPO2-93"
    ]


def test_latest_temp_and_spo2_win_per_kind() -> None:
    older_fever = _reading(kind="temp", temperature_c=39.8, days_ago=10)
    latest_normal = _reading(kind="temp", temperature_c=36.8, days_ago=1)
    assert vitals.evaluate([older_fever, latest_normal], NOW) == []

    older_low_spo2 = _reading(kind="spo2", spo2=90, days_ago=10)
    latest_normal_spo2 = _reading(kind="spo2", spo2=98, days_ago=1)
    assert vitals.evaluate([older_low_spo2, latest_normal_spo2], NOW) == []


def test_readings_without_numbers_hit_nothing() -> None:
    # 身高与体重行不携带任何数值规则列，窗口内也不产生命中
    assert vitals.evaluate([_reading(kind="height", days_ago=1)], NOW) == []
    assert vitals.evaluate([_reading(kind="weight", days_ago=1)], NOW) == []
