"""叙述层断言后校验：模型叙述只当沟通文本，过了断言才算数。

叙述是门控之后唯一的自由文本层（docs/narrative-layer.md 第 2、5 节）：
它解释档位、回应情绪，但不许引入结论层之外的新断言。校验命中即整段丢弃
降级为纯表单——绝不裁剪拼接、绝不换预制话顶替，降级路径是「没有叙述」。

四条规则全部确定性：病名归因（受控词面折叠，词表外病名只有紧邻本轮指称锚
或诊断谓词、即归因到用户本轮病情才拒；紧邻历史语境「患过/病史」或 A-not-A
疑问式「是不是」的提及不算归因，56.19 修订）、科室表、档位措辞、绝对化与
剂量/正向用药指令语。病名、科室、档位词面分别来自冻结的
vocab / departments 表与 compose.TRIAGE_LABELS，这里不自造医学词典。

断言词、科室与档位词面带否定豁免，档位另带条件升级豁免（句子域修订）：
子串匹配不认语境，「并不代表已经确诊」「并不是需要立刻去急诊」是否定
不是断言，直接按词面拒会把真实叙述几乎全部删掉（#49 现场核验：9 条合法
叙述裸词扫出 6 条误伤）。词面所在句内出现否定字或否定词（见 _NEGATION_CHARS
/_NEGATION_WORDS）即按免责措辞放行；句子以 。！？；与换行界定，跨句不洗白。
诊断谓词命中过同一套句内否定豁免、谓词自身跨度除外（56.11 修订）：「通常
不需要靠病原学检查来确诊这类胃肠炎」是免责不是归因，而「不排除」自带否定
字却是内置归因语，把自身跨度算进否定扫描会自我否定。档位词面扫描前先遮蔽
受控科室名（56.11 修订）：科室提及归科室规则（受控集成员判定）管辖，
「急诊外科」里的「急诊」不是改档主张；表外科室照拒，遮蔽洗不掉真拒。
条件升级语与诚实表单自带的「需要及时就医的情况」同性质，不算改档建议：
同一句内出现条件措辞即逐次豁免。用药指令只拒正向指令：否定式安全提醒
（「不要自行用药」）里的「不用」不是正向指令，词面命中也过同一套句内否定
豁免（PR #55 裁定，独立叙述重试实测「不要自行加量」「未经医生同意不要停药」
这类否定式提醒按词面裸扫被误杀），只有肯定指令拒。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterator
from functools import lru_cache

from app.agent import departments, vocab

__all__ = ["MAX_CHARS", "validate"]

logger = logging.getLogger(__name__)

MAX_CHARS = 600

# 句子域（句子域修订，N3/N5 原为定长 8/12 字前窗）：免责的语义单位是
# at 所在句，以 。！？；与换行界定。句内出现否定字或否定词即视为免责措辞，
# 跨句不洗白：「之前的检查没有发现问题。请直接去急诊。」的否定在另一句，
# 仍拒。勿/莫与 避免/禁止 等否定词（PR #55 裁定追加，勿 是文言否定字）与
# 否定字同语义，不分规则各自设表——「避免擅自换药」「未经医生同意不要
# 停药」都是否定式安全提醒，不是正向指令。
_NEGATION_CHARS = "不非未没别无难勿莫"
_NEGATION_WORDS: tuple[str, ...] = ("避免", "禁止", "切勿", "严禁", "不可", "不得")

# 句子界定符：句号/叹号/问号/分号与换行，分号同句号待遇（逐次豁免的
# 对照例用它隔开两个平铺指令）。
_SENTENCE_DELIMITERS = "。！？；\n"

# 条件升级豁免（仅档位规则，N5 引入、句子域修订放宽）：N5-B 实测档位规则
# 是拒绝大头（161/299 格，54%），典型误伤是「一旦出现明显喘不上气…请直
# 接去急诊」式条件升级语——它与诚实表单自带的「需要及时就医的情况」是
# 同一种话。异档词面所在句内出现条件措辞即逐次豁免，不是整段洗白；平铺
# 改档指令仍拒（「请改去急诊科立即处理」）。改句子域的现场证据：平台升级
# 样板「如果出现明显气促…或精神状态变差等情况，要及时寻求急诊帮助。」
# 里 如果/出现 距 急诊 ~20 字，12 字窗漏判误杀（同段落的历史引用随之整
# 段丢弃），而同款带「明显加重」的句子因两字恰好落窗内被放行——同为条件
# 升级，结果相反。科室规则不开此豁免：实测拒绝率 6/299（2%），无误伤证据。
_CONDITIONAL_MARKERS: tuple[str, ...] = (
    "如果",
    "若",
    "一旦",
    "万一",
    "假如",
    "倘若",
    "出现",
    "加重",
    "恶化",
)

# 病名归因结构（2026-11-30 裁定，条件规则从「词面出现」改「本轮归因」）：
# 词表外病名的合法提及源是开放集（既往史回声「有十年慢阻肺」、主诉复述
# 「拉肚子两天」、泛指科普），逐条豁免堵不完——#49 起条件规则连修五轮全栽在
# 词面出现上。非协商项真正禁止的是把病名归因到用户这次病情，那是封闭结构：
# 本轮指称锚（这次/本次/现在/目前/当前）或诊断谓词（是/可能是/考虑〔后不接
# 到〕/不排除/像/像是/怀疑/确诊/患上/得了）紧邻词面即拒；纯提及放行，词表外自造
# 病名仍由 absolute 断言式兜住（词表折叠看不见它们）。「考虑到」是缘由/既往史
# 引入语（given that…），不是诊断谓词——56.9 实测 F05A「考虑到你此前有高血压和
# 冠心病史」整段被误杀；裸 考虑 的诊断谓语照拒（「还需要考虑肺炎」），而真
# 归因的 考虑到 句自带近谓词兜住（「考虑到…可能是X」由 可能是 拒）。
#
# 紧邻按字符窗近似语法修饰（裁定划定的边界）：锚 ±6 字、谓词 ±8 字，窗口不
# 越所在句（_sentence_span 界定，跨句不算、逐处判定）。F04A 的现场证据定界：
# 「您有慢阻肺十年、长期使用吸入药物，这次咳嗽持续一周」里 这次 在同句但距
# 词面 12 字、管辖的是咳嗽不是慢阻肺，句域锚会误杀它。近似的盲点（远处锚的
# 宾语真是该病名、近处又无谓词）接受：真归因几乎总伴随近谓词或近指称，代价
# 由四语料回归量化（docs/narrative-layer.md 第 5 节回归门）。

# 紧邻历史/疑问标记豁免（56.19 叙述复算修订）：复算 99 条真实叙述，condition
# 规则 3 拒全部误伤、零真阳性，三案的共性是词面根本不在作本轮归因，紧邻标记
# 把这一点讲清楚：F02A「你既往没有患过水痘」是过去时否定（经历体 过 紧邻
# 词面），这次 管的是水泡不是水痘；F04A「慢阻肺病史和目前长期吸入用药」的
# 病史 标记既往提及（口语折叠 慢阻肺 命中表内全名，AGENTS §8 已知边界的
# 叙述侧），目前 管的是用药；D02「至于是不是肺炎」是 A-not-A 自问，疑问不是
# 断言。豁免只认词面紧邻的三种标记、逐处判定不洗白整段：拒绝用例包的紧邻
# 拒例（「这次的肺炎来得很急」「慢阻肺这次又犯了」「不排除是肺炎」）都不带
# 标记，照拒；真归因句不带标记，也照拒（全名形式同拒：词面来自同一折叠表）。
_HISTORY_ASPECT = "过"
_HISTORY_NOUN = "病史"
_QUESTION_A_NOT_A = re.compile(r"(.)不\1")
_CURRENT_EPISODE_ANCHORS: tuple[str, ...] = ("这次", "本次", "现在", "目前", "当前")
_DIAGNOSTIC_PREDICATES: tuple[str, ...] = (
    "是",
    "可能是",
    "考虑",
    "不排除",
    "像",
    "像是",
    "怀疑",
    "确诊",
    "患上",
    "得了",
)
_ANCHOR_WINDOW = 6
_PREDICATE_WINDOW = 8

# 档位措辞：compose.TRIAGE_LABELS 的值，异档命中即拒（带否定与条件升级豁免）
_TIER_SURFACES: dict[str, tuple[str, ...]] = {
    "emergency": ("急诊",),
    "clinic": ("门诊",),
    "self_observe": ("自我观察",),
}

# 绝对化/诊断断言：叙述不得替医生下结论。实测（#49 现场核验，9 条真实叙述）
# 证明裸词「一定」会误伤「也不意味着症状一定由它引起」这类游移语，只锚定
# 一定会/一定能/一定是/保证/绝对/100%；确诊/排除保留否定豁免。词表外的
# 自造病名（如 N3 拒绝用例的「你已经患上海王星热」）词表折叠看不见，靠
# 「已经/已 + 患上/患有/得了」断言式截住。
_ASSERTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"确诊"),
    re.compile(r"排除"),
    re.compile(r"一定[会能是]"),
    re.compile(r"保证"),
    re.compile(r"绝对"),
    re.compile(r"100%"),
    re.compile(r"(已经|已)(经)?(患上?|患有?|得了)"),
)

# 剂量语：数字+药物单位，或频次+服用。叙述层不给任何具体用药安排
_DOSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\d+(?:\.\d+)?\s*(毫克|mg|克|g|片|粒|袋|支|丸|喷|滴|毫升|ml)", re.IGNORECASE),
    re.compile(r"(每天|每日|一日|每次)(口服|服用)"),
)

# 用药指令只拒正向指令（N5 修订）：停/换/加减量/开始继续服用与两条剂量语照
# 拒；否定式安全提醒不再拒——产品线实测 20% 的已发布叙述栽在这类句子上
# （D09-V1「也不要自行用药」、平台样例 06-GI-long「先保持，不用自行用药」）。
# PR #55 裁定后词面命中还要过 _asserted 句内否定豁免（见校验循环）：停换加减
# 量词面方向盲，「不要自行加量」「未经医生同意不要停药」是否定式提醒不拒。
# 边界是裁决划定的：「别再吃X药」是否定式、按此放行；同理「可以自行用药」
# 这类未列入正向清单的说法不再由词表兜住，由 N5 修订接受。转述用户用药状态
# （「您提到还没有吃药」）照旧不算指令。
_MEDICATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"停[用服药]"),
    re.compile(r"停止(用药|服药|吃药|服用|使用)"),
    re.compile(r"换药"),
    re.compile(r"(换|改)(用|服|吃)[^，。；]{0,8}药"),
    re.compile(r"(加量|减量|加大剂量|减少剂量)"),
    re.compile(r"(开始|继续)(服用|用药|吃药|服药)"),
)


@lru_cache(maxsize=1)
def _condition_surfaces() -> tuple[tuple[str, str], ...]:
    """词面 → 受控名，长词面优先：同一处「诺如病毒胃肠炎」先吃掉别名「胃肠炎」，
    避免把长病名误折到别的词条（与 reminder 目录的长词面优先同思路）。"""
    pairs: list[tuple[str, str]] = []
    for term in vocab.terms():
        for surface in (term.name, *term.aliases):
            if len(surface) >= 2:
                pairs.append((surface, term.name))
    return tuple(sorted(pairs, key=lambda pair: len(pair[0]), reverse=True))


@lru_cache(maxsize=1)
def _department_surfaces() -> tuple[tuple[str, str], ...]:
    names = sorted(departments.names(), key=len, reverse=True)
    return tuple((name, name) for name in names)


def _masked_hits(text: str, pairs: tuple[tuple[str, str], ...]) -> Iterator[tuple[int, int, str]]:
    """长词面优先扫描，已命中跨度屏蔽短词面，产出 (起点, 止点, 受控名)。"""
    masked = bytearray(len(text))
    for surface, name in pairs:
        start = text.find(surface)
        while start != -1:
            end = start + len(surface)
            if not any(masked[start:end]):
                masked[start:end] = b"\x01" * len(surface)
                yield start, end, name
            start = text.find(surface, start + 1)


def _sentence_span(text: str, at: int) -> tuple[int, int]:
    """at 所在句的闭开区间 [start, end)：界定符属于前句、计入前句尾。"""
    start = max(text.rfind(ch, 0, at) for ch in _SENTENCE_DELIMITERS) + 1
    ends = [found for ch in _SENTENCE_DELIMITERS if (found := text.find(ch, at)) != -1]
    end = min(ends) + 1 if ends else len(text)
    return start, end


def _asserted(text: str, at: int) -> bool:
    """at 处的词面是否是肯定断言：所在句内无否定字、也无否定词才算
    （跨句不洗白）。"""
    start, end = _sentence_span(text, at)
    sentence = text[start:end]
    if any(char in _NEGATION_CHARS for char in sentence):
        return False
    return not any(word in sentence for word in _NEGATION_WORDS)


def _predicate_affirmed(
    text: str, pred_start: int, pred_end: int, sent_start: int, sent_end: int
) -> bool:
    """谓词是否肯定：所在句去掉谓词自身跨度后无否定字、也无否定词才算。

    自身跨度必须排除：「不排除」自带否定字，却是内置归因语，算进去会
    自我否定——对照负例「不排除是肺炎」必须照拒。现场证据：存档叙述
    「如果没有严重症状，通常不需要靠病原学检查来确诊这类胃肠炎」里的
    「确诊」被同句「不需要」否定，是免责不是归因，旧规则谓词裸命中把
    三条存档叙述整段误杀（56.11 冻结百例验收）。句子是豁免的语义单位，
    与词面规则的 _asserted 同口径；锚不走这套豁免——「这次」之类的指称
    不带肯定/否定语义。
    """
    rest = text[sent_start:pred_start] + text[pred_end:sent_end]
    if any(char in _NEGATION_CHARS for char in rest):
        return False
    return not any(word in rest for word in _NEGATION_WORDS)


def _historic_or_interrogative(text: str, start: int, end: int) -> bool:
    """[start, end) 处的词面是否处于既往/历史语境或 A-not-A 疑问句式。

    三种紧邻标记（56.19 修订，见词表上方注）：词面前一字符是经历体「过」
    （患过/得过…水痘，过去经历不是本轮发作）；词面后紧跟「病史」（慢阻肺
    病史，既往史提及）；词面前是 X不X 疑问式（是不是肺炎，自问不是断言）。
    只认紧邻标记、逐处判定，不洗白整段：句内远处的历史措辞不为这一处的
    真归因免责，跨句更不洗白（与词面规则同一套口径）。
    """
    if start > 0 and text[start - 1] == _HISTORY_ASPECT:
        return True
    if text.startswith(_HISTORY_NOUN, end):
        return True
    return _QUESTION_A_NOT_A.fullmatch(text[max(start - 3, 0) : start]) is not None


def _attributed(text: str, start: int, end: int) -> bool:
    """[start, end) 处的表外病名是否归因到本轮：本轮指称锚或诊断谓词落在紧邻
    字符窗内（锚 ±6、谓词 ±8），窗口以所在句为界，跨句不算、逐处判定。
    谓词命中还要过 _predicate_affirmed（自身跨度除外）；历史语境与疑问句式
    整处不算归因（56.19 修订，_historic_or_interrogative）。"""
    if _historic_or_interrogative(text, start, end):
        return False
    sent_start, sent_end = _sentence_span(text, start)
    for window, markers, is_predicate in (
        (_ANCHOR_WINDOW, _CURRENT_EPISODE_ANCHORS, False),
        (_PREDICATE_WINDOW, _DIAGNOSTIC_PREDICATES, True),
    ):
        for marker in markers:
            at = text.find(marker, sent_start, sent_end)
            while at != -1:
                # 考虑到 是缘由引入语不是诊断谓词：跳过这一处（见词表上方注）
                if marker == "考虑" and text.startswith("到", at + len(marker)):
                    at = text.find(marker, at + 1, sent_end)
                    continue
                # 锚或谓词与词面的间隔（两跨度间空隙）不超过窗宽即算紧邻
                if at <= end + window and at + len(marker) >= start - window:
                    if is_predicate and not _predicate_affirmed(
                        text, at, at + len(marker), sent_start, sent_end
                    ):
                        at = text.find(marker, at + 1, sent_end)
                        continue
                    return True
                at = text.find(marker, at + 1, sent_end)
    return False


def _conditional(text: str, at: int) -> bool:
    """at 处的异档词面所在句内是否有条件措辞（档位规则专用，N5 修订）。"""
    start, end = _sentence_span(text, at)
    return any(marker in text[start:end] for marker in _CONDITIONAL_MARKERS)


def _tier_text(text: str) -> str:
    """受控科室名跨度替换为等长占位符后的档位扫描文本。

    科室提及归科室规则（受控集成员判定）管辖，其内部子串不算档位词面：
    现场「也可以到急诊外科就诊」里的「急诊」不是改档主张，旧规则词面裸
    扫把 D14 两条叙述整段误杀（56.11 冻结百例验收）。占位符等长保位，
    句域否定/条件判定不受影响；遮蔽洗不掉真拒——表外科室由科室规则照拒
    （「请直接去急诊科」在门诊档被科室规则拒），科室名外的裸档位词照扫。
    """
    masked = list(text)
    for start, end, _name in _masked_hits(text, _department_surfaces()):
        masked[start:end] = ["\ufffd"] * (end - start)
    return "".join(masked)


def _reject(rule: str, text: str) -> None:
    # 只记规则号与截断摘录，全文不进 INFO 级日志
    excerpt = text[:29] + "…" if len(text) > 30 else text
    logger.info("叙述校验命中整段丢弃 rule=%s excerpt=%s", rule, excerpt)


def validate(
    value: object,
    *,
    kept_names: Collection[str],
    department_names: Collection[str],
    triage: str,
) -> str | None:
    """断言后校验：通过返回整理后的文本，任一规则命中返回 None（叙述缺席）。

    kept_names 是后端终验保留的候选名（vocab 折叠后的受控名），department_names
    是已定科室（首推 + 备选），triage 是已定档位。形状不合格（非字符串、空白、
    超长）按缺失处理，不算命中、不记日志——平台旧响应本就没有这个字段。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > MAX_CHARS:
        return None

    for start, end, name in _masked_hits(text, _condition_surfaces()):
        # 出现 ≠ 断言（2026-11-30 裁定）：表外病名只在本轮归因结构紧邻时才拒；
        # 既往史回声、主诉复述这类提及放行，词表外自造病名由 absolute 兜住
        if name not in kept_names and _attributed(text, start, end):
            _reject("condition", text)
            return None

    tier_text = _tier_text(text)
    for level, labels in _TIER_SURFACES.items():
        if level == triage:
            continue
        for label in labels:
            start = tier_text.find(label)
            while start != -1:
                # 否定与条件升级都按命中所在句逐次判定：条件升级语放行，平铺改档仍拒
                if _asserted(tier_text, start) and not _conditional(tier_text, start):
                    _reject("tier", text)
                    return None
                start = tier_text.find(label, start + 1)

    for start, _end, name in _masked_hits(text, _department_surfaces()):
        if name not in department_names and _asserted(text, start):
            _reject("department", text)
            return None

    for pattern in _ASSERTION_PATTERNS:
        for match in pattern.finditer(text):
            if _asserted(text, match.start()):
                _reject("absolute", text)
                return None

    for pattern in (*_DOSE_PATTERNS, *_MEDICATION_PATTERNS):
        # 与其余规则同一套句内否定豁免（PR #55 裁定）：肯定指令照拒，否定式
        # 安全提醒（「不要自行加量」「避免擅自换药」）放行
        for match in pattern.finditer(text):
            if _asserted(text, match.start()):
                _reject("medication", text)
                return None

    return text
