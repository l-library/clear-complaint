"""冻结表哈希核对的行为测试。

哈希字面量的口径（#49 现场核验实测）：平台按紧凑 JSON 序列化算 sha256，
本地三表用同一口径复算。departments / vocab 是 issue49-narrative5 交接包
samples 实测回显的原样字面量；red_flags 是平台表刷新为 v2（2026-12-01
RF01 增补「一直睡」）后的回显预期值。本地表领先平台期间，真平台响应的
controlled_hashes 会对不上 red_flags → 按设计走平台异常兜底降级
（宁可不出结论），联调/实测须等平台侧表刷到 v2，见
experiment/handoff/frozen_sample-corrections.md 的 RF01 增补小节。
"""

import json

from app.agent import frozen

PLATFORM_HASHES = {
    "departments": "763d3263f4349a6d78b301c05a562acf617abded4d325e3e1a063a8479251ff8",
    "vocab": "6f26d959c3181e6586b159427031dc358e351ea3c407696059afd2ab23238964",
    "red_flags": "e68a342a3df00f3690c8c04814bd0263b5697d12601f6aef52f237e46df2bdeb",
}


def test_platform_reported_hashes_match_local_tables() -> None:
    assert frozen.mismatch(PLATFORM_HASHES) is None


def test_missing_or_absent_hashes_are_tolerated() -> None:
    # 旧响应没有这个字段：整体跳过
    assert frozen.mismatch(None) is None
    assert frozen.mismatch("not-a-mapping") is None
    # 只带了部分表键的响应也只核带上的
    assert frozen.mismatch({"vocab": PLATFORM_HASHES["vocab"]}) is None


def test_drifted_table_is_named() -> None:
    drifted = dict(PLATFORM_HASHES)
    drifted["vocab"] = "0" * 64

    assert frozen.mismatch(drifted) == "vocab"


def test_non_string_value_is_drift() -> None:
    assert frozen.mismatch({"departments": 1}) == "departments"


def test_table_version_reads_each_data_file() -> None:
    """table_version 读的是表文件自带的 version，不是写死的映射。"""
    for table in ("departments", "vocab", "red_flags"):
        raw = json.loads((frozen.DATA / f"{table}.json").read_text(encoding="utf-8"))
        assert frozen.table_version(table) == raw["version"]
