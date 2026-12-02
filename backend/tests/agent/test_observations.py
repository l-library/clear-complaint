"""triage `observations` 组装层：issue #96 契约的纯函数检查。

全部合成数据。契约要点来自 /tmp issue96 交接包的 API交接-新增observations.txt
与 metric-contract.json：vitals 上限 5、30 天窗口、上海时间格式、血压成对、
BMI 后端算；device 只发数值白名单、单位按契约、别名不选边、缺失不补 0。
"""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.agent import observations

SHANGHAI = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=SHANGHAI)


def _ago(days: int = 0, hours: int = 0) -> datetime:
    return NOW - timedelta(days=days, hours=hours)


def _readings(*rows: observations.Reading) -> list[observations.Reading]:
    return list(rows)


def _device_days(block: dict[str, object]) -> list[dict[str, object]]:
    days = block["days"]
    assert isinstance(days, list)
    for row in days:
        assert isinstance(row, dict)
    return days


def _metrics_of(row: dict[str, object]) -> dict[str, object]:
    metrics = row["metrics"]
    assert isinstance(metrics, dict)
    return metrics


def test_vitals_keep_latest_per_kind_and_stay_within_cap() -> None:
    readings = _readings(
        observations.Reading("bp", _ago(9), systolic=150, diastolic=95),
        observations.Reading("bp", _ago(2), systolic=128, diastolic=82, pulse=70),
        observations.Reading("temp", _ago(3), temperature_c=38.2),
        observations.Reading("spo2", _ago(4), spo2=95),
    )

    entries = observations.vital_entries(readings, NOW)

    assert observations.VITALS_LIMIT == 5
    assert len(entries) <= observations.VITALS_LIMIT
    # 同类只留最新一条：9 天前那组血压不出现
    assert entries[0]["systolic"] == 128
    assert entries[0]["diastolic"] == 82
    timestamps = [str(entry["measured_at"]) for entry in entries]
    assert timestamps == sorted(timestamps, reverse=True)


def test_vitals_drop_readings_outside_the_30_day_window() -> None:
    readings = _readings(
        observations.Reading("temp", _ago(31), temperature_c=39.8),
        observations.Reading("spo2", _ago(29), spo2=96),
    )

    entries = observations.vital_entries(readings, NOW)

    assert len(entries) == 1
    assert "temperature_c" not in entries[0]
    assert entries[0]["spo2"] == 96


def test_measured_at_is_shanghai_wall_clock() -> None:
    utc_moment = datetime(2026, 12, 2, 0, 12, 0, tzinfo=UTC)  # = 上海 08:12
    readings = _readings(observations.Reading("bp", utc_moment, systolic=141, diastolic=92))

    entries = observations.vital_entries(readings, NOW)

    assert entries[0]["measured_at"] == "2026-12-02 08:12:00"


def test_unpaired_blood_pressure_drops_pair_but_keeps_pulse() -> None:
    readings = _readings(
        observations.Reading("bp", _ago(1), systolic=141, pulse=88),
    )

    entries = observations.vital_entries(readings, NOW)

    assert entries == [{"measured_at": "2026-12-01 12:00:00", "pulse": 88}]


def test_inverted_blood_pressure_pair_is_dropped_too() -> None:
    readings = _readings(observations.Reading("bp", _ago(1), systolic=80, diastolic=120))

    assert observations.vital_entries(readings, NOW) == []


def test_bmi_uses_latest_height_and_weight_on_newest_vital() -> None:
    readings = _readings(
        observations.Reading("height", _ago(5), height_cm=170.0),
        observations.Reading("weight", _ago(4), weight_kg=65.0),
        observations.Reading("temp", _ago(2), temperature_c=38.0),
    )

    entries = observations.vital_entries(readings, NOW)

    assert len(entries) == 1
    assert entries[0]["temperature_c"] == 38.0
    assert entries[0]["bmi"] == 22.5


def test_bmi_only_entry_uses_later_measurement_time() -> None:
    readings = _readings(
        observations.Reading("height", _ago(6), height_cm=160.0),
        observations.Reading("weight", _ago(1), weight_kg=52.0),
    )

    entries = observations.vital_entries(readings, NOW)

    assert entries == [{"measured_at": "2026-12-01 12:00:00", "bmi": 20.3}]


def test_bmi_missing_without_both_height_and_weight() -> None:
    readings = _readings(observations.Reading("height", _ago(6), height_cm=160.0))

    assert observations.vital_entries(readings, NOW) == []


def _watch_day(date_text: str, **metrics: object) -> dict[str, object]:
    """mock_watch.build_watch_data 的每日结构：25 项键齐全，缺失写 None。"""
    values: dict[str, object] = {key: None for key in observations.METRIC_UNITS}
    values.update({key: None for key in ("hr", "activity_type", "blood_pressure", "ecg")})
    values.update(metrics)
    return {"date": date_text, "wear_minutes": 1115, "metrics": values}


def test_device_emits_only_numeric_whitelist_with_contract_units() -> None:
    day = _watch_day(
        "2026-12-02",
        steps={"value": 3120, "unit": "count", "quality": "usable"},
        distance={"value": 2.4, "unit": "km", "quality": "usable"},
        sleep_duration={"value": 320, "unit": "min", "quality": "usable"},
        hrv={"value": 42, "unit": "ms", "method": "RMSSD", "quality": "usable"},
        rhr={"value": 71, "unit": "bpm", "quality": "usable"},
        activity_type={"value": "walking", "quality": "usable"},
        blood_pressure={"value": {"systolic": 128, "diastolic": 82}, "quality": "usable"},
    )

    block = observations.device_block([day])

    assert block is not None
    assert block["window_days"] == 7
    assert block["days"] == [
        {
            "date": "2026-12-02",
            "wear_minutes": 1115,
            "metrics": {
                "steps": {"value": 3120, "unit": "count"},
                "distance": {"value": 2.4, "unit": "km"},
                "sleep_duration": {"value": 320, "unit": "min"},
                "hrv": {"value": 42, "unit": "ms", "method": "RMSSD"},
                "rhr": {"value": 71, "unit": "bpm"},
            },
        }
    ]


def test_device_omits_structured_metrics() -> None:
    day = _watch_day(
        "2026-12-02",
        activity_type={"value": "walking", "quality": "usable"},
        activity_intensity={"value": "moderate", "quality": "usable"},
        fall_detection={"value": False, "quality": "usable"},
        menstrual_cycle={"value": "day_14", "quality": "usable"},
        steps={"value": 900, "unit": "count", "quality": "usable"},
    )

    block = observations.device_block([day])

    assert block is not None
    assert set(_metrics_of(_device_days(block)[0])) == {"steps"}


@pytest.mark.parametrize(
    "alias_pair",
    [("rhr", "resting_hr"), ("sleep_duration", "sleep_total")],
)
def test_device_alias_group_with_both_keys_is_dropped(alias_pair: tuple[str, str]) -> None:
    day = _watch_day(
        "2026-12-02",
        **{
            alias_pair[0]: {"value": 70, "unit": "bpm", "quality": "usable"},
            alias_pair[1]: {"value": 70, "unit": "bpm", "quality": "usable"},
            "steps": {"value": 900, "unit": "count", "quality": "usable"},
        },
    )

    block = observations.device_block([day])

    assert block is not None
    assert set(_metrics_of(_device_days(block)[0])) == {"steps"}


def test_device_does_not_coerce_bool_or_string_to_numbers() -> None:
    day = _watch_day(
        "2026-12-02",
        steps={"value": True, "unit": "count", "quality": "usable"},
        distance={"value": "2.4", "unit": "km", "quality": "usable"},
        rhr={"value": 66, "unit": "bpm", "quality": "usable"},
    )

    block = observations.device_block([day])

    assert block is not None
    assert _metrics_of(_device_days(block)[0]) == {"rhr": {"value": 66, "unit": "bpm"}}


def test_device_day_without_usable_metrics_is_dropped() -> None:
    empty = _watch_day("2026-12-02")

    assert observations.device_block([empty]) is None
    assert observations.device_block([]) is None


def test_device_limits_days_and_drops_duplicate_dates() -> None:
    days = [
        _watch_day(f"2026-12-0{day}", steps={"value": day, "unit": "count"}) for day in range(1, 8)
    ]
    days.insert(1, _watch_day("2026-12-01", steps={"value": 99, "unit": "count"}))
    days.append(_watch_day("2026-12-08", steps={"value": 100, "unit": "count"}))

    block = observations.device_block(days)

    assert block is not None
    rows = _device_days(block)
    assert [row["date"] for row in rows] == [f"2026-12-0{day}" for day in range(1, 8)]
    # 重复日期的后续行略去：12-01 保留第一次出现的 1，不取 99；第 8 天被窗口截掉
    assert _metrics_of(rows[0]) == {"steps": {"value": 1, "unit": "count"}}


def test_build_returns_none_when_both_blocks_empty() -> None:
    assert observations.build([], [], NOW) is None


def test_build_includes_only_non_empty_subblocks() -> None:
    day = _watch_day("2026-12-02", steps={"value": 900, "unit": "count"})

    device_only = observations.build([], [day], NOW)
    assert device_only is not None
    assert set(device_only) == {"device"}

    vitals_only = observations.build(
        [observations.Reading("temp", _ago(1), temperature_c=37.5)], [], NOW
    )
    assert vitals_only is not None
    assert set(vitals_only) == {"vitals"}


def test_shape_is_isomorphic_to_platform_handoff_sample() -> None:
    """平台样例 requests/02-issue96-observations.json 的字段集与单位口径。"""
    readings = _readings(
        observations.Reading("bp", _ago(0), systolic=141, diastolic=92, pulse=88),
        observations.Reading("temp", _ago(1), temperature_c=38.2),
        observations.Reading("spo2", _ago(1), spo2=95),
        observations.Reading("height", _ago(5), height_cm=175.0),
        observations.Reading("weight", _ago(5), weight_kg=70.0),
    )
    day = _watch_day(
        "2026-12-02",
        steps={"value": 3120, "unit": "count"},
        sleep_duration={"value": 324, "unit": "min"},
        rhr={"value": 71, "unit": "bpm"},
    )

    block = observations.build(readings, [day], NOW)

    assert block is not None
    assert set(block) == {"vitals", "device"}
    vitals = block["vitals"]
    assert isinstance(vitals, list)
    assert len(vitals) == 3
    allowed_vital_keys = {
        "measured_at",
        "systolic",
        "diastolic",
        "pulse",
        "temperature_c",
        "spo2",
        "bmi",
    }
    for entry in vitals:
        assert set(entry) <= allowed_vital_keys
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", str(entry["measured_at"]))
    device = block["device"]
    assert isinstance(device, dict)
    assert set(device) == {"window_days", "days"}
    rows = device["days"]
    assert isinstance(rows, list)
    for row in rows:
        assert set(row) <= {"date", "wear_minutes", "metrics"}
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row["date"]))
        metrics = row["metrics"]
        assert isinstance(metrics, dict)
        for key, entry in metrics.items():
            assert set(entry) <= {"value", "unit", "method"}
            assert entry["unit"] == observations.METRIC_UNITS[key]
            value = entry["value"]
            assert isinstance(value, int | float) and not isinstance(value, bool)
