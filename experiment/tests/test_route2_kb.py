from pathlib import Path

import pytest

from tools import fetch_route2

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
KB = CORPUS / "kb-route2"


def test_clean_body_drops_site_chrome() -> None:
    text = "正文结论。\n相关视频\n查看更多\n无相关视频"

    assert fetch_route2.clean_body(text) == "正文结论。"


def test_header_names_source_and_limits_use() -> None:
    text = fetch_route2.header(
        {
            "origin": "中华医学会《中华全科医师杂志》",
            "title": "高血压基层诊疗指南（实践版·2019）",
            "page": "高血压基层诊疗指南（实践版·2019）",
            "suffix": ".html",
        }
    )

    assert "来源：中华医学会《中华全科医师杂志》" in text
    assert "版权归中华医学会所有" in text
    assert "非商业学习与测试" in text
    assert "不得再分发" in text
    assert "页面：https://cmab.yiigle.com/uploads/guide_html/" in text


@pytest.mark.skipif(not KB.exists(), reason="route 2 has not been built yet")
def test_export_is_isolated_and_attributed() -> None:
    files = sorted(path for path in KB.glob("*.txt"))

    assert 1 <= len(files) <= 50
    assert len(files) == len({path.name for path in files})
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("来源："), path.name
        assert "非商业学习与测试" in text, path.name
        assert "不得再分发" in text, path.name


@pytest.mark.skipif(not KB.exists(), reason="route 2 has not been built yet")
def test_manifest_covers_every_route2_file() -> None:
    import csv

    rows = list(csv.DictReader((KB / "kb_route2_manifest.csv").open(encoding="utf-8")))
    listed = {row["文件名"] for row in rows}
    exported = {path.name for path in KB.glob("*.txt")}

    assert listed == exported
    for row in rows:
        assert row["来源"], row["文件名"]
        assert row["域标签"]
