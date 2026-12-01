"""#26 第 5 项：backend 与 experiment 两份冻结表不许悄悄漂移。

red_flags / vocab / departments 复制自 experiment 并约定「两边独立维护，
改动需同步版本号」。靠人记得就是漂移风险：这里按内容哈希钉死，任何一侧
单方面改动都会先在 CI 上炸出来。

doc_titles 无 experiment 侧同文件（来源是 corpus/manifest.json，experiment
不改动），按 test_normalize_parity 的先例改为语义钉死：从 manifest 重新推
导一遍映射，与 backend 表逐条比对。另有一批平台 KB 实测透传标题
（issue56.19 线上测量采集，manifest 里没有）：无 experiment 侧来源可钉，
在本测试里作为冻结常量钉死，任一侧单方面增删改都会先在 CI 上炸出来。
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TABLES = ("red_flags.json", "vocab.json", "departments.json")

# 2026-12-01 issue56.19 线上测量采到的平台 doc_title 原始值（去重后仅补
# 2025 版四条，其余采集值走表外 scrub 清洗），展示名 = 原文去扩展名
PLATFORM_TITLES = {
    "常见轻微病症健康管理专家共识（2025版）.pdf": "常见轻微病症健康管理专家共识（2025版）",
    "基孔肯雅热诊疗方案（2025年版）.txt": "基孔肯雅热诊疗方案（2025年版）",
    "诺如病毒胃肠炎诊疗方案（2025年版）.txt": "诺如病毒胃肠炎诊疗方案（2025年版）",
    "流行性感冒诊疗方案（2025年版）.txt": "流行性感冒诊疗方案（2025年版）",
}


@pytest.mark.parametrize("name", TABLES)
def test_frozen_tables_match_experiment(name: str) -> None:
    backend = (REPO_ROOT / "backend" / "app" / "agent" / "data" / name).read_bytes()
    experiment = (REPO_ROOT / "experiment" / "corpus" / name).read_bytes()

    assert hashlib.sha256(backend).hexdigest() == hashlib.sha256(experiment).hexdigest(), (
        f"{name} 在两个项目间已经漂移：按约定先同步版本号并让两边内容一致，再动任何一侧"
    )


def test_doc_titles_match_experiment_manifest() -> None:
    """doc_titles.json 钉死到 corpus/manifest.json：文件名式 source → title。

    推导规则与建表时一致：source 不含汉字（文件名式来源）且 title 非空。
    manifest 侧改动（换名、改 title）或 backend 侧单方面改动都会在此炸出；
    平台实测四条另由 PLATFORM_TITLES 冻结钉死。
    """
    manifest = json.loads((REPO_ROOT / "experiment" / "corpus" / "manifest.json").read_text())
    expected = {
        row["source"]: row["title"]
        for row in manifest
        if re.search(r"[\u4e00-\u9fff]", row["source"]) is None and row["title"]
    }
    payload = json.loads(
        (REPO_ROOT / "backend" / "app" / "agent" / "data" / "doc_titles.json").read_text()
    )

    assert payload["version"] == 2
    assert payload["titles"] == expected | PLATFORM_TITLES, (
        "doc_titles.json 与 experiment/corpus/manifest.json（推导部分）或平台实测冻结表"
        "（PLATFORM_TITLES）已经漂移：按各自来源重新生成并同步版本号"
    )
