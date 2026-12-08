"""个人基线（docs/api-agentarts.md 16.8.5）：同设备、同单位、同口径的 7 天均值。

平台只对 steps/sleep_duration/rhr/hrv 生成观察差值；任一条件不满足就跳过该项，
一项都不满足时整块省略，不用默认值或跨设备数据补齐。

历史来源固定为 `mock_watch.build_watch_history`（同一用户、同一设备、报告日前
连续 7 天），请求顶层 `data_source=mock` 标出来源；baseline 内不塞平台契约外的
来源字段。
"""

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise

BASELINE_METRIC_KEYS = ("steps", "sleep_duration", "rhr", "hrv")


def _mean(values: Sequence[float | int]) -> float | int:
    average = sum(values) / len(values)
    if all(isinstance(value, int) and not isinstance(value, bool) for value in values):
        return round(average)
    return round(float(average), 2)


def _device_id(watch: Mapping[str, object]) -> str | None:
    device = watch.get("device")
    if not isinstance(device, Mapping):
        return None
    value = device.get("id")
    return value if isinstance(value, str) and value else None


def build_baseline(
    history: Sequence[Mapping[str, object]],
    current_watch: Mapping[str, object],
    *,
    days: int = 7,
) -> dict[str, object] | None:
    """从历史样本生成 baseline；不足 7 天或设备/单位/方法不一致时返回 None。"""
    if len(history) < days:
        return None
    samples = history[-days:]
    device_id = _device_id(current_watch)
    if device_id is None or any(_device_id(sample) != device_id for sample in samples):
        return None

    sample_dates: list[date] = []
    for sample in samples:
        raw = sample.get("date")
        if not isinstance(raw, str):
            return None
        try:
            sample_dates.append(date.fromisoformat(raw))
        except ValueError:
            return None
    if len(set(sample_dates)) != days:
        return None
    current_raw = current_watch.get("date")
    if not isinstance(current_raw, str):
        return None
    try:
        current_date = date.fromisoformat(current_raw)
    except ValueError:
        return None
    ordered = sorted(sample_dates)
    if ordered[-1] >= current_date:
        return None
    if any((later - earlier).days != 1 for earlier, later in pairwise(ordered)):
        return None

    metrics: dict[str, object] = {}
    for key in BASELINE_METRIC_KEYS:
        values: list[float | int] = []
        unit: object = None
        method: object = None
        for sample in samples:
            sample_metrics = sample.get("metrics")
            row = sample_metrics.get(key) if isinstance(sample_metrics, Mapping) else None
            if not isinstance(row, Mapping) or row.get("quality") != "usable":
                break
            value = row.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                break
            if unit is None:
                unit = row.get("unit")
                method = row.get("method")
            elif row.get("unit") != unit or row.get("method") != method:
                break
            values.append(value)
        else:
            if not values or not isinstance(unit, str) or not unit:
                continue
            metric: dict[str, object] = {"mean": _mean(values), "unit": unit}
            if key == "hrv":
                if not isinstance(method, str) or not method:
                    continue
                metric["method"] = method
            metrics[key] = metric

    if not metrics:
        return None
    return {"device_id": device_id, "days": days, "metrics": metrics}
