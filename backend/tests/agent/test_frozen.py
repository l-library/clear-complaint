"""冻结表哈希核对的行为测试。

哈希字面量取自 issue49-narrative5 交接包 samples 的实测响应（#49 现场核验
12/12 张表一致）：平台按紧凑 JSON 序列化算 sha256，本地三表用同一口径复算。
"""

from app.agent import frozen

# samples/*.observed-response.json 的 controlled_hashes 原样字面量
PLATFORM_HASHES = {
    "departments": "763d3263f4349a6d78b301c05a562acf617abded4d325e3e1a063a8479251ff8",
    "vocab": "6f26d959c3181e6586b159427031dc358e351ea3c407696059afd2ab23238964",
    "red_flags": "29aaee78ed9e5398c2cf1679e218f0527055f954372531dc7bdec5c8b610c856",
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
