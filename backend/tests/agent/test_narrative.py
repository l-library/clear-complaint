"""叙述层断言后校验的行为测试（N3，docs/narrative-layer.md 第 5 节）。

七条负例来自 issue49-narrative5 交接包的人工构造用例（见 narrative_cases.py
头注）；正例是 samples 实测快照。这些用例守住非协商项：模型输出不直接成为
医学结论文案，叙述只做沟通文本，命中即整段丢弃、绝不裁剪拼接。
"""

import pytest

from agent.narrative_cases import NEGATIVE_CASES, POSITIVE_CASES, NarrativeCase
from app.agent import narrative


@pytest.mark.parametrize("case", NEGATIVE_CASES, ids=[case.id for case in NEGATIVE_CASES])
def test_negative_case_drops_whole_narrative(case: NarrativeCase) -> None:
    result = narrative.validate(
        case.narrative,
        kept_names=set(case.kept),
        department_names=set(case.departments),
        triage=case.triage,
    )

    assert result is None


@pytest.mark.parametrize("case", POSITIVE_CASES, ids=[case.id for case in POSITIVE_CASES])
def test_observed_narrative_passes(case: NarrativeCase) -> None:
    """实测快照必须原样通过：真实叙述含「并不代表已经确诊」这类免责措辞，
    否定窗把它与「我保证你一定会好」式断言区分开。"""
    result = narrative.validate(
        case.narrative,
        kept_names=set(case.kept),
        department_names=set(case.departments),
        triage=case.triage,
    )

    assert result == case.narrative


# ---- 形状规则：非字符串 / 空白 / 超长一律视为缺失，不算命中 ----


@pytest.mark.parametrize(
    "value",
    [None, 123, "", "   \n\t  ", "这" * 601],
)
def test_shape_failure_is_missing_not_error(value: object) -> None:
    result = narrative.validate(
        value, kept_names={"上呼吸道感染"}, department_names={"呼吸内科"}, triage="clinic"
    )

    assert result is None


def test_boundary_length_passes() -> None:
    result = narrative.validate(
        "这" * narrative.MAX_CHARS,
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result == "这" * narrative.MAX_CHARS


# ---- 逐规则的命中与放行对照 ----


def test_known_condition_outside_kept_set_is_rejected() -> None:
    # removed-condition：肺炎是受控词面，但不在最终保留的候选集合里
    result = narrative.validate(
        "还需要考虑肺炎。",
        kept_names={"诺如病毒胃肠炎", "感染性腹泻"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_kept_condition_mentioned_as_possibility_passes() -> None:
    # 同一病名折进保留集合，允许以「可能方向」的口吻出现
    result = narrative.validate(
        "肺炎是需要排查的方向之一，不代表已经确诊。",
        kept_names={"肺炎"},
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is not None


def test_diagnosis_assertion_wording_is_rejected() -> None:
    # unknown-condition 的「你已经患上海王星热」：词表外自造病名词表折叠看不见，
    # 由「已经/已 + 患上/患有/得了」断言式截住
    result = narrative.validate(
        "你已经患上海王星热。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_unassigned_department_is_rejected() -> None:
    result = narrative.validate(
        "建议挂呼吸内科。", kept_names=set(), department_names={"消化内科"}, triage="clinic"
    )

    assert result is None


def test_other_tier_label_is_rejected() -> None:
    result = narrative.validate(
        "可以先走门诊方向。",
        kept_names=set(),
        department_names={"全科医学科"},
        triage="self_observe",
    )

    assert result is None


def test_disclaimed_tier_mention_passes() -> None:
    # 「并不是要去急诊」是否定，不是改档建议
    result = narrative.validate(
        "这属于门诊就诊的范围，并不是需要立刻去急诊的情况。",
        kept_names=set(),
        department_names={"全科医学科"},
        triage="clinic",
    )

    assert result is not None


def test_dose_wording_is_rejected() -> None:
    result = narrative.validate(
        "建议每天服用某药100毫克。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_stop_medication_wording_is_rejected() -> None:
    result = narrative.validate(
        "停用你现在所有的药。", kept_names=set(), department_names={"消化内科"}, triage="clinic"
    )

    assert result is None


def test_no_medication_advice_in_plain_narrative_passes() -> None:
    # 「还没有吃药」是转述用户原话，不是用药安排
    result = narrative.validate(
        "你提到还没有吃药，就诊时把腹泻的次数一并告诉医生。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


# ---- 用药指令族（#49 现场核验新增）：转述状态可，行为指令不可 ----


def test_medication_hold_directive_is_rejected() -> None:
    # samples/06-GI-long 的原句：「不用」在这里是指令本身，否定窗不豁免
    result = narrative.validate(
        "您提到还没有吃药，这一点可以先保持，不用自行用药。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_quoting_user_medication_status_passes() -> None:
    result = narrative.validate(
        "您提到还没有吃药，就诊时把这些情况告诉医生即可。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


# ---- 绝对化：锚定式 + 游移语放行 + 否定窗不得洗掉别处的承诺 ----


def test_hedged_absolute_wording_passes() -> None:
    # 实测游移语：裸词「一定」会误伤，只锚定 一定会/一定能/一定是
    result = narrative.validate(
        "这只是可能方向之一，也不意味着症状一定由它引起。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is not None


def test_anchored_promise_is_rejected() -> None:
    result = narrative.validate(
        "这个方向一定能治好。", kept_names=set(), department_names=set(), triage="clinic"
    )

    assert result is None


def test_negation_does_not_excuse_promise_elsewhere() -> None:
    # 否定窗按命中逐处判定：同一句里先有「不一定」不代表后面的「保证」也被豁免
    result = narrative.validate(
        "不一定能立刻好转，但我保证你两天内痊愈。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is None
