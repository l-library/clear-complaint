"""叙述层校验的合成用例（N3，N5 规则修订后同步更新）。

负例转录自 issue49-narrative5 交接包 `N3待跑拒绝用例.json` 的人工构造
样例（该包声明从未对任何后端执行过，跑通它们是 N3 的验收项），加上 N5
修订的平铺改档对照例与句子域修订的跨句不洗白对照；正例包含交接包
samples/`02-GI-published` 与 `samples/06-GI-long` 的实测快照叙述，以及
N5 修订放行的否定式用药提醒、条件升级语与句子域修订的现场证据对
（同款条件升级样板，远间距与近间距各一，旧 12 字窗只会放过后一条）。
只保留校验所需的草稿上下文（最终候选、已定科室、档位）与
叙述原文，剔除了引用池等与本模块无关的长载荷；全部为合成数据，不含真实
健康信息。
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
)
