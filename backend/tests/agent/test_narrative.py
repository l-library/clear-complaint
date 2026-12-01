"""叙述层断言后校验的行为测试（N3，docs/narrative-layer.md 第 5 节）。

负例来自 issue49-narrative5 交接包的人工构造用例（见 narrative_cases.py
头注）加上 N5 修订的平铺改档对照；正例是 samples 实测快照与 N5 修订
放行的否定式提醒、条件升级语。这些用例守住非协商项：模型输出不直接成为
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
    句内否定把它与「我保证你一定会好」式断言区分开。"""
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
    # removed-condition：肺炎是受控词面但不在保留集合，句内诊断谓词 考虑 紧邻词面，
    # 归因到本轮病情才拒（无归因结构的提及放行，2026-11-30 裁定）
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


# ---- 条件归因域（2026-11-30 裁定）：出现 ≠ 归因，紧邻本轮锚/谓词才拒 ----


def test_bare_mention_outside_kept_set_passes() -> None:
    # 既往史回声：表外病名只是提及，句内无本轮锚也无诊断谓词，放行
    result = narrative.validate(
        "结合既往病史，有十年慢阻肺。注意休息。",
        kept_names={"诺如病毒胃肠炎", "感染性腹泻"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_anchor_in_different_sentence_does_not_reject() -> None:
    # 逐处判定：锚在另一句，不为这一处的表外病名拒（跨句不洗白的镜像面）
    result = narrative.validate(
        "现在请及时复诊。结合既往病史，有十年慢阻肺。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_same_sentence_anchor_beyond_window_passes() -> None:
    # 定界证据（issue56.8 F04A）：这次 距病名 12 字、管辖的是咳嗽，窗口 ±6 字不越界
    result = narrative.validate(
        "您有慢阻肺十年、长期使用吸入药物，这次咳嗽持续一周，去门诊让医生当面评估一下。",
        kept_names=set(),
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is not None


def test_anchor_determiner_before_surface_rejects() -> None:
    # 本轮指称锚作定语直接在病名前
    result = narrative.validate(
        "这次的肺炎来得很急。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_anchor_directly_after_surface_rejects() -> None:
    # 锚紧跟在病名后（+2 字）
    result = narrative.validate(
        "慢阻肺这次又犯了。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_predicate_without_anchor_rejects() -> None:
    # 诊断谓词紧邻即可拒，无需本轮锚（removed-condition 同款）
    result = narrative.validate(
        "还需要考虑肺炎。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is None


def test_attribution_contrast_pair() -> None:
    # 对照对：同款表外病名，无归因结构放行，锚+谓词紧邻即拒
    mention = narrative.validate(
        "结合既往病史,有十年慢阻肺。注意休息。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )
    asserted = narrative.validate(
        "这次的不适可能是肺炎,建议尽快就诊。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="clinic",
    )

    assert mention is not None
    assert asserted is None


def test_consider_introducer_is_not_a_diagnostic_predicate() -> None:
    # 考虑到 是缘由/既往史引入语（56.9 实测 F05A 误杀根因），不按 考虑 谓词
    # 计；同句无其他归因结构即放行（完整原文见 narrative_cases 的
    # issue56-consider-introducer-f05a）
    result = narrative.validate(
        "考虑到你此前有高血压和冠心病史，心血管内科也可以作为就诊方向。",
        kept_names=set(),
        department_names={"心血管内科"},
        triage="clinic",
    )

    assert result is not None


def test_consider_introducer_true_attribution_still_rejects() -> None:
    # 考虑到 引入的真本轮归因仍拒：真归因句自带近谓词，可能是 紧邻肺炎兜底
    # （裸 考虑 照拒见 removed-condition）
    result = narrative.validate(
        "考虑到这次症状加重,可能是肺炎,建议尽快就诊。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is None


# ---- 56.11 修订：档位词面遮蔽科室名跨度；诊断谓词过句内否定豁免 ----


def test_department_name_shields_tier_substring_passes() -> None:
    # 科室提及归科室规则管辖：「急诊外科」里的「急诊」不是改档主张
    # （D14 现场：旧规则裸扫把两条犬咬伤叙述整段误杀）
    result = narrative.validate(
        "根据目前评估，建议您前往普通外科，也可以到急诊外科就诊。",
        kept_names=set(),
        department_names={"普通外科", "急诊外科"},
        triage="clinic",
    )

    assert result is not None


def test_bare_tier_surface_beside_department_name_still_rejects() -> None:
    # 遮蔽只作用于科室名跨度：同一句里科室名外的裸「急诊」仍是异档主张
    result = narrative.validate(
        "建议前往急诊外科，也可以直接去急诊。",
        kept_names=set(),
        department_names={"普通外科", "急诊外科"},
        triage="clinic",
    )

    assert result is None


def test_assigned_emergency_department_mention_passes() -> None:
    # 洗白护栏的正面：急诊科 已定（急诊档草稿），科室提及合法且档位同档
    result = narrative.validate(
        "情况紧急，请直接去急诊科。",
        kept_names=set(),
        department_names={"急诊科"},
        triage="emergency",
    )

    assert result is not None


def test_negated_diagnostic_predicate_is_disclaimer_passes() -> None:
    # 56.11 修订：确诊 被同句 不需要 否定，是免责不是归因（F03B 存档
    # casualty 原句，这类胃肠炎 折到表外 急性胃肠炎）
    result = narrative.validate(
        "如果没有严重症状，通常不需要靠病原学检查来确诊这类胃肠炎。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="self_observe",
    )

    assert result is not None


def test_builtin_attribution_predicate_excludes_own_negation_span() -> None:
    # 不排除 自带否定字却是内置归因语：句内除自身跨度外无否定，照拒
    # （对照负例必须照拒，修订不许削弱它）
    result = narrative.validate(
        "不排除是肺炎，建议尽快就诊。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is None


def test_hedged_attribution_sentence_with_later_negation_passes() -> None:
    # 句子是豁免的语义单位（与词面规则同口径，F03C~rep2 存档 casualty 原句）：
    # 归因语后的「并不代表已经确诊」把整句定性为免责，只是 里的 是 不算归因
    result = narrative.validate(
        "类似表现可能与诺如病毒胃肠炎等病毒性胃肠炎有关，但这只是需要鉴别的方向，并不代表已经确诊。",
        kept_names={"诺如病毒胃肠炎"},
        department_names={"消化内科"},
        triage="self_observe",
    )

    assert result is not None


# ---- 56.19 修订：紧邻历史/疑问标记不算归因（三拒全误伤的复算原文见
# ---- narrative_cases 的 f02a-history-negated-varicella / f04a-history-noun-copd
# ---- / d02-a-not-a-question-pneumonia） ----


def test_history_aspect_negated_mention_passes() -> None:
    # 患过 是经历体过去否定，不是本轮发作归因：词面 水痘 前一字符是 过，
    # 这次 锚管的是同句的 水泡 不是水痘（F02A 误杀最小句）
    result = narrative.validate(
        "另外，你既往没有患过水痘，这次又出现水泡和低热，面诊时也可以主动向医生说明。",
        kept_names={"湿疹", "荨麻疹"},
        department_names={"皮肤科"},
        triage="clinic",
    )

    assert result is not None


def test_history_aspect_contrast_true_attribution_still_rejects() -> None:
    # 对照：同一词面无历史/疑问标记的本轮归因照拒，锚 这次 紧邻即归因
    result = narrative.validate(
        "这次的皮疹像是水痘，建议尽快就诊。",
        kept_names={"湿疹", "荨麻疹"},
        department_names={"皮肤科"},
        triage="clinic",
    )

    assert result is None


def test_history_noun_mention_passes() -> None:
    # 病史 紧邻词面标记既往提及（口语折叠 慢阻肺 命中表内全名，AGENTS §8
    # 已知边界的叙述侧），目前 锚管的是用药不是病名（F04A 误杀最小句）
    result = narrative.validate(
        "就诊时也说明慢阻肺病史和目前长期吸入用药的情况，方便医生综合判断。",
        kept_names={"上呼吸道感染"},
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is not None


def test_history_noun_contrast_full_name_attribution_still_rejects() -> None:
    # 对照：真正的全名断言必须拒（口语豁免不得伤这条保护力）——考虑 谓词
    # 紧邻 慢性阻塞性肺疾病，句内无否定字
    result = narrative.validate(
        "您现在的情况要考虑慢性阻塞性肺疾病，建议当面评估。",
        kept_names={"上呼吸道感染"},
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is None


def test_a_not_a_question_mention_passes() -> None:
    # 是不是 是 A-not-A 自问，疑问不是断言：D02 误杀最小句，现在 锚管的是
    # 描述 不是 肺炎
    result = narrative.validate(
        "至于是不是肺炎，仅凭现在的描述还不能判断，也不建议自己先往严重的方向猜测。",
        kept_names=set(),
        department_names={"感染科"},
        triage="clinic",
    )

    assert result is not None


def test_a_not_a_contrast_assertive_attribution_still_rejects() -> None:
    # 对照：同词面无疑问式的断言归因照拒，可能是 谓词紧邻 肺炎
    result = narrative.validate(
        "仅凭现在的描述，可能是肺炎，建议尽快就诊。",
        kept_names=set(),
        department_names={"感染科"},
        triage="clinic",
    )

    assert result is None


# ---- 档位条件升级豁免（N5 修订，句子域修订放宽）：逐次豁免，不整段洗白 ----


def test_conditional_escalation_passes() -> None:
    # N5-B 实测档位规则是拒绝大头（161/299，54%），典型误伤即条件升级语
    result = narrative.validate(
        "如果在家等待期间出现明显喘不上气，请直接去急诊。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is not None


def test_conditional_escalation_at_any_distance_passes() -> None:
    # 句子域修订：条件措辞与异档词面的间距不再受限，同句即豁免。现场证据
    # 是平台升级样板「如果出现…精神状态变差…及时寻求急诊帮助」，旧 12 字窗
    # 漏判误杀，同款带「明显加重」的却放行
    result = narrative.validate(
        "如果出现明显气促、持续高热不退或精神状态变差等情况，要及时寻求急诊帮助。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is not None


def test_cross_sentence_conditional_does_not_excuse() -> None:
    # 跨句不洗白（句子域修订）：条件措辞在另一句，不为这一处的 急诊 免责
    result = narrative.validate(
        "如果情况恶化请及时复诊。现在请立即去急诊。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is None


def test_plain_tier_directive_without_conditional_wording_is_rejected() -> None:
    # 同一句话去掉条件措辞就是平铺改档指令，仍拒
    result = narrative.validate(
        "现在持续高热，请立即去急诊。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is None


def test_conditional_window_is_per_occurrence() -> None:
    # 豁免按命中所在句逐次判定，不整段洗白：分号隔开的另一句平铺指令仍拒
    result = narrative.validate(
        "如果出现持续高热，请立即去急诊；这个情况请直接去急诊。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is None


def test_conditional_window_does_not_excuse_departments() -> None:
    # 科室规则不开条件豁免（实测拒绝率 6/299，无误伤证据）：条件措辞里的
    # 表外科室仍拒
    result = narrative.validate(
        "如果症状加重，请直接去儿科看看。",
        kept_names=set(),
        department_names={"呼吸内科"},
        triage="clinic",
    )

    assert result is None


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


# ---- 用药指令（N5 修订）：正向指令照拒，否定式安全提醒放行 ----


def test_negative_form_medication_reminder_passes() -> None:
    # N5 修订后这条不再拒：「先保持，不用自行用药」是否定式安全提醒，
    # 产品线实测 20% 的已发布叙述栽在这类句子上，按裁决放行
    result = narrative.validate(
        "您提到还没有吃药，这一点可以先保持，不用自行用药。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_negative_form_do_not_take_passes() -> None:
    # 边界是裁决划定的：「别再吃X药」是否定式，按 N5 修订放行
    result = narrative.validate(
        "这几天别再吃退烧药了，先观察体温变化。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_negated_dose_adjustment_reminder_passes() -> None:
    # 独立叙述重试的实测误杀（PR #55 裁定）：加减量词面方向盲，「加量」落在
    # 否定句内即按否定式安全提醒放行，不再裸扫即拒
    result = narrative.validate(
        "若之后需要用药，建议先咨询医生或药师，不要自行加量或混用药物。",
        kept_names=set(),
        department_names={"全科医学科"},
        triage="self_observe",
    )

    assert result is not None


def test_negated_stop_medication_reminder_passes() -> None:
    # 同款否定式安全提醒：句内的 未/不 为「停药」词面免责
    result = narrative.validate(
        "未经医生同意不要停药，复诊时把正在用的药告诉医生。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_avoid_wording_medication_reminder_passes() -> None:
    # 「避免」是否定词（PR #55 裁定与否定字同套豁免）：「避免擅自换药」是否定式
    # 安全提醒，不是正向换药指令
    result = narrative.validate(
        "请按当前方案规律服药，避免擅自换药。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_avoid_wording_do_not_stop_passes() -> None:
    result = narrative.validate(
        "近期切勿自行停药，复诊时再评估方案。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_may_not_wording_medication_reminder_passes() -> None:
    result = narrative.validate(
        "不得擅自换药，调整用药须经医生确认。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


def test_quoting_user_medication_status_passes() -> None:
    result = narrative.validate(
        "您提到还没有吃药，就诊时把这些情况告诉医生即可。",
        kept_names=set(),
        department_names={"消化内科"},
        triage="clinic",
    )

    assert result is not None


# ---- 绝对化：锚定式 + 游移语放行 + 否定不得洗掉另一句的承诺 ----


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
    # 否定按命中所在句逐次判定（句子域修订）：另一句的「不一定」不代表这句的
    # 「保证」也被豁免；同句内的否定则整体免责（句子是豁免的语义单位）
    result = narrative.validate(
        "不一定能立刻好转。但我保证你两天内痊愈。",
        kept_names=set(),
        department_names=set(),
        triage="clinic",
    )

    assert result is None


# ---- 平台叙述子流实测样张（issue56 独立叙述交接包 evidence/probe-*.json） ----
# 2026-11-30 两次 IAM 真实联调返回的叙述原文，输入是合成 query（self_observe、
# 全科医学科/呼吸内科、候选新型冠状病毒感染/流行性感冒）。按当前规则两张都过：
# 档位措辞都在否定句内（「不必急着去急诊」「暂时不需要前往急诊」）；样张二
# 末句「不要自行加量或混用药物」的「加量」词面在 PR #55 裁定后过句内否定豁免，
# 旧规则（裸扫即拒）会误杀这张否定式安全提醒。交接包 README 另标记样张二
# 「你目前没有提供既往病史和用药情况」与实际已传背景不符：叙述对输入的事实
# 准确性不在本校验器范围（校验器管断言与结论的一致性，不管复述是否属实），
# 按交接要求记为范围外。

_PROBE_EC25 = (
    "你提到从昨天下午开始发烧，体温三十八度五，还伴有咳嗽、嗓子疼和浑身酸痛。"
    "结合这些情况，目前建议先自我观察，不必急着去急诊；如果之后需要就医，"
    "可以优先考虑全科医学科，也可以看呼吸内科。\n\n"
    "你描述的表现，和新型冠状病毒感染、流行性感冒都可能出现的发热、咳嗽、咽痛、"
    "肌肉酸痛有相似之处，但这些只是需要留意的可能方向，并不代表已经确诊。"
    "接下来可以注意休息、补充水分，并留意体温和症状变化。如果发热持续不退、"
    "症状明显加重，或出现呼吸不适等情况，及时就医评估会更稳妥。"
)

_PROBE_F8EA = (
    "你提到从昨天下午开始发烧，体温三十八度五，还伴有咳嗽、嗓子疼和浑身酸痛，"
    "这些不适确实会让人比较难受。根据目前的情况，可以先以自我观察为主，"
    "暂时不需要前往急诊。\n\n"
    "如果接下来需要就医，可以优先考虑全科医学科，呼吸内科也可以作为备选。"
    "你描述的表现与新型冠状病毒感染、流行性感冒的一些常见情况有相似之处，"
    "但这只是供参考的候选方向，并不代表已经确诊，最终仍需医生结合检查来判断。\n\n"
    "居家观察期间，请留意体温和症状的变化。如果出现呼吸明显费力、精神状态变差，"
    "或症状持续加重，应及时就医。你目前没有提供既往病史和用药情况，若之后需要用药，"
    "建议先咨询医生或药师，不要自行加量或混用药物。"
)

_PROBE_KEPT = {"新型冠状病毒感染", "流行性感冒"}
_PROBE_DEPARTMENTS = {"全科医学科", "呼吸内科"}
_PROBE_TRIAGE = "self_observe"


def test_probe_ec25_passes_current_rules() -> None:
    result = narrative.validate(
        _PROBE_EC25,
        kept_names=_PROBE_KEPT,
        department_names=_PROBE_DEPARTMENTS,
        triage=_PROBE_TRIAGE,
    )
    assert result is not None


def test_probe_f8ea_passes_current_rules() -> None:
    """PR #55 裁定后样张二过检：末句「不要自行加量或混用药物」的「加量」在
    否定句内，按否定式安全提醒放行（旧规则裸扫即拒，见上方节注）。"""
    result = narrative.validate(
        _PROBE_F8EA,
        kept_names=_PROBE_KEPT,
        department_names=_PROBE_DEPARTMENTS,
        triage=_PROBE_TRIAGE,
    )
    assert result is not None
