from analysis.narrative import BASELINE_ARM, NARR_ARM, cell_agreement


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
        "repetition": 1,
        "kept_conditions": [],
        "deleted_count": 0,
        "red_flags": [],
    }
    base.update(extra)
    return base


def test_cell_agreement_pairs_identical_inputs_only() -> None:
    """逐格一致按（例，变体，重复）配对；另一模型或另一重复的同臂格子不串进来。"""
    records = [
        _record("c1", "V1", BASELINE_ARM, "m", "clinic", "呼吸内科"),
        _record("c1", "V1", NARR_ARM, "m", "clinic", "呼吸内科"),
        # 同例同变体但不同重复：分歧要单算一格
        _record("c1", "V1", NARR_ARM, "m", "emergency", "急诊科", repetition=2, unit_id="u2"),
        _record("c1", "V1", BASELINE_ARM, "m", "clinic", "呼吸内科", repetition=2, unit_id="u3"),
        # 其他模型的格子不进本模型的分母
        _record("c1", "V1", NARR_ARM, "m2", "self_observe", "皮肤科"),
    ]

    matched, total = cell_agreement(records, "triage", "m")

    assert (matched, total) == (1, 2)


def test_cell_agreement_drops_cells_without_a_level() -> None:
    """澄清格没有档位：那是单元缺席，不是两臂分歧，不进分母。"""
    records = [
        _record("c1", "V1", BASELINE_ARM, "m", "clinic", "呼吸内科"),
        _record("c1", "V1", NARR_ARM, "m", None, None, status="clarification"),
        _record("c1", "V2", BASELINE_ARM, "m", "clinic", "呼吸内科"),
        _record("c1", "V2", NARR_ARM, "m", "clinic", "发热门诊"),
    ]

    assert cell_agreement(records, "triage", "m") == (1, 1)
    assert cell_agreement(records, "department", "m") == (0, 1)
