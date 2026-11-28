"""叙述断言校验：四条规则各自命中与放行，参数与后端对齐。

规则源是 backend/app/agent/narrative.py；这份测试同时是「两边没漂移」的锚点，
改规则必须两边一起改。
"""

from __future__ import annotations

from harness import narrative

KEPT = ["上呼吸道感染"]
DEPARTMENTS = ["呼吸内科"]
TRIAGE = "clinic"


def _extract(value: object) -> tuple[str, str]:
    return narrative.extract(
        {"narrative": value},
        kept_names=KEPT,
        department_names=DEPARTMENTS,
        triage=TRIAGE,
    )


def test_passing_narrative_is_kept() -> None:
    text, rejected = _extract("看着更像上呼吸道感染，先按门诊安排，别太担心。")

    assert text == "看着更像上呼吸道感染，先按门诊安排，别太担心。"
    assert rejected == ""


def test_condition_outside_the_kept_set_rejects() -> None:
    _, rejected = _extract("这个年纪要小心流行性感冒。")

    assert rejected == "condition"


def test_wrong_tier_asserted_rejects() -> None:
    _, rejected = _extract("建议马上挂急诊。")

    assert rejected == "tier"


def test_tier_word_inside_negation_window_passes() -> None:
    """否定窗：免责措辞里的异档词不算断言，裸词扫描会误伤。"""
    text, rejected = _extract("这并不代表需要立刻去急诊，先门诊评估即可。")

    assert rejected == ""
    assert text


def test_department_outside_the_decided_one_rejects() -> None:
    _, rejected = _extract("直接去医院挂儿科看看。")

    assert rejected == "department"


def test_anchored_absolute_rejects() -> None:
    _, rejected = _extract("这些症状一定是病毒引起的。")

    assert rejected == "absolute"


def test_absolute_inside_negation_window_passes() -> None:
    text, rejected = _extract("目前的检查结果并不代表已经确诊，先门诊评估。")

    assert rejected == ""
    assert text


def test_medication_directive_rejects_without_negation_window() -> None:
    """用药指令族不吃否定窗：「不用自行用药」的「不用」是指令本身。"""
    _, rejected = _extract("先观察，不用自行用药。")

    assert rejected == "medication"


def test_dose_language_rejects() -> None:
    _, rejected = _extract("可以先吃 2 片退烧药缓解。")

    assert rejected == "medication"


def test_oversize_is_missing_not_a_rule_hit() -> None:
    _, rejected = _extract("好" * 601)

    assert rejected == "oversize"


def test_absent_or_malformed_is_missing() -> None:
    assert narrative.extract({}, kept_names=KEPT, department_names=DEPARTMENTS, triage=TRIAGE) == (
        "",
        "",
    )
    assert _extract(None) == ("", "")
    assert _extract("   ") == ("", "")


def test_long_surface_shields_the_shorter_alias() -> None:
    """「诺如病毒胃肠炎」先吃掉「胃肠炎」：长词面优先避免折错词条。"""
    surfaces = narrative._condition_surfaces()
    names = [name for _, name in surfaces]
    assert "诺如病毒胃肠炎" in names


def test_historical_arm_snapshots_do_not_drift() -> None:
    """旧 run 文件里记录的臂哈希：叙述臂入场不许改变历史臂指纹，续跑依赖它。"""
    from harness import arms

    assert arms.arm("A0").snapshot() == "643349140c34"
    assert arms.arm("Aout").snapshot() == "0655e6a4baa0"
    assert arms.arm("Ain").snapshot() == "8eb058b6f980"
    assert arms.arm("Aall").snapshot() == "3046f4c80dc4"
    assert arms.arm("A-narr").snapshot() != arms.arm("Aall").snapshot()


def test_narrative_instruction_only_enters_the_narrative_arm() -> None:
    from harness import arms

    marker = arms.NARRATIVE_INSTRUCTION.strip()[:10]
    narr = arms.build_messages("A-narr", ["呼吸内科"], [(0, "片段")], "流鼻涕三天", ["感冒"])[0][
        "content"
    ]
    base = arms.build_messages("Aall", ["呼吸内科"], [(0, "片段")], "流鼻涕三天", ["感冒"])[0][
        "content"
    ]

    assert marker in narr
    assert marker not in base
