"""compose 的 v2 产物：覆盖范围版结果、档位保留与删空不出档的声明文案。

v1 的预提取与追问模板已随 request.v2 退役（理解归工作流），
这里只覆盖新增的出口文案与受控取值。
"""

from datetime import date, datetime

import pytest

from app.account.models import Profile
from app.common.clock import SHANGHAI
from app.episode import compose


def test_coverage_result_keeps_verified_self_observe() -> None:
    # 覆盖不足不再改写平台独立核验的档位；emergency 同样保留
    kept = compose.coverage_result("self_observe", "皮肤科", None)
    assert kept["triage"] == "self_observe"
    assert kept["triage_label"] == "自我观察"
    assert kept["out_of_coverage"] is True
    assert kept["conditions"] == []

    emergency = compose.coverage_result("emergency", "急诊科", None)
    assert emergency["triage"] == "emergency"
    assert emergency["out_of_coverage"] is True


def test_coverage_result_falls_back_to_safe_defaults() -> None:
    # 未知档位按保守处理；科室不在受控表回落全科
    result = compose.coverage_result("vibes", "银河系诊所", "不存在科")
    assert result["triage"] == "clinic"
    assert result["department_primary"] == "全科医学科"
    assert result["department_secondary"] is None

    good = compose.coverage_result("clinic", "呼吸内科", "感染科")
    assert good["department_primary"] == "呼吸内科"
    assert good["department_secondary"] == "感染科"


def test_coverage_note_is_a_boundary_statement() -> None:
    # 覆盖范围声明必须是边界声明，不得伪装成结论或兜底话术
    assert "不覆盖" in compose.COVERAGE_NOTE
    assert "不包含病因判断" in compose.COVERAGE_NOTE
    assert "兜底" not in compose.COVERAGE_NOTE


def test_not_understood_notice_is_conversational() -> None:
    # 没听懂版是对话式追问，不吐分诊模板
    assert "没太听懂" in compose.NOT_UNDERSTOOD_NOTICE
    assert "门诊" not in compose.NOT_UNDERSTOOD_NOTICE
    assert "急诊" not in compose.NOT_UNDERSTOOD_NOTICE


def test_no_conclusion_notice_is_a_boundary_statement() -> None:
    # 删空不出档（约束四）：声明给不出结论，不出现档位或科室字样，只给下一步
    assert "不提供分诊档位与就诊科室" in compose.NO_CONCLUSION_NOTICE
    for label in compose.TRIAGE_LABELS.values():
        assert label not in compose.NO_CONCLUSION_NOTICE
    assert "全科医学科" not in compose.NO_CONCLUSION_NOTICE
    assert "再发起一次" in compose.NO_CONCLUSION_NOTICE


def test_supplement_failed_notice_is_a_boundary_statement() -> None:
    # 补充失败保结果：声明未更新结论、当前仍为上一次已核验版本，不出现任何
    # 档位或科室字样，不给新的判断
    assert "评估结果未更新" in compose.SUPPLEMENT_FAILED_NOTICE
    assert "上一次已核验" in compose.SUPPLEMENT_FAILED_NOTICE
    for label in compose.TRIAGE_LABELS.values():
        assert label not in compose.SUPPLEMENT_FAILED_NOTICE
    assert "全科医学科" not in compose.SUPPLEMENT_FAILED_NOTICE
    assert "再补充" in compose.SUPPLEMENT_FAILED_NOTICE


def test_profile_snapshot_age_uses_project_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    """上海生日当天 00:30 已经长一岁：同一时刻 UTC 还在前一天，不能用服务器本地时区。"""
    moment = datetime(2027, 6, 12, 0, 30, tzinfo=SHANGHAI)
    monkeypatch.setattr(compose, "now_shanghai", lambda: moment)
    profile = Profile(birth_date=date(1990, 6, 12), sex="male", conditions=None, allergies=None)

    snapshot = compose.map_profile_snapshot(profile)

    assert snapshot["age"] == 37
