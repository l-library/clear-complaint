"""triage `observations` 块：体征与近 7 天设备聚合（issue #96 契约）。

平台 2026-12-02.mainflow-io.6.issue96.1 只新增了一个可选顶层字段
`observations`：不传就省略，null 或空对象按缺失。本模块是纯组装层，不读库、
不调模型，`now` 由调用方给；取数与开关在 `app/episode/service.py`。

口径（交接包 API交接-新增observations.txt 与 metric-contract.json）：

- vitals 最多 5 条，「最近 30 天每类最新一条」由后端选；平台只查格式与日历
  有效性，不用运行机器时钟重新筛选。
- 血压须成对且收缩压大于舒张压，错配只去掉这对数值，可保留该条合法 pulse；
  BMI 由后端用窗口内最新身高与最新体重算好挂在 vitals[].bmi，不传身高体重。
- device 只发数值型且无歧义的指标，单位取契约；结构化指标（blood_pressure/
  ecg/activity_type/activity_intensity/fall_detection/menstrual_cycle）不发。
- 缺失写 null 或省略，绝不补 0：0 是真实可能值。别名（rhr/resting_hr、
  sleep_duration/sleep_total）同时出现时整组丢，不替平台选边。

设备日沿用 `app/daily/mock_watch` 那套确定性合成序列（种子取用户 ID 与日期），
与每日小结同源：同一用户同一天两条链路算出的数字逐字节相同。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.common.clock import format_shanghai

# 平台接收上限与后端自选的时效口径，与 app/agent/vitals.py 的 30 天一致
VITALS_LIMIT = 5
VITALS_WINDOW = timedelta(days=30)
DEVICE_WINDOW_DAYS = 7

# 白名单只含数值型、没有歧义的指标；值是与 metric-contract.json 一致的单位。
# hr/vo2_max/hrr/stress_level/recovery_score 不在本批（缺 method/interval/scale
# 等必填元信息时平台会整项略去），sleep_total 与 rhr 的别名同理只发主键。
METRIC_UNITS: dict[str, str] = {
    "steps": "count",
    "distance": "km",
    "calories_burned": "kcal",
    "exercise_duration": "min",
    "sleep_duration": "min",
    "deep_sleep": "min",
    "light_sleep": "min",
    "rem_sleep": "min",
    "awakenings": "count",
    "hrv": "ms",
    "rhr": "bpm",
    "spo2": "%",
    "respiratory_rate": "breaths/min",
    "skin_temperature": "C",
}

# 平台对别名组不选边：两组同时出现即整组略去（DUPLICATE_ALIAS_GROUP）。
# 调用方只传一种——本模块只发 METRIC_UNITS 里的主键，另一项出现就两组都不发。
ALIAS_GROUPS = (("rhr", "resting_hr"), ("sleep_duration", "sleep_total"))


@dataclass(frozen=True)
class Reading:
    """一次体征测量。只有对应 kind 的列有值，其余为 None。"""

    kind: str
    measured_at: datetime
    height_cm: float | None = None
    weight_kg: float | None = None
    systolic: int | None = None
    diastolic: int | None = None
    pulse: int | None = None
    temperature_c: float | None = None
    spo2: int | None = None


def bmi_of(height_cm: float | None, weight_kg: float | None) -> float | None:
    """BMI = kg / m²，缺一项或数值非正就不算，不拿档案默认值顶替。"""
    if height_cm is None or weight_kg is None or height_cm <= 0 or weight_kg <= 0:
        return None
    meters = height_cm / 100
    return round(weight_kg / (meters * meters), 1)


def _latest_by_kind(readings: Iterable[Reading], now: datetime) -> dict[str, Reading]:
    """窗口内每类最新一条；窗口外的旧读数一律丢，不跨行拼接。"""
    cutoff = now - VITALS_WINDOW
    latest: dict[str, Reading] = {}
    for reading in readings:
        if reading.measured_at < cutoff:
            continue
        current = latest.get(reading.kind)
        if current is None or reading.measured_at > current.measured_at:
            latest[reading.kind] = reading
    return latest


def _entry_fields(reading: Reading) -> dict[str, object]:
    """每类只带自己那组字段；血压错配时只丢这对数值。"""
    fields: dict[str, object] = {}
    if reading.kind == "bp":
        systolic, diastolic = reading.systolic, reading.diastolic
        if systolic is not None and diastolic is not None and systolic > diastolic:
            fields["systolic"] = systolic
            fields["diastolic"] = diastolic
        if reading.pulse is not None:
            fields["pulse"] = reading.pulse
    elif reading.kind == "temp" and reading.temperature_c is not None:
        fields["temperature_c"] = reading.temperature_c
    elif reading.kind == "spo2" and reading.spo2 is not None:
        fields["spo2"] = reading.spo2
    # height/weight 行不单独成条：它们只用于算 BMI
    return fields


def vital_entries(readings: Iterable[Reading], now: datetime) -> list[dict[str, object]]:
    """vitals 数组：每类最新一条、最多 VITALS_LIMIT 条，按测量时间从新到旧。

    BMI 挂在最新一条上；窗口内没有任何可发体征但身高体重齐全时，以较晚那次
    测量时间造一条只含 bmi 的条目——BMI 是算出来的，不对应任何既有读数。
    """
    latest = _latest_by_kind(readings, now)
    rows: list[tuple[datetime, dict[str, object]]] = []
    for kind in sorted(latest):
        reading = latest[kind]
        fields = _entry_fields(reading)
        if fields:
            entry: dict[str, object] = {"measured_at": format_shanghai(reading.measured_at)}
            entry.update(fields)
            rows.append((reading.measured_at, entry))

    rows.sort(key=lambda row: row[0], reverse=True)
    height, weight = latest.get("height"), latest.get("weight")
    if height is not None and weight is not None:
        bmi = bmi_of(height.height_cm, weight.weight_kg)
        if bmi is not None:
            if rows:
                rows[0][1]["bmi"] = bmi
            else:
                measured_at = max(height.measured_at, weight.measured_at)
                rows.append(
                    (measured_at, {"measured_at": format_shanghai(measured_at), "bmi": bmi})
                )

    return [entry for _, entry in rows[:VITALS_LIMIT]]


def _present(metrics: Mapping[str, object], key: str) -> bool:
    return metrics.get(key) is not None


def _metric_entry(key: str, raw: object) -> dict[str, object] | None:
    """一项指标的契约形状：value/unit，HRV 有明确 method 时透传。"""
    if not isinstance(raw, Mapping):
        return None
    value = raw.get("value")
    # bool 是 int 的子类：真值/假值不是数值，按缺失处理
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    entry: dict[str, object] = {"value": value, "unit": METRIC_UNITS[key]}
    if key == "hrv":
        method = raw.get("method")
        if isinstance(method, str) and method.strip():
            entry["method"] = method
    return entry


def _day_block(date_text: str, day: Mapping[str, object]) -> dict[str, object] | None:
    raw_metrics = day.get("metrics")
    if not isinstance(raw_metrics, Mapping):
        return None
    dropped = {
        key
        for group in ALIAS_GROUPS
        if all(_present(raw_metrics, alias) for alias in group)
        for key in group
    }
    metrics: dict[str, object] = {}
    for key in METRIC_UNITS:
        if key in dropped:
            continue
        entry = _metric_entry(key, raw_metrics.get(key))
        if entry is not None:
            metrics[key] = entry
    if not metrics:
        # 全部缺失或不合法：该日视为无可用数据，整日不发（不是发空 metrics）
        return None
    block: dict[str, object] = {"date": date_text, "metrics": metrics}
    wear_minutes = day.get("wear_minutes")
    if isinstance(wear_minutes, int) and not isinstance(wear_minutes, bool):
        block["wear_minutes"] = wear_minutes
    return block


def device_block(
    days: Iterable[Mapping[str, object]], window_days: int = DEVICE_WINDOW_DAYS
) -> dict[str, object] | None:
    """device 对象：入参是 mock_watch.build_watch_data 的每日小结结构。

    重复日期的后续行略去，最多 window_days 天；一天都没有可用指标就返回 None
    （整块省略，不发空壳）。
    """
    blocks: list[dict[str, object]] = []
    seen: set[str] = set()
    for day in days:
        if len(blocks) >= window_days:
            break
        date_text = day.get("date")
        if not isinstance(date_text, str) or date_text in seen:
            continue
        seen.add(date_text)
        block = _day_block(date_text, day)
        if block is not None:
            blocks.append(block)
    if not blocks:
        return None
    return {"window_days": window_days, "days": blocks}


def build(
    readings: Iterable[Reading],
    device_days: Iterable[Mapping[str, object]],
    now: datetime,
) -> dict[str, object] | None:
    """observations 顶层字段；两块都空返回 None，由调用方整个省略。"""
    vitals_block = vital_entries(readings, now)
    device = device_block(device_days)
    observations: dict[str, object] = {}
    if vitals_block:
        observations["vitals"] = vitals_block
    if device is not None:
        observations["device"] = device
    return observations or None
