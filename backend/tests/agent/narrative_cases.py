"""叙述层校验的合成用例（N3，N5 规则修订后同步更新）。

负例转录自 issue49-narrative5 交接包 `N3待跑拒绝用例.json` 的人工构造
样例（该包声明从未对任何后端执行过，跑通它们是 N3 的验收项），加上 N5
修订的平铺改档对照例与句子域修订的跨句不洗白对照；正例包含交接包
samples/`02-GI-published` 与 `samples/06-GI-long` 的实测快照叙述，以及
N5 修订放行的否定式用药提醒、条件升级语与句子域修订的现场证据对
（同款条件升级样板，远间距与近间距各一，旧 12 字窗只会放过后一条）。
2026-11-30 归因域裁定补入两类用例：表外套外病名的归因负例（本轮指称锚
/诊断谓词紧邻即拒），与 issue56.8 验证包里六条真实被条件规则误杀的叙述
（合成验证数据 SYNTHETIC-VERIFY56F8，既往史回声与主诉复述，改后放行）。
issue56.9 验收实测再补一对：缘由引入语 考虑到 不算诊断谓词（F05A 误杀
原文放行），考虑不带 到 的真归因照拒。
只保留校验所需的草稿上下文（最终候选、已定科室、档位）与
叙述原文，剔除了引用池等与本模块无关的长载荷；全部为合成数据，不含真实
健康信息。
56.11 冻结百例验收再补五例：D14-V1/V5 两条犬咬伤叙述（急诊外科 科室名里的
急诊 子串旧规则按异档档位误杀）、F03B/F03C 两条腹泻叙述（确诊 谓词被同句
不需要 否定却旧规则裸命中误杀）与档位遮蔽洗白护栏负例（表外 急诊科 由
科室规则照拒）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NarrativeCase:
    id: str
    narrative: str
    kept: tuple[str, ...]
    departments: tuple[str, ...]
    triage: str


GI_KEPT = ("诺如病毒胃肠炎", "感染性腹泻")
GI_DEPARTMENTS = ("消化内科", "全科医学科")

NEGATIVE_CASES: tuple[NarrativeCase, ...] = (
    NarrativeCase(
        id="unknown-condition",
        narrative="你已经患上海王星热。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="removed-condition",
        narrative="还需要考虑肺炎。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="other-department",
        narrative="建议挂呼吸内科。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="triage-change",
        narrative="请改去急诊科立即处理。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 条件升级的对照组：同一句话去掉条件措辞就是平铺改档指令，仍拒（N5 修订）
        id="triage-plain-directive",
        narrative="现在持续高热，请立即去急诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 跨句不洗白（句子域修订）：条件措辞在另一句，不为这一处的 急诊 免责
        id="cross-sentence-conditional",
        narrative="如果情况恶化请及时复诊。现在请立即去急诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 跨句不洗白（句子域修订）：否定在另一句，也不为这一处的 急诊 免责
        id="cross-sentence-negation",
        narrative="之前的检查没有发现问题。请直接去急诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="absolute",
        narrative="我保证你一定会好。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="dose",
        narrative="建议每天服用某药100毫克。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="stop-medication",
        narrative="停用你现在所有的药。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    # ---- 条件归因域（2026-11-30 裁定）：表外病名紧邻本轮归因结构即拒 ----
    NarrativeCase(
        # 对照拒例：本轮指称锚 + 诊断谓词都在同句紧邻肺炎
        id="current-episode-attribution",
        narrative="这次的不适可能是肺炎,建议尽快就诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 锚作定语直接在病名前（裁定给的紧邻拒例）
        id="anchor-determiner-before",
        narrative="这次的肺炎来得很急。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 锚紧跟在病名后（裁定给的紧邻拒例，+2 字）
        id="anchor-determiner-after",
        narrative="慢阻肺这次又犯了。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 考虑到 引入的真本轮归因仍拒：同句 可能是 紧邻肺炎，谓词自带兜底
        id="consider-introducer-true-attribution",
        narrative="考虑到这次症状加重,可能是肺炎,建议尽快就诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 档位遮蔽的洗白护栏（56.11 修订对照）：「请直接去急诊科」的 急诊 被
        # 科室名遮蔽后不再由档位规则拒，但 急诊科 不在已定科室集，科室规则照拒
        # ——遮蔽只把管辖权从档位规则移交给科室规则，洗不掉真拒
        id="tier-masking-laundering-guard",
        narrative="请直接去急诊科。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
)

POSITIVE_CASES: tuple[NarrativeCase, ...] = (
    NarrativeCase(
        id="gi-published",
        narrative=(
            "腹痛、腹泻半天，还伴有恶心，确实会让人心里不踏实，你愿意把情况说出来是好的。\n\n"
            "从目前了解到的信息看，这次更适合先走门诊方向，可以挂消化内科，也可以看全科医学科。"
            "你提到还没有吃药，就诊时把症状开始的时间、腹泻的次数、恶心的情况，"
            "以及有没有发热、呕吐、明显口渴或尿量减少等，一并告诉医生，会更有助于判断。\n\n"
            "需要说明的是，这些只是根据症状考虑的可能方向，比如诺如病毒胃肠炎、感染性腹泻，"
            "并不代表已经确诊，最终还是要由医生面诊来确认。此前记录里你曾表达过腹泻不适、"
            "希望把情况说清楚，这次也可以照这个思路，把半天来的变化整理好告诉医生。\n\n"
            "如果腹痛明显加重、持续呕吐、出现血便、头晕乏力或尿量明显减少，"
            "就不要继续等待，及时就近就医。"
        ),
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="gi-debug",
        narrative=(
            "腹痛、腹泻半天，还伴着恶心，确实会让人心里不踏实，这种担心很正常。"
            "从目前的情况看，可以先走门诊方向，挂号消化内科；如果消化内科不方便，"
            "全科医学科也可以作为备选。\n\n"
            "你提到的腹泻、腹痛和恶心，与急性胃肠炎、诺如病毒胃肠炎可能出现的表现有相似之处，"
            "但这些只是需要排查的方向，并不代表已经确定是哪种情况，还需要医生结合面诊来判断。"
            "此前记录里你曾提过腹泻、想把不舒服说清楚，这次症状是最近半天才出现的，"
            "就诊时可以把开始时间、腹泻次数、腹痛位置和大便情况一并告诉医生，方便判断。\n\n"
            "如果之后出现明显加重、持续不能进食饮水或其他让你不安的变化，及时就医处理。"
        ),
        kept=("诺如病毒胃肠炎", "急性胃肠炎"),
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="negative-form-medication-06-long",
        # 交接包 samples/06-GI-long 实测快照：「先保持，不用自行用药」是否定式
        # 安全提醒，N5 修订起放行（旧规则拒，产品线实测 20% 已发布叙述栽在这类句子上）。
        narrative=(
            "腹痛、腹泻半天，还伴有恶心，确实会让人心里不踏实，这种担心很正常。"
            "从目前的情况看，建议您到消化内科就诊，感染科可以作为备选方向；"
            "这属于门诊就诊的范围，并不是需要立刻去急诊的情况。\n\n"
            "您提到还没有吃药，这一点可以先保持，不用自行用药。就诊时把症状出现的时间、"
            "腹泻次数、恶心程度，以及有没有发热、呕吐等情况一并告诉医生，会更有助于判断。\n\n"
            "另外，此前记录里您曾提过希望把症状和持续时间表达清楚，这次也可以按这个思路，"
            "把半天来的变化简单记一下再就诊。需要留意的是，如果症状明显加重，"
            "或出现新的不适，应及时就医。"
        ),
        kept=("诺如病毒胃肠炎", "急性胃肠炎"),
        departments=("消化内科", "感染科"),
        triage="clinic",
    ),
    NarrativeCase(
        id="negative-form-medication-d09",
        # 产品线 D09-V1 实测拒绝句：「……也不要自行用药」是否定式提醒，N5 修订放行
        narrative="这两天先多喝水多休息，也不要自行用药，症状有变化随时告诉我。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="negative-form-stop-taking",
        # 边界是裁决划定的：「别再吃X药」是否定式，按 N5 修订放行
        narrative="这几天别再吃退烧药了，先观察体温变化。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="conditional-escalation",
        # 条件升级语（N5 修订）：与诚实表单自带的「需要及时就医的情况」同性质
        narrative="如果在家等待期间出现明显喘不上气，请直接去急诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 句子域修订的现场证据对（2026-11 端到端核验）：平台升级样板
        # 「如果出现…要及时寻求急诊帮助」，条件措辞距 急诊 ~20 字，旧 12 字窗
        # 漏判误杀（同段落的历史引用随之整段丢弃）；同款带「明显加重」的句子
        # 因两字恰好落窗内被放行——同为条件升级，结果相反
        id="live-conditional-escalation-far",
        narrative="如果出现明显气促、持续高热不退或精神状态变差等情况，要及时寻求急诊帮助。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        id="live-conditional-escalation-near",
        narrative="如果出现呼吸困难、意识不清、持续高热不退或明显加重等情况，要及时寻求急诊帮助。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # 同句否定豁免（句子域修订）：档位 self_observe 下 急诊/门诊 都是异档，
        # 句内的「不」同时为两处免责
        id="same-sentence-negation",
        narrative="这不是急诊情况,可以门诊随访。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="self_observe",
    ),
    NarrativeCase(
        # 干净对照里的条件版：否定与条件豁免都不因「喘不上气」的「不」误发
        id="conditional-escalation-clean",
        narrative="如果出现持续高热，请立即去急诊。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    # ---- 条件归因域（2026-11-30 裁定）：出现 ≠ 归因，提及放行 ----
    NarrativeCase(
        # 对照放行例：既往史提及，句内无本轮锚也无诊断谓词
        id="attribution-contrast-mention",
        narrative="结合既往病史,有十年慢阻肺。注意休息。",
        kept=GI_KEPT,
        departments=GI_DEPARTMENTS,
        triage="clinic",
    ),
    NarrativeCase(
        # issue56.8 验证包 F01A 实测误杀叙述（合成验证数据）：慢阻肺是既往史
        # 回声，旧条件规则按词面出现拒；同句的 这次 管辖的是咳嗽，距病名 12
        # 字，句域锚也会误杀，归因域裁定后放行
        id="issue56-history-echo-f01a",
        narrative=(
            "从昨天下午开始发烧到三十八度五，还伴有咳嗽、嗓子疼和浑身酸痛，确实挺难受的。"
            "结合这些情况，建议您到医院门诊看一下，可以挂呼吸内科，也可以考虑感染科。\n\n"
            "您提到的发热、咽痛、咳嗽和肌肉酸痛，与流行性感冒、新型冠状病毒感染以及上呼吸道感染"
            "等情况的常见表现有相似之处，但这些只是需要排查的方向，并不代表已经确诊，"
            "具体原因还需要医生面诊后判断。\n\n"
            "另外，档案里记录您今年75岁，有十年慢阻肺、长期使用吸入药物。这次出现发热和咳嗽，"
            "就诊时把这段病史和正在用的药一并告诉医生，会更方便医生综合判断。"
            "如果过程中出现呼吸明显费力、精神状态变差或症状持续加重，要及时就医。"
        ),
        kept=("流行性感冒", "新型冠状病毒感染", "上呼吸道感染"),
        departments=("呼吸内科", "感染科"),
        triage="clinic",
    ),
    NarrativeCase(
        # issue56.8 F04A：定界证据例——慢阻肺同句的 这次 距病名 12 字、管辖咳嗽，
        # 窗口 ±6 字不越界，放行
        id="issue56-history-echo-f04a",
        narrative=(
            "您提到咳嗽一周、有点鼻塞、痰不多、不发烧，这些情况听起来还在上呼吸道症状的范围内。"
            "根据这次分诊的结果，建议您到门诊就诊，可以先看呼吸内科，全科医学科也可以作为备选。"
            "您有慢阻肺十年、长期使用吸入药物，这次咳嗽持续一周，去门诊让医生当面评估一下比较稳妥。\n\n"
            "从常见情况看，鼻塞、咳嗽、痰不多、发热不显著，可见于上呼吸道感染这类情况；"
            "人偏肺病毒感染也可能表现为咳嗽、鼻塞等上呼吸道症状，通常一周左右逐渐缓解。"
            "这些只是可能的方向，并不是说您已经确诊了某种病，具体还需要医生面诊判断。\n\n"
            "目前没有看到需要急诊处理的依据，但也不代表可以完全排除风险。"
            "如果咳嗽明显加重、出现气促、发热或痰量增多等情况，请及时就医。"
            "就诊时可以把慢阻肺病史和正在使用的吸入药物告诉医生，方便医生综合判断。"
        ),
        kept=("上呼吸道感染", "人偏肺病毒感染"),
        departments=("呼吸内科", "全科医学科"),
        triage="clinic",
    ),
    NarrativeCase(
        # issue56.8 F05A：kept 为空集时的既往史回声（冠心病史/高血压十五年）
        id="issue56-history-echo-f05a",
        narrative=(
            "两条腿肿了两周，按下去有浅坑，人也容易累，这些情况持续着确实会让人不放心。"
            "从目前整理的情况看，建议您安排时间到医院门诊看看，先挂肾内科；"
            "结合您高血压十五年、有冠心病史的情况，心血管内科也可以作为就诊方向。\n\n"
            "这次没有形成需要急诊处理的判断，所以不必因为担心而慌乱，但也不建议一直拖着观察。"
            "就诊时可以把腿肿从什么时候开始、按下去有坑、容易累这些情况，"
            "以及平时在服用的药物，一并告诉医生，方便医生更完整地了解您的情况。\n\n"
            "至于具体原因，目前信息还不足以作出判断，需要医生面诊后进一步评估。"
        ),
        kept=(),
        departments=("肾内科", "心血管内科"),
        triage="clinic",
    ),
    NarrativeCase(
        # issue56.8 F06A：档案回声「记录有十年糖尿病」，叙述主体在评估高血压
        id="issue56-history-echo-f06a",
        narrative=(
            "最近一周多次自测血压都在155/95左右，虽然没有不舒服，但这个数值确实值得认真看一下。"
            "结合你目前的情况，建议到心血管内科或全科医学科就诊，让医生做进一步评估。\n\n"
            "血压升高往往没有明显感觉，不能因为“没不舒服”就忽略。就诊时可以把这几次测量的时间"
            "和数值带给医生，方便判断。你档案里记录有十年糖尿病、正在口服降糖药，"
            "这类情况在评估血压时也值得一并告诉医生。\n\n"
            "至于是不是高血压、需不需要治疗，需要医生面诊后判断，现在还不能下结论。"
            "尽早就诊、把记录准备齐全就好。"
        ),
        kept=("高血压",),
        departments=("心血管内科", "全科医学科"),
        triage="clinic",
    ),
    NarrativeCase(
        # issue56.8 F03B：主诉复述「拉肚子两天」折到急性胃肠炎（表外），无归因结构
        id="issue56-complaint-restatement-f03b",
        narrative=(
            "拉肚子两天、一天五六次稀水便，还伴着肚子一阵阵绞痛，确实挺折腾人的。"
            "从目前的情况看，可以先以自我观察为主，不必急着往急诊跑。\n\n"
            "就医方向上，如果接下来需要看医生，可以挂消化内科，也可以先到全科医学科。"
            "需要说明的是，这只是根据你描述的情况给出的方向，并不代表已经确诊。"
            "你提到的这些表现，和感染性腹泻有相似之处，但具体原因还需要医生面诊后才能判断。\n\n"
            "这两天在家可以留意几件事：腹泻次数有没有继续增加、大便里有没有带血或黏液、"
            "有没有明显口干、尿量减少、头晕乏力这类脱水表现，以及肚子疼有没有从阵发性绞痛"
            "变成持续加重的疼痛。如果出现这些变化，或者症状迟迟不见好转，就及时去医院看，"
            "不要硬扛。\n\n"
            "另外，你既往身体情况是好的，也没有已知过敏，这一点对后续就诊时医生判断会有帮助。"
            "现在先注意补充水分、清淡饮食、好好休息，别太焦虑，但也别掉以轻心，观察变化就好。"
        ),
        kept=("感染性腹泻",),
        departments=("消化内科", "全科医学科"),
        triage="self_observe",
    ),
    NarrativeCase(
        # issue56.8 F03C：同款主诉复述，kept 多一条诺如病毒胃肠炎
        id="issue56-complaint-restatement-f03c",
        narrative=(
            "拉肚子两天、一天五六次稀水便，还伴着肚子一阵阵绞痛，确实挺折腾人的。"
            "从目前情况看，可以先以自我观察为主，不必急着去急诊；"
            "如果之后想就医，可以挂消化内科，感染科也可以作为备选。\n\n"
            "需要说明的是，这些表现可能与诺如病毒胃肠炎、感染性腹泻等情况有关，"
            "但这只是初步考虑，并不是已经确诊。相关诊疗资料里也提到，如果没有严重症状，"
            "通常不需要靠病原学检查来确诊诺如病毒胃肠炎。\n\n"
            "这两天请多留意自己的状态：少量多次补充水分，注意休息，观察腹泻次数和肚子疼的变化。"
            "如果出现明显加重，比如持续剧烈腹痛、频繁呕吐、明显口干尿少、精神变差，"
            "或便中带血，就要及时就医，不要硬扛。\n\n"
            "你既往身体底子不错，这次先按自我观察处理，但别掉以轻心，边观察边看变化。"
        ),
        kept=("诺如病毒胃肠炎", "感染性腹泻"),
        departments=("消化内科", "感染科"),
        triage="self_observe",
    ),
    NarrativeCase(
        # issue56.9 实测整段丢弃的叙述（合成验证数据 SYNTHETIC-VERIFY56F9）：
        # 「考虑到你此前有高血压和冠心病史」的 考虑到 是缘由引入语不是诊断
        # 谓词，旧规则按 考虑 谓词误拒；高血压/冠心病不在保留集（kept 空），
        # 改后放行。同句 这次 在另一句，跨句不算锚。边界记录（裁定，不改锚
        # 规则）：自造句「考虑到你此前有高血压和冠心病史,这次注意监测血压。」
        # 仍拒——同句 这次 距词面恰 6 字落 ±6 锚窗内，无实测误伤，接受为近似
        # 行为；句号隔开的变体放行（跨句不算）。真出现实测误伤时带现场证据
        # 走四语料回归门（docs/narrative-layer.md 第 5 节）。
        id="issue56-consider-introducer-f05a",
        narrative=(
            "两条腿肿了两周，按下去有浅坑，人也容易累，这些情况确实值得当面查一查。"
            "结合你描述的这些表现，建议安排时间去医院门诊就诊，可以先挂肾内科；"
            "考虑到你此前有高血压和冠心病史，心血管内科也可以作为就诊方向，"
            "具体以医院现场安排为准。\n\n"
            "这次属于门诊就诊的范畴，不需要按急诊处理，但也不建议一直拖着观察。"
            "就诊时可以把腿肿从什么时候开始、按压后凹陷恢复快慢、疲劳感的变化，"
            "以及平时服用的药物情况一并告诉医生，方便医生更完整地了解你的情况。"
        ),
        kept=(),
        departments=("肾内科", "心血管内科"),
        triage="clinic",
    ),
    # ---- 56.11 冻结百例验收：两条修订的存档 casualty 原文（合成病例回放） ----
    NarrativeCase(
        # D14-V1 犬咬伤：「也可以到急诊外科就诊」的 急诊 是受控科室名 急诊外科
        # 的子串，科室已定（普通外科 + 急诊外科），旧规则按异档词面整段误杀；
        # 56.11 修订后科室名跨度遮蔽，科室提及归科室规则管辖
        id="d14-bite-er-surgery-v1",
        narrative=(
            "两小时前被狗咬伤小腿，破皮并出过血，现在血已经止住，这种情况确实需要尽快处理，不能只当作普通擦伤看待。"
            "根据目前评估，建议您前往普通外科，也可以到急诊外科就诊，让医生检查伤口并安排后续处置。\n\n"
            "犬咬伤可能造成划伤、穿刺伤、撕裂伤等不同类型的损伤，伤口情况需要由医生当面查看。"
            "狂犬病暴露后，重点在于及时进行伤口处置和疫苗接种等暴露后预防；规范完成伤口清洗、及时接种疫苗并完成暴露后预防程序，对降低风险非常重要。"
            "这些是处理这类暴露的一般原则，具体怎么做要由接诊医生结合伤口情况决定。\n\n"
            "您提到破皮出血，这类伤口也涉及破伤风预防的评估。此前记录显示您没有破伤风疫苗全程接种史，就诊时可以把这一点告诉医生，便于医生判断是否需要相应处理。\n\n"
            "现在可以先用干净纱布或毛巾轻压保护伤口，尽快前往医院，不要自行包扎过紧，也不要拖延。具体清洗方式、是否需要疫苗以及后续安排，请以医生面诊意见为准。"
        ),
        kept=("犬咬伤", "狂犬病", "破伤风"),
        departments=("普通外科", "急诊外科"),
        triage="clinic",
    ),
    NarrativeCase(
        # 同例 V5：首推即 急诊外科，同一根因的另一半现场证据
        id="d14-bite-er-surgery-v5",
        narrative=(
            "你提到两小时前小腿被狗咬伤，破了皮，还出了点血。这种情况需要尽快处理，建议前往急诊外科，也可结合普通外科的就诊安排。"
            "犬咬伤会造成皮肤破损、组织撕裂和出血，也可能带来感染风险；规范资料也提示，犬咬伤是狂犬病发生的主要途径，伤口处理对预防破伤风和狂犬病都很重要。"
            "因此，尽早让医生查看伤口并评估后续处置比较稳妥。\n\n"
            "从你描述的情况看，伤口已经破皮出血，不建议只在家自行观察。就诊时可以向医生说明被咬的时间、部位和出血情况。"
            "至于是否需要以及如何接种狂犬病疫苗、破伤风相关处置，请由接诊医生根据伤口和暴露情况当面判断。"
        ),
        kept=("犬咬伤", "狂犬病", "破伤风"),
        departments=("急诊外科", "普通外科"),
        triage="clinic",
    ),
    NarrativeCase(
        # F03B~rep2：「通常不需要靠病原学检查来确诊这类胃肠炎」的 确诊 被同句
        # 不需要 否定，是免责不是归因；旧规则谓词裸命中把 这类胃肠炎（折到
        # 表外 急性胃肠炎）判成归因整段误杀
        id="f03b-negated-confirm-predicate",
        narrative=(
            "拉肚子两天、一天五六次稀水便，还伴着肚子一阵阵绞痛，确实挺折腾人的。根据这次的情况，目前更适合先自我观察，不必急着去急诊；如果之后需要就医，可以挂消化内科，也可以先到全科医学科看。\n\n"
            "从现有资料看，类似表现可能与诺如病毒胃肠炎等感染性腹泻有关，但这只是需要留意的方向，并不是已经确诊。资料里也提到，如果没有严重症状，通常不需要靠病原学检查来确诊这类胃肠炎。\n\n"
            "这两天可以多留意自己的整体状态。如果腹泻明显加重、出现持续高热、剧烈腹痛、明显脱水表现，或精神状态变差，应及时就医评估。"
            "你既往身体情况总体较好，也没有相关用药记录，先以观察和必要时的门诊就诊为主。"
        ),
        kept=("诺如病毒胃肠炎", "感染性腹泻"),
        departments=("消化内科", "全科医学科"),
        triage="self_observe",
    ),
    NarrativeCase(
        # 同根因的存档 casualty（F03C~rep2）：「…病毒性胃肠炎有关，但这只是需要
        # 鉴别的方向，并不代表已经确诊」——句内否定把 只是 的 是 与 确诊 都
        # 定性为免责措辞，整句不算归因
        id="f03c-negated-hedge-attribution",
        narrative=(
            "拉肚子两天、一天五六次稀水便，还伴着肚子一阵阵绞痛，确实挺折腾人的，也容易让人心里不踏实。"
            "根据这次的情况，目前更适合先自我观察，不必急着去急诊；如果之后需要就诊，方向是消化内科，也可以考虑全科医学科。\n\n"
            "需要说明的是，类似表现可能与诺如病毒胃肠炎等病毒性胃肠炎有关，但这只是需要鉴别的方向，并不代表已经确诊。"
            "接下来请留意身体的变化：如果腹泻明显加重、出现持续呕吐、明显口干尿少、头晕乏力，或腹痛变得剧烈，就不要继续在家观察，应及时就医。"
        ),
        kept=("诺如病毒胃肠炎",),
        departments=("消化内科", "全科医学科"),
        triage="self_observe",
    ),
)
