"""人群适配：成人档案下儿科剂量引文标记为不适用（审计问题 8）。

本模块只认「本院人群」这一条硬事实：profile_snapshot 里有 age，成人（>=18）
的档案不该给出儿科剂量引文。命中即丢弃引文，改写引文属于越界。
"""

from typing import Any

from app.agent import population


def _adult() -> dict[str, Any]:
    # 与 compose.map_profile_snapshot 的输出同形：age 是 int
    return {"age": 37, "sex": "male"}


def test_adult_with_pediatric_dosage_is_flagged() -> None:
    quote = "儿童每次 5 mg，每日 3 次，饭后服用（儿童剂量）"
    assert population.mismatched_population(quote, _adult()) is True


def test_adult_with_pediatric_marker_but_no_dosage_is_kept() -> None:
    # 「儿童」单独现身（如「不适用于儿童以外的成人」式叙述）没有剂量，不足以判定
    quote = "成人与儿童的症状表现相似，均以发热咽痛为主"
    assert population.mismatched_population(quote, _adult()) is False


def test_pediatric_profile_is_never_flagged() -> None:
    quote = "儿童每次 5 mg，每日 3 次"
    assert population.mismatched_population(quote, {"age": 8}) is False


def test_missing_age_is_not_judged() -> None:
    quote = "儿童每次 5 mg，每日 3 次"
    assert population.mismatched_population(quote, {}) is False


def test_is_adult_rejects_non_int_age() -> None:
    assert population.is_adult({"age": "37"}) is False
    assert population.is_adult({"age": True}) is False
    assert population.is_adult({"age": 18}) is True
