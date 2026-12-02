"""体征数值红旗：本地判定，命中走词面红旗的同一条急诊短路出口。

规则不进 data/red_flags.json：那张表与平台共享，带 controlled_hashes 校验
（app/agent/frozen.py），单侧加规则会让每份草稿判成漂移。数值规则也不进
request.v2——平台请求体只有词面 rule_id，体征不参与平台侧的定档。

缺口记录：体温、呼吸频率、血氧没有采集面，也没有存储列——vital 表只有
height/weight/bp 三类行，血压行带 systolic/diastolic/pulse。这三项规则
随采集面一起暂缺，不是待办承诺。

口径：只认「最近 30 天内、每类指标最新一条」。同类指标按 kind 取最新行，
不跨行拼接：最新血压行的脉搏不会和更早一行的脉搏混用。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

# 30 天是体征的时效口径：急性异常只看近期读数。再往前就是历史档案，与本次
# 主诉的因果关系已经不能假设，拿来定档会把旧异常反复升成急诊。
WINDOW = timedelta(days=30)

SYSTOLIC_EMERGENCY = 180
DIASTOLIC_EMERGENCY = 110
PULSE_LOW = 50
PULSE_HIGH = 130


@dataclass(frozen=True)
class NumericRule:
    rule_id: str
    name: str


BP_RULE = NumericRule("NUM-BP-180-110", "收缩压 ≥180 且舒张压 ≥110")
PULSE_LOW_RULE = NumericRule("NUM-PULSE-LOW-50", "静息心率 <50")
PULSE_HIGH_RULE = NumericRule("NUM-PULSE-HIGH-130", "静息心率 >130")

NUMERIC_RULES = (BP_RULE, PULSE_LOW_RULE, PULSE_HIGH_RULE)


@dataclass(frozen=True)
class Reading:
    """一条体征读数。只有 bp 行带数值，其余 kind 的三项均为 None。"""

    kind: str
    measured_at: datetime
    systolic: int | None
    diastolic: int | None
    pulse: int | None


@dataclass(frozen=True)
class VitalHit:
    rule_id: str
    name: str
    kind: str
    measured_at: datetime
    values: dict[str, int]


def _latest_in_window(readings: Iterable[Reading], now: datetime) -> list[Reading]:
    cutoff = now - WINDOW
    latest: dict[str, Reading] = {}
    for reading in readings:
        if reading.measured_at < cutoff:
            continue
        current = latest.get(reading.kind)
        if current is None or reading.measured_at > current.measured_at:
            latest[reading.kind] = reading
    # 按 kind 排序，命中的规则顺序不随查询返回顺序变化
    return [latest[kind] for kind in sorted(latest)]


def evaluate(readings: Iterable[Reading], now: datetime) -> list[VitalHit]:
    """返回命中的数值规则。纯函数：不读库、不调模型，now 由调用方给。"""
    hits: list[VitalHit] = []
    for reading in _latest_in_window(readings, now):
        systolic, diastolic = reading.systolic, reading.diastolic
        if (
            systolic is not None
            and diastolic is not None
            and systolic >= SYSTOLIC_EMERGENCY
            and diastolic >= DIASTOLIC_EMERGENCY
        ):
            # 双项同时成立才算：单项越线多是测量误差或白大衣效应
            hits.append(
                VitalHit(
                    rule_id=BP_RULE.rule_id,
                    name=BP_RULE.name,
                    kind=reading.kind,
                    measured_at=reading.measured_at,
                    values={"systolic": systolic, "diastolic": diastolic},
                )
            )
        pulse = reading.pulse
        if pulse is None:
            continue
        if pulse < PULSE_LOW:
            rule = PULSE_LOW_RULE
        elif pulse > PULSE_HIGH:
            rule = PULSE_HIGH_RULE
        else:
            continue
        hits.append(
            VitalHit(
                rule_id=rule.rule_id,
                name=rule.name,
                kind=reading.kind,
                measured_at=reading.measured_at,
                values={"pulse": pulse},
            )
        )
    return hits
