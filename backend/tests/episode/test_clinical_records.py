"""Triage 请求的已确认病例上下文（issue #108）：选材、预算、白名单与开关。

全部合成数据。病例经真实档案接口构造；只有接口层已经拒掉的脏行（空白文本）
才直插数据库，用来验证选材层不会把空串发给平台。平台调用全部打桩。
"""

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive.models import CaseRecord
from app.archive.service import CLINICAL_RECORD_TEXT_BUDGET, select_clinical_records
from app.common.clock import now_shanghai
from app.core.config import get_settings
from app.episode import platform, v2
from app.episode.models import Episode

CASES = "/api/archive/cases"
SEVEN_KEYS = [
    "visit_date",
    "department",
    "chief_complaint",
    "medical_history",
    "examinations",
    "original_diagnosis",
    "original_treatment",
]


def _body(response: Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _register(client: TestClient, phone: str) -> dict[str, Any]:
    data: dict[str, Any] = _body(
        client.post(
            "/api/auth/register",
            json={
                "phone": phone,
                "password": "passw0rd",
                "consent_version": get_settings().privacy_version,
                "accept_privacy": True,
                "accept_sensitive": True,
            },
        )
    )["data"]
    return data


def _auth(data: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {data['tokens']['access_token']}"}


def _fill_profile(client: TestClient, data: dict[str, Any]) -> None:
    response = client.put(
        "/api/profile", json={"birth_date": "1990-06-12", "sex": "female"}, headers=_auth(data)
    )
    assert response.status_code == 200, response.text


def _case(client: TestClient, data: dict[str, Any], **fields: str | None) -> dict[str, Any]:
    created: dict[str, Any] = _body(client.post(CASES, headers=_auth(data), json=fields))["data"]
    return created


def _days_ago(days: int) -> str:
    return (now_shanghai().date() - timedelta(days=days)).isoformat()


def _cost(record: dict[str, object]) -> int:
    """平台预算口径：这条记录全部非 null 字符串的码点数合计。"""
    return sum(len(value) for value in record.values() if isinstance(value, str))


def _latest_gate(run_db: Callable[..., Any]) -> dict[str, Any]:
    """最近一条 episode 的 gate：审计字段只在库里，不经公开出口。"""

    async def latest(session: AsyncSession) -> dict[str, Any]:
        row: dict[str, Any] | None = (
            await session.execute(select(Episode.gate).order_by(Episode.id.desc()).limit(1))
        ).scalar_one()
        assert row is not None
        return row

    gate: dict[str, Any] = run_db(latest)
    return gate


def _select(run_db: Callable[..., Any], user_id: int) -> list[dict[str, object]]:
    records: list[dict[str, object]] = run_db(
        lambda session: select_clinical_records(session, user_id)
    )
    return records


# ---- 选材：窗口、排序、条数 ----


def test_window_requires_visit_date_within_a_year(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000101")
    user_id = owner["user"]["id"]
    _case(db_client, owner, visit_date=_days_ago(365), chief_complaint="合成窗口内")
    _case(db_client, owner, visit_date=_days_ago(366), chief_complaint="合成窗口外")
    _case(db_client, owner, chief_complaint="合成没有日期")

    records = _select(run_db, user_id)

    # 365 天前当天仍算「近 12 个月」；366 天前与没有就诊日期的都不发
    assert [record["chief_complaint"] for record in records] == ["合成窗口内"]
    assert records[0]["visit_date"] == _days_ago(365)


def test_latest_five_in_visit_date_then_id_order(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000102")
    user_id = owner["user"]["id"]
    # 同一天两条：先插的 id 小，倒序里排后
    _case(db_client, owner, visit_date=_days_ago(0), chief_complaint="同日先插")
    _case(db_client, owner, visit_date=_days_ago(0), chief_complaint="同日后插")
    for offset in (1, 2, 3, 4):
        _case(db_client, owner, visit_date=_days_ago(offset), chief_complaint=f"第{offset}天")

    records = _select(run_db, user_id)

    assert [record["chief_complaint"] for record in records] == [
        "同日后插",
        "同日先插",
        "第1天",
        "第2天",
        "第3天",
    ]


def test_text_budget_stops_before_the_record_that_would_overflow(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000103")
    user_id = owner["user"]["id"]
    # 倒序：4110 + 5010 = 9120，第三条 880 刚好凑满 10000，第四条再多一个码点就停
    _case(
        db_client,
        owner,
        visit_date=_days_ago(0),
        department="科" * 100,
        chief_complaint="甲" * 4000,
    )
    _case(db_client, owner, visit_date=_days_ago(1), examinations="乙" * 5000)
    _case(db_client, owner, visit_date=_days_ago(2), original_diagnosis="丙" * 870)
    _case(db_client, owner, visit_date=_days_ago(3), department="科", chief_complaint="丁")

    records = _select(run_db, user_id)

    assert len(records) == 3
    assert sum(_cost(record) for record in records) == CLINICAL_RECORD_TEXT_BUDGET
    # 边界内那条整条发送，不截断；超预算那条整条不出现
    assert records[2]["original_diagnosis"] == "丙" * 870
    assert records[1]["examinations"] == "乙" * 5000
    assert all(record["chief_complaint"] != "丁" for record in records)


# ---- 输出形状：白名单七键与改名 ----


def test_record_has_exactly_the_seven_platform_keys(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000104")
    user_id = owner["user"]["id"]
    _case(
        db_client,
        owner,
        visit_date="2026-11-20",
        institution="合成机构",
        department="消化内科",
        chief_complaint="过去腹泻",
        medical_history="既往消化道不适",
        original_diagnosis="合成诊断",
        original_management="合成医嘱",
    )

    records = _select(run_db, user_id)

    record = records[0]
    # 顺序固定成平台示例的顺序；id / created_at / institution 不出域
    assert list(record) == SEVEN_KEYS
    assert record["visit_date"] == "2026-11-20"
    assert record["department"] == "消化内科"
    assert record["examinations"] is None
    # 档案侧 original_management 在平台侧叫 original_treatment
    assert record["original_treatment"] == "合成医嘱"
    assert "original_management" not in record
    assert all(key not in record for key in ("id", "user_id", "institution", "created_at"))


def test_blank_text_stored_behind_the_api_never_leaves_as_empty_string(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000105")
    user_id = owner["user"]["id"]

    async def insert(session: AsyncSession) -> None:
        session.add(
            CaseRecord(
                user_id=user_id,
                visit_date=now_shanghai().date(),
                department="   ",
                chief_complaint="",
                medical_history=None,
            )
        )
        await session.commit()

    run_db(insert)

    records = _select(run_db, user_id)

    assert len(records) == 1
    assert records[0]["department"] is None
    assert records[0]["chief_complaint"] is None
    for record in records:
        for value in record.values():
            assert value is None or (isinstance(value, str) and value.strip() != "")


# ---- 跨账号隔离与删改即时生效 ----


def test_other_account_cases_never_leak(db_client: TestClient, run_db: Callable[..., Any]) -> None:
    owner = _register(db_client, "13800000106")
    other = _register(db_client, "13800000107")
    _case(db_client, owner, visit_date=_days_ago(1), chief_complaint="合成甲的病例")

    assert len(_select(run_db, owner["user"]["id"])) == 1
    assert _select(run_db, other["user"]["id"]) == []


def test_update_and_delete_are_reflected_on_the_next_selection(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000108")
    user_id = owner["user"]["id"]
    created = _case(db_client, owner, visit_date=_days_ago(1), chief_complaint="合成甲")
    item = f"{CASES}/{created['id']}"

    assert len(_select(run_db, user_id)) == 1
    assert (
        db_client.put(
            item,
            headers=_auth(owner),
            json={"visit_date": _days_ago(400), "chief_complaint": "合成甲"},
        ).status_code
        == 200
    )
    assert _select(run_db, user_id) == []
    assert (
        db_client.put(
            item,
            headers=_auth(owner),
            json={"visit_date": _days_ago(1), "chief_complaint": "合成乙"},
        ).status_code
        == 200
    )
    assert [record["chief_complaint"] for record in _select(run_db, user_id)] == ["合成乙"]
    assert db_client.delete(item, headers=_auth(owner)).status_code == 200
    assert _select(run_db, user_id) == []


# ---- 组装层：空值不出现、非空时追加在最后 ----


def _request_kwargs() -> dict[str, Any]:
    return {
        "episode_id": 7,
        "request_id": "ep7-2c1f9a4b6d80",
        "complaint_text": "流鼻涕三天了",
        "answers": [],
        "understanding": None,
        "history_context": {"consultations": [], "medications": []},
        "profile_snapshot": {"age": 30, "sex": "female"},
        "red_flag_ids": [],
        "asked_count": 0,
        "ask_limit": v2.ASK_LIMIT_INITIAL,
        "skipped": False,
        "base_revision": 0,
    }


def test_empty_selection_adds_no_key_and_keeps_bytes() -> None:
    baseline = v2.build_v2_request(**_request_kwargs())
    none_case = v2.build_v2_request(**_request_kwargs(), clinical_records=None)
    empty_case = v2.build_v2_request(**_request_kwargs(), clinical_records=[])
    serialized = json.dumps(baseline, ensure_ascii=False, sort_keys=False)

    assert "clinical_records" not in baseline
    assert json.dumps(none_case, ensure_ascii=False, sort_keys=False) == serialized
    assert json.dumps(empty_case, ensure_ascii=False, sort_keys=False) == serialized


def test_non_empty_selection_is_appended_after_every_existing_key() -> None:
    baseline = v2.build_v2_request(**_request_kwargs())
    records = [{"visit_date": "2026-11-20"}]
    with_records = v2.build_v2_request(**_request_kwargs(), clinical_records=records)

    assert list(with_records) == [*baseline, "clinical_records"]
    assert with_records["clinical_records"] == records


# ---- 管线：开关、字节不变与审计 ----


class _Capture:
    """按调用顺序记下真实出站请求，并回一个可直接收尾的单问响应。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any], session_id: str) -> dict[str, Any]:
        self.requests.append(request)
        return {
            "schema_version": "clear-complaint.triage.workflow.v2",
            "workflow_version": "2026-12-06.mainflow-io.6.issue108.1",
            "request_id": request["request_id"],
            "episode_id": request["episode_id"],
            "base_revision": request["base_revision"],
            "status": "needs_clarification",
            "understanding": {},
            "question": {
                "question_id": None,
                "purpose": "duration",
                "text": "这次不舒服持续多久了？",
                "can_skip": True,
            },
            "draft": None,
        }


def _post_episode(client: TestClient, data: dict[str, Any]) -> None:
    key = str(uuid4())
    with client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "流鼻涕三天了，清水样，没有发热"},
        headers={**_auth(data), "Idempotency-Key": key},
    ) as response:
        response.read()


def _comparable(request: dict[str, Any]) -> str:
    """去掉每次请求本来就不同的随机/自增字段后序列化，其余逐字节比较。"""
    copy = dict(request)
    copy["request_id"] = "<request_id>"
    copy["episode_id"] = "<episode_id>"
    return json.dumps(copy, ensure_ascii=False, sort_keys=False)


def test_switch_off_sends_the_same_bytes_as_an_empty_selection(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000109")
    _fill_profile(db_client, user)
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    settings = get_settings()

    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", False)
    _post_episode(db_client, user)
    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", True)
    _post_episode(db_client, user)

    off, on_without_cases = capture.requests
    assert "clinical_records" not in off
    assert "clinical_records" not in on_without_cases
    assert _comparable(off) == _comparable(on_without_cases)
    # 开关打开但没有合格病例：出站请求不变，审计据实记 0 条
    assert _latest_gate(run_db)["clinical_records"] == {"count": 0}


def test_switch_on_sends_the_selected_records_and_audits_only_the_count(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000110")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(2), chief_complaint="过去腹泻")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _post_episode(db_client, user)

    request = capture.requests[0]
    assert list(request)[-1] == "clinical_records"
    assert request["clinical_records"] == [
        {
            "visit_date": _days_ago(2),
            "department": None,
            "chief_complaint": "过去腹泻",
            "medical_history": None,
            "examinations": None,
            "original_diagnosis": None,
            "original_treatment": None,
        }
    ]

    # 只记条数：病例内容属于健康数据，不进 gate
    assert _latest_gate(run_db)["clinical_records"] == {"count": 1}


def test_switch_off_omits_records_even_when_cases_exist(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _register(db_client, "13800000111")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="合成")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", False)

    _post_episode(db_client, user)

    assert "clinical_records" not in capture.requests[0]
