"""人群适配：成人档案下命中儿科表述的引文不进结论。

平台的检索池里儿科与成人指南混在同一索引，成人问诊可能引到「婴幼儿每次
10 mg」这类句子。这里只做判定与丢弃，绝不改写引文——改一个字，引文就不再
是原文，引用核验随之失效。
"""

from __future__ import annotations

import re
from collections.abc import Mapping

# 儿科语境标记：出现任一即视为这句在讲儿童
PEDIATRIC_MARKERS = ("月龄", "婴幼儿", "儿童", "患儿", "新生儿", "儿科")

# 剂量单位：与儿科标记同现，说明这句在讲给药剂量而不只是提到人群
_DOSAGE_UNITS = re.compile(r"\d+\s*(?:IU|iu|mg|mL|ml|g|μg|ug|万单位)")

# 成人下限。age 来自 profile_snapshot（档案里只有出生日期折算出的 age）
ADULT_AGE = 18


def is_adult(snapshot: Mapping[str, object]) -> bool:
    """档案快照是否成人。age 缺失或不是整数（老数据）时不判定，按非成人处理。"""
    age = snapshot.get("age")
    if not isinstance(age, int) or isinstance(age, bool):
        return False
    return age >= ADULT_AGE


def mismatched_population(quote: str, snapshot: Mapping[str, object]) -> bool:
    """成人档案 + 儿科标记与剂量单位同现 = 人群不符。"""
    if not is_adult(snapshot):
        return False
    if not any(marker in quote for marker in PEDIATRIC_MARKERS):
        return False
    return _DOSAGE_UNITS.search(quote) is not None
