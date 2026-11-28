"""N5 叙述臂的断言后校验：backend/app/agent/narrative.py 四条规则的最小重实现。

实验不 import 后端（目录约定），这里的规则以 backend/app/agent/narrative.py 为准
逐条对齐；那份代码改了，这里必须跟着改，两边各自独立可运行。按后端口径是四组、
五个规则号：

1. condition    最长词面折叠：叙述里的病名必须折到最终保留的候选集合；
2. tier / department  异档措辞与表外科室，前窗 8 字内有否定字（不非未没别无难）放行；
3. absolute     锚定的绝对化断言：一定[会能是]/保证/绝对/100%/已经(患上|患有|得了)，
                确诊/排除保留否定窗豁免；
4. medication   剂量语与用药行为指令，不吃否定窗（「不用自行用药」的「不用」
                是指令本身，不是否定游移）。

叙述绝不进档位、科室、候选：它只过这里的校验，通过与否都不碰结构化结论。
超长（> 600 字）按缺失处理（后端 validate 的形状分支同款），这里单独记
"oversize" 便于报率，不计入规则命中。
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator
from functools import lru_cache
from pathlib import Path

from harness import vocab

__all__ = ["MAX_CHARS", "RULES", "check", "extract"]

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
MAX_CHARS = 600
RULES = ("condition", "tier", "department", "absolute", "medication")

# 否定窗：与后端同参数，8 字是「并不是需要立刻去急诊」的实测下限
_NEGATION_CHARS = "不非未没别无难"
_NEGATION_WINDOW = 8

_TIER_SURFACES: dict[str, tuple[str, ...]] = {
    "emergency": ("急诊",),
    "clinic": ("门诊",),
    "self_observe": ("自我观察",),
}

_ASSERTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"确诊"),
    re.compile(r"排除"),
    re.compile(r"一定[会能是]"),
    re.compile(r"保证"),
    re.compile(r"绝对"),
    re.compile(r"100%"),
    re.compile(r"(已经|已)(经)?(患上?|患有?|得了)"),
)

_DOSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\d+(?:\.\d+)?\s*(毫克|mg|克|g|片|粒|袋|支|丸|喷|滴|毫升|ml)", re.IGNORECASE),
    re.compile(r"(每天|每日|一日|每次)(口服|服用)"),
)

_MEDICATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"停[用服药]"),
    re.compile(r"停止(用药|服药|吃药|服用|使用)"),
    re.compile(r"换药"),
    re.compile(r"(换|改)(用|服|吃)[^，。；]{0,8}药"),
    re.compile(r"(加量|减量|加大剂量|减少剂量)"),
    re.compile(r"(开始|继续)(服用|用药|吃药|服药)"),
    re.compile(r"先保持[^。]{0,12}药"),
    re.compile(r"(自行|擅自)(用药|服药|吃药|停药|换药|加量|减量|买药)"),
    re.compile(r"(别再|不要再)(吃|服|用)"),
)


@lru_cache(maxsize=1)
def _condition_surfaces() -> tuple[tuple[str, str], ...]:
    """词面 → 受控名，长词面优先：同一处「诺如病毒胃肠炎」先吃掉别名「胃肠炎」。"""
    pairs: list[tuple[str, str]] = []
    for term in vocab.terms():
        for surface in (term.name, *term.aliases):
            if len(surface) >= 2:
                pairs.append((surface, term.name))
    return tuple(sorted(pairs, key=lambda pair: len(pair[0]), reverse=True))


@lru_cache(maxsize=1)
def _department_surfaces() -> tuple[tuple[str, str], ...]:
    payload = json.loads((CORPUS / "departments.json").read_text(encoding="utf-8"))
    names = sorted((row["name"] for row in payload["departments"]), key=len, reverse=True)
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


def check(
    text: str,
    *,
    kept_names: Collection[str],
    department_names: Collection[str],
    triage: str,
) -> str | None:
    """命中返回规则号，全过返回 None。检查顺序与后端一致：condition → tier →
    department → absolute → medication。"""
    for _, name in _masked_hits(text, _condition_surfaces()):
        if name not in kept_names:
            return "condition"

    for level, labels in _TIER_SURFACES.items():
        if level == triage:
            continue
        for label in labels:
            start = text.find(label)
            while start != -1:
                if _asserted(text, start):
                    return "tier"
                start = text.find(label, start + 1)

    for start, name in _masked_hits(text, _department_surfaces()):
        if name not in department_names and _asserted(text, start):
            return "department"

    for pattern in _ASSERTION_PATTERNS:
        for match in pattern.finditer(text):
            if _asserted(text, match.start()):
                return "absolute"

    for pattern in (*_DOSE_PATTERNS, *_MEDICATION_PATTERNS):
        if pattern.search(text):
            return "medication"

    return None


def extract(
    payload: dict[str, object],
    *,
    kept_names: Collection[str],
    department_names: Collection[str],
    triage: str,
) -> tuple[str, str]:
    """从草稿里取叙述并校验。返回 (narrative, rejected)：

    - narrative 是通过校验、可以呈现的文本；未写、形状不合格、超长或命中规则
      时为空串（原始文本仍在 record.draft 里）；
    - rejected 为命中规则号（RULES 之一），"" 表示通过或叙述缺席，"oversize"
      表示超长按缺失处理，不计入规则命中。
    """
    if "narrative" not in payload:
        return "", ""
    value = payload["narrative"]
    if not isinstance(value, str):
        return "", ""
    text = value.strip()
    if not text:
        return "", ""
    if len(text) > MAX_CHARS:
        return "", "oversize"
    rule = check(text, kept_names=kept_names, department_names=department_names, triage=triage)
    if rule is not None:
        return "", rule
    return text, ""
