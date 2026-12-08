"""个人基线：7 天同设备同单位均值，缺项跳过，不跨设备/不补默认值。"""

from datetime import date
from typing import Any

from app.daily import mock_watch
from app.daily.baseline import build_baseline


def _sample(day: str, **overrides: Any) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "steps": {"value": 1000 + (int(day[-2:]) - 16) * 100, "unit": "count", "quality": "usable"},
        "sleep_duration": {
            "value": 300 + (int(day[-2:]) - 16) * 10,
            "unit": "min",
            "quality": "usable",
        },
        "rhr": {"value": 60 + (int(day[-2:]) - 16), "unit": "bpm", "quality": "usable"},
        "hrv": {
            "value": 40 + (int(day[-2:]) - 16),
            "unit": "ms",
            "method": "RMSSD",
            "quality": "usable",
        },
    }
    metrics.update(overrides)
    return {"date": day, "device": {"id": "d1"}, "metrics": metrics}


def _history() -> list[dict[str, Any]]:
    return [_sample(f"2026-11-{day:02d}") for day in range(16, 23)]


def _current() -> dict[str, Any]:
    return {"date": "2026-11-23", "device": {"id": "d1"}}


def test_seven_same_device_days_average_each_supported_metric() -> None:
    baseline = build_baseline(_history(), _current())

    assert baseline == {
        "device_id": "d1",
        "days": 7,
        "metrics": {
            "steps": {"mean": 1300, "unit": "count"},
            "sleep_duration": {"mean": 330, "unit": "min"},
            "rhr": {"mean": 63, "unit": "bpm"},
            "hrv": {"mean": 43, "unit": "ms", "method": "RMSSD"},
        },
    }


def test_fewer_than_seven_days_or_mixed_device_returns_none() -> None:
    assert build_baseline(_history()[:-1], _current()) is None

    history = _history()
    history[3] = _sample("2026-11-19") | {"device": {"id": "d2"}}
    assert build_baseline(history, _current()) is None


def test_duplicate_current_day_or_gap_is_rejected() -> None:
    duplicate = _history()
    duplicate[6] = _sample("2026-11-16")
    assert build_baseline(duplicate, _current()) is None

    current_day = _history()[:-1] + [_sample("2026-11-23")]
    assert build_baseline(current_day, _current()) is None

    gap = _history()
    gap[3] = _sample("2026-11-15")
    assert build_baseline(gap, _current()) is None


def test_unit_or_method_mismatch_skips_only_that_metric() -> None:
    history = _history()
    history[2] = _sample("2026-11-18", steps={"value": 2, "unit": "km", "quality": "usable"})
    history[4] = _sample(
        "2026-11-20",
        hrv={"value": 42, "unit": "ms", "method": "SDNN", "quality": "usable"},
    )

    baseline = build_baseline(history, _current())

    assert baseline is not None
    metrics = baseline["metrics"]
    assert isinstance(metrics, dict)
    assert "steps" not in metrics
    assert "hrv" not in metrics
    assert set(metrics) == {"sleep_duration", "rhr"}


def test_missing_or_low_quality_metric_is_skipped() -> None:
    history = _history()
    history[1] = _sample("2026-11-17", hrv=None)
    history[5] = _sample("2026-11-21", rhr={"value": 60, "unit": "bpm", "quality": "low"})

    baseline = build_baseline(history, _current())

    assert baseline is not None
    metrics = baseline["metrics"]
    assert isinstance(metrics, dict)
    assert "hrv" not in metrics
    assert "rhr" not in metrics
    assert set(metrics) == {"steps", "sleep_duration"}


def test_no_supported_metric_returns_none() -> None:
    history = [_sample(f"2026-11-{day:02d}", steps=None) for day in range(16, 23)]
    for sample in history:
        metrics = sample["metrics"]
        for key in ("sleep_duration", "rhr", "hrv"):
            metrics[key] = None

    assert build_baseline(history, _current()) is None


def test_history_is_previous_seven_days_excluding_report_day() -> None:
    history = mock_watch.build_watch_history(1, date(2026, 11, 23))

    assert [sample["date"] for sample in history] == [f"2026-11-{day:02d}" for day in range(16, 23)]
    assert all(sample["device"] == history[0]["device"] for sample in history)
