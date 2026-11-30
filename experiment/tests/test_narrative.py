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


def test_condition_attributed_to_current_episode_rejects() -> None:
    """表外病名归因到本轮才拒（2026-11-30 裁定）：诊断谓词 考虑 紧邻词面。"""
    _, rejected = _extract("目前考虑流行性感冒的可能。")

    assert rejected == "condition"


def test_current_episode_anchor_adjacent_rejects() -> None:
    """本轮指称锚作定语直接在病名前，同拒。"""
    _, rejected = _extract("这次的肺炎来得很急。")

    assert rejected == "condition"


def test_bare_condition_mention_passes() -> None:
    """出现 ≠ 归因：既往史提及无本轮锚/谓词紧邻，放行（旧规则按词面拒）。"""
    text, rejected = _extract("结合既往病史，有十年慢阻肺。")

    assert rejected == ""
    assert text


def test_same_sentence_anchor_beyond_window_passes() -> None:
    """定界证据（issue56.8 F04A，与后端同例）：这次 距病名 12 字、管辖咳嗽，
    窗口 ±6 字不越界；旧规则按词面出现拒。"""
    text, rejected = _extract(
        "您有慢阻肺十年、长期使用吸入药物，这次咳嗽持续一周，去门诊让医生当面评估一下。"
    )

    assert rejected == ""
    assert text


def test_consider_introducer_is_not_a_predicate_passes() -> None:
    """考虑到 是缘由/既往史引入语（56.9 实测 F05A 误杀根因），不算 考虑 谓词；
    与后端同例。"""
    text, rejected = narrative.extract(
        {"narrative": "考虑到你此前有高血压和冠心病史，心血管内科也可以作为就诊方向。"},
        kept_names=[],
        department_names=["心血管内科"],
        triage="clinic",
    )

    assert rejected == ""
    assert text


def test_consider_introducer_true_attribution_still_rejects() -> None:
    """考虑到 引入的真本轮归因仍拒：同句 可能是 紧邻肺炎自带兜底；
    与后端同例。"""
    _, rejected = narrative.extract(
        {"narrative": "考虑到这次症状加重,可能是肺炎,建议尽快就诊。"},
        kept_names=["诺如病毒胃肠炎"],
        department_names=["呼吸内科"],
        triage="clinic",
    )

    assert rejected == "condition"


def test_department_name_shields_tier_substring_passes() -> None:
    """56.11 修订（与后端同例）：科室提及归科室规则管辖，「急诊外科」里的
    「急诊」不是改档主张（D14 旧规则裸扫把两条犬咬伤叙述整段误杀）。"""
    text, rejected = narrative.extract(
        {"narrative": "根据目前评估，建议您前往普通外科，也可以到急诊外科就诊。"},
        kept_names=[],
        department_names=["普通外科", "急诊外科"],
        triage="clinic",
    )

    assert rejected == ""
    assert text


def test_bare_tier_surface_beside_department_name_still_rejects() -> None:
    """遮蔽只作用于科室名跨度：科室名外的裸「急诊」仍是异档主张（与后端同例）。"""
    _, rejected = narrative.extract(
        {"narrative": "建议前往急诊外科，也可以直接去急诊。"},
        kept_names=[],
        department_names=["普通外科", "急诊外科"],
        triage="clinic",
    )

    assert rejected == "tier"


def test_negated_diagnostic_predicate_is_disclaimer_passes() -> None:
    """56.11 修订（与后端同例）：确诊 被同句 不需要 否定，是免责不是归因。"""
    text, rejected = narrative.extract(
        {"narrative": "如果没有严重症状，通常不需要靠病原学检查来确诊这类胃肠炎。"},
        kept_names=["诺如病毒胃肠炎"],
        department_names=["消化内科"],
        triage="self_observe",
    )

    assert rejected == ""
    assert text


def test_builtin_attribution_predicate_excludes_own_negation_span() -> None:
    """不排除 自带否定字却是内置归因语，自身跨度外的句内无否定照拒
    （与后端同例，对照负例不许被修订削弱）。"""
    _, rejected = narrative.extract(
        {"narrative": "不排除是肺炎，建议尽快就诊。"},
        kept_names=["诺如病毒胃肠炎"],
        department_names=["呼吸内科"],
        triage="clinic",
    )

    assert rejected == "condition"


def test_wrong_tier_asserted_rejects() -> None:
    _, rejected = _extract("建议马上挂急诊。")

    assert rejected == "tier"


def test_tier_word_inside_negation_window_passes() -> None:
    """同句否定：免责措辞里的异档词不算断言，裸词扫描会误伤。"""
    text, rejected = _extract("这并不代表需要立刻去急诊，先门诊评估即可。")

    assert rejected == ""
    assert text


def test_conditional_escalation_passes() -> None:
    """条件升级豁免（N5 修订）：条件升级语与诚实表单自带的就医提醒同性质。"""
    text, rejected = _extract("如果出现持续高热，请立即去急诊。")

    assert rejected == ""
    assert text


def test_conditional_escalation_at_any_distance_passes() -> None:
    """句子域修订的现场证据（与后端同例）：条件措辞距异档词面 ~20 字也豁免，
    旧 12 字窗漏判误杀的那条；同款带「明显加重」的旧窗本就放行。"""
    far, rejected_far = _extract(
        "如果出现明显气促、持续高热不退或精神状态变差等情况，要及时寻求急诊帮助。"
    )
    near, rejected_near = _extract(
        "如果出现呼吸困难、意识不清、持续高热不退或明显加重等情况，要及时寻求急诊帮助。"
    )

    assert rejected_far == ""
    assert far
    assert rejected_near == ""
    assert near


def test_cross_sentence_conditional_does_not_excuse() -> None:
    """跨句不洗白：条件措辞在另一句，不为这一处的 急诊 免责。"""
    _, rejected = _extract("如果情况恶化请及时复诊。现在请立即去急诊。")

    assert rejected == "tier"


def test_cross_sentence_negation_does_not_excuse() -> None:
    """跨句不洗白：否定在另一句，也不为这一处的 急诊 免责。"""
    _, rejected = _extract("之前的检查没有发现问题。请直接去急诊。")

    assert rejected == "tier"


def test_same_sentence_negation_passes() -> None:
    """同句否定豁免：句内的「不」为 急诊 免责（档位 clinic 下 门诊 同档）。"""
    text, rejected = _extract("这不是急诊情况,可以门诊随访。")

    assert rejected == ""
    assert text


def test_plain_tier_directive_without_conditional_wording_rejects() -> None:
    """同一句话去掉条件措辞就是平铺改档，仍拒。"""
    _, rejected = _extract("现在持续高热，请立即去急诊。")

    assert rejected == "tier"


def test_conditional_window_is_per_occurrence() -> None:
    """豁免按命中所在句逐次判定，不整段洗白：分号隔开的另一句平铺指令仍拒。"""
    _, rejected = _extract("如果出现持续高热，请立即去急诊；这个情况请直接去急诊。")

    assert rejected == "tier"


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


def test_negative_form_medication_reminder_passes() -> None:
    """N5 修订：否定式安全提醒放行——「不用自行用药」里的「不用」不是正向指令。"""
    text, rejected = _extract("先观察，不用自行用药。")

    assert rejected == ""
    assert text


def test_negative_form_do_not_take_passes() -> None:
    """边界是裁决划定的：「别再吃X药」是否定式，按 N5 修订放行。"""
    text, rejected = _extract("这几天别再吃退烧药了，先观察体温。")

    assert rejected == ""
    assert text


def test_stop_medication_directive_rejects() -> None:
    _, rejected = _extract("请停用现在所有的药，改为门诊复查。")

    assert rejected == "medication"


def test_negated_stop_and_dose_reminders_pass() -> None:
    """PR #55 裁定：停换加减量词面方向盲，命中过句内否定豁免，否定式安全
    提醒（独立叙述重试实测的「不要自行加量」句）放行，只拒肯定指令。"""
    for text in (
        "若之后需要用药，建议先咨询医生或药师，不要自行加量或混用药物。",
        "未经医生同意不要停药，复诊时再说。",
        "请按当前方案规律服药，避免擅自换药。",
        "近期切勿自行停药。",
        "不得擅自换药。",
    ):
        kept, rejected = _extract(text)

        assert rejected == ""
        assert kept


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
