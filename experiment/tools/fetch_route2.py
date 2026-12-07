"""Fetch route-2 guideline full text with an explicit attribution header.

Route 2 holds 中华医学会 journal articles, which are copyrighted. Every
exported file starts with its source, the page it came from, and a
non-commercial study/test notice. This module never touches route 1.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
SOURCES = CORPUS / "route2_sources.json"
TEXT = CORPUS / "text-route2"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "section",
    "blockquote",
    "td",
}
FOOTER_MARKERS = (
    "(最多仅列5条文献",
    "未获取施引文献信息",
    "暂无相关资源",
    "相关视频",
    "Scopus:",
    "万方数据：",
    "数据支持",
    "施引文献",
    "本文被引情况",
    "CSCD:",
    "CSCD：",
    "Chinese Medical Association",
    "\n共有\n",
    "\n关键词\n",
    "\n利益冲突",
    "\n志谢",
    "\n志 谢",
    "\n本指南执笔专家",
    "\n审校专家",
    "\n组长：",
    "\n副组长：",
    "\n秘书长：",
    "\n秘书：",
    "编写专家组：",
    "主任委员：",
    "副主任委员：",
    "《基层医疗卫生机构常见疾病诊疗指南》项目组织委员会：",
    "消化系统疾病基层诊疗指南制定学术指导",
    "委员会成员",
    "委员（按姓氏拼音排序）",
    "专家组成员（按姓氏拼音排序）",
    "往期指南请点击链接查看全文",
    "返回搜狐，查看更多",
    "责任编辑：",
)
EXTRACTORS: dict[str, tuple[str, str, str]] = {
    "content_box": ("div", "class", "content_box"),
    "mp-editor": ("article", "id", "mp-editor"),
    "zoom": ("div", "id", "zoom"),
}


def page_url(source: dict[str, Any]) -> str:
    if source.get("url"):
        return str(source["url"])
    name = str(source["page"]) + str(source.get("suffix", ".html"))
    return "https://cmab.yiigle.com/uploads/guide_html/" + quote(name, safe="")


class _Body(HTMLParser):
    def __init__(self, tag: str, attr: str, value: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tag = tag
        self.attr = attr
        self.value = value
        self.depth = 0
        self.capturing = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        if not self.capturing:
            matched = tag == self.tag and attrs_dict.get(self.attr) == self.value
            if matched:
                self.capturing = True
                self.depth = 1
            return
        if tag == self.tag:
            self.depth += 1
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.capturing and tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self.capturing:
            return
        if tag in BLOCK_TAGS:
            self.parts.append("\n")
        if tag == self.tag:
            self.depth -= 1
            if self.depth == 0:
                self.capturing = False

    def handle_data(self, data: str) -> None:
        if self.capturing:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts).replace("\xa0", " ").replace("\u3000", " ")
        lines: list[str] = []
        for line in raw.splitlines():
            cleaned = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
            if cleaned:
                lines.append(cleaned)
        return "\n".join(lines)


def extract(html: str, extractor: str) -> str:
    tag, attr, value = EXTRACTORS[extractor]
    parser = _Body(tag, attr, value)
    parser.feed(html)
    return parser.text()


def clean_body(text: str) -> str:
    if "更正" in text[:500]:
        index = text.find("\n一、")
        if 0 <= index < 800:
            text = text[index + 1 :]
    if text.startswith("作者："):
        index = text.find("\n一、")
        if index != -1:
            text = text[index + 1 :]
    for marker in FOOTER_MARKERS:
        index = text.find(marker)
        if index != -1:
            text = text[:index]
    lines = [
        line
        for line in text.rstrip().splitlines()
        if line.strip() not in {"点击查看大图", "点击查看原图"}
    ]
    while lines and lines[-1].strip() in {
        "0次",
        "Scopus:",
        "万方数据：",
        "发布",
        "呼吸",
        "心血管",
        "内分泌",
        "消化",
        "神经",
        "神经内科",
        "呼吸系统疾病基层诊疗指南",
        "心血管疾病基层诊疗指南",
        "消化系统疾病基层诊疗指南",
        "呼吸系统疾病基层诊疗管理指南",
        "专家组成员",
    }:
        lines.pop()
    return "\n".join(lines).rstrip()


def fetch(url: str) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://cmab.yiigle.com/",
        },
    )
    with urlopen(request, timeout=40) as response:
        charset: str = response.headers.get_content_charset() or "utf-8"
        payload: bytes = response.read()
        return payload.decode(charset, "ignore")


def header(source: dict[str, Any]) -> str:
    return (
        f"来源：{source['origin']}——《{source['title']}》\n"
        f"页面：{page_url(source)}\n\n"
        "版权归中华医学会所有。\n"
        "本文件仅用于非商业学习与测试，不得再分发、转载或用于临床诊疗。\n\n"
    )


def main() -> None:
    TEXT.mkdir(parents=True, exist_ok=True)
    sources = json.loads(SOURCES.read_text(encoding="utf-8"))
    for source in sources:
        url = page_url(source)
        html = fetch(url)
        body = clean_body(extract(html, source["extractor"]))
        if len(body) < 2000:
            raise RuntimeError(f"{source['slug']}: only {len(body)} chars from {url}")
        target = TEXT / f"{source['slug']}.txt"
        target.write_text(header(source) + body + "\n", encoding="utf-8")
        print(f"[ok] {source['slug']:<28} {len(body):>6} chars")


if __name__ == "__main__":
    main()
