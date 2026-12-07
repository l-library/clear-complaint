"""危机文本分流：命中即固定应对，不调模型、不进分诊档位（issue #23 第 6 节）。

与红旗同构但处置不同：红旗短路到急诊档位，危机命中给的是支持性应对与
求助渠道。词面是安全干预规则，不是医学结论，所以不引用语料；词表只覆盖
少数常见表述，是有限词面识别，不代表完整的语义识别或临床评估。

否定只屏蔽命中位置紧邻的明确否定前缀：原文先按标点分段（空白由归一化抹掉），
再逐段归一化，逐次匹配、逐次判断，不豁免整句、整条规则或后续命中。所以
「不想自杀」不命中，「不想活了」命中（「不」属于触发词本身），
「不想自杀，但我现在想自杀」仍命中。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.agent.normalize import normalize

DATA = Path(__file__).resolve().parent / "data"

RESPONSE_LINES = (
    "如果你或身边的人已受伤，或可能马上伤害自己，请立即拨打120或前往最近急诊，并请可信任的人陪伴。",
    "需要心理援助可拨打12356；不要因等待热线而延误急救。",
)

# 从长到短不是必需的：endswith 接受元组，任一命中即为否定前缀
_NEGATIONS = ("不是", "并非", "没有", "不", "没")
_SEGMENT = re.compile(r"[，。、；：！？,.;:!?\u3000]+")


@dataclass(frozen=True)
class CrisisHit:
    rule_id: str
    name: str
    triggers: tuple[str, ...]


@lru_cache(maxsize=1)
def _table() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((DATA / "crisis.json").read_text(encoding="utf-8"))
    return payload


def rules() -> tuple[CrisisHit, ...]:
    return tuple(
        CrisisHit(
            rule_id=row["rule_id"],
            name=row["name"],
            triggers=tuple(normalize(trigger) for trigger in row["triggers"]),
        )
        for row in _table()["rules"]
    )


def version() -> int:
    return int(_table()["version"])


def _matches(segment: str, trigger: str) -> bool:
    """逐次出现判断：紧邻否定前缀只跳过这一次，后面的命中照算。"""
    start = segment.find(trigger)
    while start != -1:
        if not segment[:start].endswith(_NEGATIONS):
            return True
        start = segment.find(trigger, start + 1)
    return False


def detect(text: str) -> list[CrisisHit]:
    """命中即返回 CrisisHit 列表。text 传原文，内部按标点分段后归一化。"""
    segments = [normalize(part) for part in _SEGMENT.split(text) if part]
    return [
        rule
        for rule in rules()
        if any(
            _matches(segment, trigger)
            for segment in segments
            for trigger in rule.triggers
            if trigger
        )
    ]


def disposition(hits: list[CrisisHit]) -> dict[str, object]:
    """命中后的固定处置载荷：支持文案 + 求助渠道，无档位无诊断。"""
    return {
        "kind": "crisis",
        "rule_ids": [hit.rule_id for hit in hits],
        "version": version(),
        "copy": list(RESPONSE_LINES),
    }
