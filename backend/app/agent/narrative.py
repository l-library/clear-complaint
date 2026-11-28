"""叙述层断言后校验：模型叙述只当沟通文本，过了断言才算数。

叙述是门控之后唯一的自由文本层（docs/narrative-layer.md 第 2、5 节）：
它解释档位、回应情绪，但不许引入结论层之外的新断言。校验命中即整段丢弃
降级为纯表单——绝不裁剪拼接、绝不换预制话顶替，降级路径是「没有叙述」。

四条规则全部确定性：词表折叠（受控词面只许折到最终保留的候选）、科室表、
档位措辞、绝对化与剂量/正向用药指令语。病名、科室、档位词面分别来自冻结的
vocab / departments 表与 compose.TRIAGE_LABELS，这里不自造医学词典。

断言词与科室词面带否定窗（与 redflag 同思路）：子串匹配不认语境，
「并不代表已经确诊」「并不是需要立刻去急诊」是否定不是断言，直接按词面
拒会把真实叙述几乎全部删掉（#49 现场核验：9 条合法叙述裸词扫出 6 条误伤）；
窗内出现否定字（不/非/未/没/别/无/难）按免责措辞放行。档位词面带否定窗，
另有条件升级窗（N5 修订）：条件升级语与诚实表单自带的「需要及时就医的
情况」同性质，不算改档建议。用药指令只拒正向指令：否定式安全提醒
（「不要自行用药」）里的「不用」不是正向指令，按 N5 修订放行。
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

# 否定窗：断言词、档位词面前看这串字符，窗内有否定字即视为免责措辞。
# 8 字是实测下限：「并不是需要立刻去急诊」的「不」在「急诊」前第 7 字。
_NEGATION_CHARS = "不非未没别无难"
_NEGATION_WINDOW = 8

# 条件升级窗（仅档位规则，N5 修订）：N5-B 实测档位规则是拒绝大头
# （161/299 格，54%），典型误伤是「一旦出现明显喘不上气…请直接去急诊」式
# 条件升级语——它与诚实表单自带的「需要及时就医的情况」是同一种话。异档词
# 面前窗内出现条件措辞即逐次豁免，不是整段洗白；平铺改档指令仍拒（「请改去
# 急诊科立即处理」）。12 字盖住 如果/万一/一旦…出现/加重 的常见间距。科室
# 规则不开此窗：实测拒绝率 6/299（2%），无误伤证据。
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
_CONDITIONAL_WINDOW = 12

# 档位措辞：compose.TRIAGE_LABELS 的值，异档命中即拒（带否定窗）
_TIER_SURFACES: dict[str, tuple[str, ...]] = {
    "emergency": ("急诊",),
    "clinic": ("门诊",),
    "self_observe": ("自我观察",),
}

# 绝对化/诊断断言：叙述不得替医生下结论。实测（#49 现场核验，9 条真实叙述）
# 证明裸词「一定」会误伤「也不意味着症状一定由它引起」这类游移语，只锚定
# 一定会/一定能/一定是/保证/绝对/100%；确诊/排除保留否定窗豁免。词表外的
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


def _masked_hits(text: str, pairs: tuple[tuple[str, str], ...]) -> Iterator[tuple[int, str]]:
    """长词面优先扫描，已命中跨度屏蔽短词面，产出 (起点, 受控名)。"""
    masked = bytearray(len(text))
    for surface, name in pairs:
        start = text.find(surface)
        while start != -1:
            end = start + len(surface)
            if not any(masked[start:end]):
                masked[start:end] = b"\x01" * len(surface)
                yield start, name
            start = text.find(surface, start + 1)


def _asserted(text: str, at: int) -> bool:
    """at 处的词面是否是肯定断言：前窗内无否定字才算。"""
    return not any(char in _NEGATION_CHARS for char in text[max(0, at - _NEGATION_WINDOW) : at])


def _conditional(text: str, at: int) -> bool:
    """at 处的异档词面前窗内是否有条件措辞（档位规则专用，N5 修订）。"""
    window = text[max(0, at - _CONDITIONAL_WINDOW) : at]
    return any(marker in window for marker in _CONDITIONAL_MARKERS)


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

    for _, name in _masked_hits(text, _condition_surfaces()):
        if name not in kept_names:
            _reject("condition", text)
            return None

    for level, labels in _TIER_SURFACES.items():
        if level == triage:
            continue
        for label in labels:
            start = text.find(label)
            while start != -1:
                # 否定窗与条件升级窗都按命中逐次判定：条件升级语放行，平铺改档仍拒
                if _asserted(text, start) and not _conditional(text, start):
                    _reject("tier", text)
                    return None
                start = text.find(label, start + 1)

    for start, name in _masked_hits(text, _department_surfaces()):
        if name not in department_names and _asserted(text, start):
            _reject("department", text)
            return None

    for pattern in _ASSERTION_PATTERNS:
        for match in pattern.finditer(text):
            if _asserted(text, match.start()):
                _reject("absolute", text)
                return None

    for pattern in (*_DOSE_PATTERNS, *_MEDICATION_PATTERNS):
        if pattern.search(text):
            _reject("medication", text)
            return None

    return text
