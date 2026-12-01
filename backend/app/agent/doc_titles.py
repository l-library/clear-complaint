"""文档展示名映射：文件名式的来源标题折成人文标题。

数据复制自 experiment/corpus/manifest.json 的 filename 式 source → title
（两边独立维护，改动需同步版本号）；另含少量平台 KB 实测透传标题
（issue56.19 线上测量采集，无 experiment 侧来源）。表外值不做原样透传，
过确定性清洗（scrub）后透传：不发明标题，只去掉文件扩展名与平台分片
序号标签这类非语义噪声。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

# 文件扩展名：平台 KB 来源名是「人文标题 + 扩展名」的文件名形态
_EXT_RE = re.compile(r"\.(?:pdf|docx?|txt|html?|md)\Z", re.IGNORECASE)
# 尾部分片序号标签：平台分片把「(3)」「（14）」这类序号拼在标题/栏目末尾。
# 只匹配 1-2 位数字，4 位年份括号（如「（2022）」）必须保留。
_LABEL_RE = re.compile(r"\s*[（(]\d{1,2}[)）]\Z")


@lru_cache(maxsize=1)
def titles() -> dict[str, str]:
    payload = json.loads((DATA / "doc_titles.json").read_text(encoding="utf-8"))
    return dict(payload["titles"])


def scrub(raw: str) -> str:
    """表外原文的确定性清洗：去路径、去扩展名、去尾部序号标签。

    纯函数、不查表、不改语义；只删确定性噪声（「(3)」分片序号、
    「.pdf」扩展名），年份括号与正文原样保留。
    """
    text = raw.strip()
    if not text:
        return text
    # 文件路径只取最后一段
    if "/" in text or "\\" in text:
        text = re.split(r"[\\/]", text)[-1]
    text = _LABEL_RE.sub("", text)
    text = _EXT_RE.sub("", text)
    return text.rstrip()


def display_name(raw: str) -> str:
    """平台透传的 doc_title 在冻结表里时换成人文标题，表外走 scrub 清洗。"""
    return titles().get(raw, scrub(raw))
