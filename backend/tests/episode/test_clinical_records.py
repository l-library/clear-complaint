"""Triage 请求的已确认病例上下文（issue #108）：选材、预算、白名单与开关。

全部合成数据。病例经真实档案接口构造；只有接口层已经拒掉的脏行（空白文本）
才直插数据库，用来验证选材层不会把空串发给平台。平台调用全部打桩。
"""

import hashlib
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
from app.archive.service import (
    CLINICAL_RECORD_TEXT_BUDGET,
    ClinicalRecords,
    select_clinical_records,
)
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


def _selection(
    run_db: Callable[..., Any], user_id: int, case_ids: list[int] | None = None
) -> ClinicalRecords:
    selection: ClinicalRecords = run_db(
        lambda session: select_clinical_records(session, user_id, case_ids=case_ids)
    )
    return selection


def _select(run_db: Callable[..., Any], user_id: int) -> list[dict[str, object]]:
    return _selection(run_db, user_id).records


def _digest(records: list[dict[str, object]]) -> str:
    """回执指纹口径：紧凑 JSON 的 sha256，与 frozen.py 同一写法。"""
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
    # 开关打开但没有合格病例：出站请求不变，回执据实记 0 条
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 0
    assert receipt["case_ids"] == []
    assert receipt["skipped"] == []
    assert receipt["digest"] == _digest([])


def test_switch_on_sends_the_selected_records_and_audits_without_the_body(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000110")
    _fill_profile(db_client, user)
    created = _case(db_client, user, visit_date=_days_ago(2), chief_complaint="过去腹泻")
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

    # 回执只有条数、id、未发原因与指纹：病例正文属于健康数据，不进 gate
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [created["id"]]
    assert receipt["skipped"] == []
    assert receipt["digest"] == _digest(request["clinical_records"])


def test_switch_off_omits_records_even_when_cases_exist(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000111")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="合成")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", False)

    _post_episode(db_client, user)

    assert "clinical_records" not in capture.requests[0]
    # 公开 gate 恒带该键，开关关闭时为 null（内部 gate 里根本没有这个键）
    episode_id = _latest_episode_id(run_db)
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    assert detail["gate"]["clinical_records"] is None


def test_default_settings_carry_the_cases_without_any_switch(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """默认开启：不碰开关，新建问诊的出站就带 clinical_records。"""
    assert get_settings().agentarts_triage_clinical_records is True
    user = _register(db_client, "13800000130")
    _fill_profile(db_client, user)
    created = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="默认带上")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)

    _post_episode(db_client, user)

    records = capture.requests[0]["clinical_records"]
    assert [record["chief_complaint"] for record in records] == ["默认带上"]
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [created["id"]]


def test_kill_switch_off_ignores_existing_cases_and_keeps_bytes(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """关闭开关后即使档案里有病例，出站也与接入前逐字节相同（无该键）。"""
    user = _register(db_client, "13800000131")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="不该出站")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    settings = get_settings()

    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", False)
    _post_episode(db_client, user)
    # 接入前的形状：不带该键；用同一账号显式「一份都不带」造出对照
    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", True)
    _create(db_client, user, case_ids=[])

    off, pre_integration = capture.requests
    assert "clinical_records" not in off
    assert "clinical_records" not in pre_integration
    assert _comparable(off) == _comparable(pre_integration)
    # 关掉开关时既不查也不发：回执为 0 条，正文不在任何地方出现
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt == {"count": 0, "case_ids": [], "skipped": [], "digest": _digest([])}


# ---- 创建时显式携带病例（issue #108 续）：只发选中的、落库、回执 ----


class _Queued:
    """按顺序回放响应，并记下每次真实出站请求。"""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any], session_id: str) -> dict[str, Any]:
        self.requests.append(request)
        index = min(len(self.requests), len(self.responses)) - 1
        return dict(self.responses[index])


def _clarify_response() -> dict[str, Any]:
    return {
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


def _draft_ready() -> dict[str, Any]:
    """最小可收尾响应：档位与科室都在受控表内，结论留空以免引入引用核对。"""
    return {
        "status": "draft_ready",
        "understanding": {},
        "normalized": {"symptom": "发热"},
        "self_attribution": [],
        "draft": {
            "triage": "clinic",
            "department_primary": "呼吸内科",
            "department_secondary": None,
            "conditions": [],
        },
        "output_list": [],
    }


def _create(
    client: TestClient,
    data: dict[str, Any],
    *,
    case_ids: list[int] | None = None,
    complaint: str = "流鼻涕三天了，清水样，没有发热",
) -> None:
    body: dict[str, Any] = {"complaint": complaint}
    if case_ids is not None:
        body["case_ids"] = case_ids
    with client.stream(
        "POST",
        "/api/episodes",
        json=body,
        headers={**_auth(data), "Idempotency-Key": str(uuid4())},
    ) as response:
        response.read()
        assert response.status_code == 200, response.text


def _clarify(
    client: TestClient, data: dict[str, Any], episode_id: int, payload: dict[str, Any]
) -> None:
    with client.stream(
        "POST",
        f"/api/episodes/{episode_id}/clarify",
        json=payload,
        headers={**_auth(data), "Idempotency-Key": str(uuid4())},
    ) as response:
        response.read()
        assert response.status_code == 200, response.text


def _latest_episode_id(run_db: Callable[..., Any]) -> int:
    async def latest(session: AsyncSession) -> int:
        return int(
            (
                await session.execute(select(Episode.id).order_by(Episode.id.desc()).limit(1))
            ).scalar_one()
        )

    episode_id: int = run_db(latest)
    return episode_id


def _gates(run_db: Callable[..., Any]) -> list[dict[str, Any]]:
    async def all_gates(session: AsyncSession) -> list[dict[str, Any]]:
        rows = (await session.execute(select(Episode.gate).order_by(Episode.id))).scalars().all()
        return [row or {} for row in rows]

    gates: list[dict[str, Any]] = run_db(all_gates)
    return gates


def _latest_history(run_db: Callable[..., Any]) -> list[dict[str, Any]]:
    async def history(session: AsyncSession) -> list[dict[str, Any]]:
        row = (
            await session.execute(
                select(Episode.result_history).order_by(Episode.id.desc()).limit(1)
            )
        ).scalar_one()
        return row or []

    value: list[dict[str, Any]] = run_db(history)
    return value


def _latest_case_ids(run_db: Callable[..., Any]) -> list[int] | None:
    async def stored(session: AsyncSession) -> list[int] | None:
        return (
            await session.execute(
                select(Episode.clinical_case_ids).order_by(Episode.id.desc()).limit(1)
            )
        ).scalar_one()

    value: list[int] | None = run_db(stored)
    return value


def test_explicit_case_ids_send_only_the_selected_record(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000112")
    _fill_profile(db_client, user)
    chosen = _case(
        db_client,
        user,
        visit_date=_days_ago(2),
        institution="合成机构",
        chief_complaint="选中的病例",
    )
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="没选的病例")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[chosen["id"]])

    request = capture.requests[0]
    records = request["clinical_records"]
    assert [record["chief_complaint"] for record in records] == ["选中的病例"]
    assert list(records[0]) == SEVEN_KEYS
    assert "合成机构" not in json.dumps(records, ensure_ascii=False)
    assert _latest_case_ids(run_db) == [chosen["id"]]

    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [chosen["id"]]
    assert receipt["skipped"] == []
    assert receipt["digest"] == _digest(records)


def test_explicit_ids_are_ordered_by_visit_date_not_request_order(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000113")
    _fill_profile(db_client, user)
    older = _case(db_client, user, visit_date=_days_ago(3), chief_complaint="较早")
    newer = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="较新")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[older["id"], newer["id"]])

    records = capture.requests[0]["clinical_records"]
    assert [record["chief_complaint"] for record in records] == ["较新", "较早"]
    # 回执里的 id 顺序与出站顺序一致
    assert _latest_gate(run_db)["clinical_records"]["case_ids"] == [newer["id"], older["id"]]


def test_case_ids_from_another_account_are_not_found_and_do_not_leak(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    owner = _register(db_client, "13800000114")
    other = _register(db_client, "13800000115")
    _fill_profile(db_client, owner)
    other_case = _case(db_client, other, visit_date=_days_ago(1), chief_complaint="别人的病例")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    foreign = db_client.post(
        "/api/episodes",
        json={"complaint": "流鼻涕三天了，清水样", "case_ids": [other_case["id"]]},
        headers={**_auth(owner), "Idempotency-Key": str(uuid4())},
    )
    missing = db_client.post(
        "/api/episodes",
        json={"complaint": "流鼻涕三天了，清水样", "case_ids": [999999]},
        headers={**_auth(owner), "Idempotency-Key": str(uuid4())},
    )

    assert foreign.status_code == 404
    assert missing.status_code == 404
    # 别人的 id 与不存在的 id 得到同一个响应：不泄露存在性
    assert foreign.json() == missing.json()
    assert foreign.json()["code"] == 404
    assert foreign.json()["message"] == "病例不存在"
    # 校验发生在任何出站与落库之前
    assert capture.requests == []
    assert _gates(run_db) == []


@pytest.mark.parametrize(
    "case_ids",
    ([7, 7], [1, 2, 3, 4, 5, 6], [0], [-3]),
)
def test_case_ids_validation_rejects_bad_lists(db_client: TestClient, case_ids: list[int]) -> None:
    user = _register(db_client, "13800000116")

    response = db_client.post(
        "/api/episodes",
        json={"complaint": "流鼻涕三天了，清水样", "case_ids": case_ids},
        headers={**_auth(user), "Idempotency-Key": str(uuid4())},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == 400


def test_empty_case_ids_send_nothing_and_keep_not_carrying(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """`[]` 是「这次明确一份都不带」：档案里有合格病例也不发，重试与澄清轮都不退回自动选材。"""
    user = _register(db_client, "13800000126")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="不该被带上")
    fake = _Queued([_clarify_response(), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[])

    assert "clinical_records" not in fake.requests[0]
    # 落库的是空列表，不是 NULL：后续轮次沿用「不带」而不是回头自动选材
    assert _latest_case_ids(run_db) == []
    episode_id = _latest_episode_id(run_db)
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt == {"count": 0, "case_ids": [], "skipped": [], "digest": _digest([])}
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    assert detail["gate"]["clinical_records"] == receipt

    _clarify(
        db_client,
        user,
        episode_id,
        {"question_id": "q1", "action": "answer", "text": "三天了"},
    )

    assert len(fake.requests) == 2
    assert "clinical_records" not in fake.requests[1]
    assert _latest_gate(run_db)["clinical_records"] == receipt


def test_all_skipped_ids_share_the_empty_digest(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """有 id 但一条都发不出去：没有正文出站，digest 与「明确不带」一致（`sha256("[]")`）。"""
    user = _register(db_client, "13800000127")
    _fill_profile(db_client, user)
    undated = _case(db_client, user, chief_complaint="没有就诊日")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[undated["id"]])

    assert "clinical_records" not in capture.requests[0]
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 0
    assert receipt["case_ids"] == []
    assert receipt["skipped"] == [{"id": undated["id"], "reason": "no_visit_date"}]
    assert receipt["digest"] == _digest([])
    assert receipt["digest"] == hashlib.sha256(b"[]").hexdigest()


def test_switch_turned_off_mid_consultation_stops_replaying_the_receipt(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """运维在一段问诊中途关掉开关：本轮回执为 null，不回放上一版的条数。"""
    user = _register(db_client, "13800000129")
    _fill_profile(db_client, user)
    _case(db_client, user, visit_date=_days_ago(1), chief_complaint="合成")
    fake = _Queued([_clarify_response(), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    settings = get_settings()
    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", True)

    _create(db_client, user)

    episode_id = _latest_episode_id(run_db)
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    assert detail["gate"]["clinical_records"] == receipt

    monkeypatch.setattr(settings, "agentarts_triage_clinical_records", False)
    _clarify(
        db_client, user, episode_id, {"question_id": "q1", "action": "answer", "text": "三天了"}
    )

    # 本轮真的没带：请求没有该键，公开 gate 与落库 gate 也都不再留着上一版的回执
    assert "clinical_records" not in fake.requests[1]
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    assert detail["gate"]["clinical_records"] is None
    assert "clinical_records" not in _latest_gate(run_db)


def test_empty_list_and_omitted_case_ids_are_different_fingerprints(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """关掉开关后重试必须是一次新问诊：`[]` 与省略不能命中同一条幂等记录。"""
    user = _register(db_client, "13800000128")
    _fill_profile(db_client, user)
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)
    key = str(uuid4())
    complaint = "流鼻涕三天了，清水样，没有发热"

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": complaint},
        headers={**_auth(user), "Idempotency-Key": key},
    ) as response:
        response.read()
        assert response.status_code == 200, response.text

    # 同一个键改成 []：指纹不同 → 2006，不会重放「自动选材」的那条问诊
    conflict = db_client.post(
        "/api/episodes",
        json={"complaint": complaint, "case_ids": []},
        headers={**_auth(user), "Idempotency-Key": key},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == 2006

    # null 与省略等价：同键重放，不多建问诊也不重复出站
    replay = db_client.post(
        "/api/episodes",
        json={"complaint": complaint, "case_ids": None},
        headers={**_auth(user), "Idempotency-Key": key},
    )
    assert replay.status_code == 200, replay.text
    assert len(capture.requests) == 1
    assert len(_gates(run_db)) == 1


def test_explicit_ids_outside_the_window_or_without_visit_date_are_skipped(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000117")
    _fill_profile(db_client, user)
    inside = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="窗口内")
    outside = _case(db_client, user, visit_date=_days_ago(400), chief_complaint="窗口外")
    undated = _case(db_client, user, chief_complaint="没有就诊日")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[undated["id"], outside["id"], inside["id"]])

    records = capture.requests[0]["clinical_records"]
    assert [record["chief_complaint"] for record in records] == ["窗口内"]
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [inside["id"]]
    # skipped 按 id 升序（创建时选择的 id 入库前已排序），原因逐条如实
    assert receipt["skipped"] == [
        {"id": outside["id"], "reason": "out_of_window"},
        {"id": undated["id"], "reason": "no_visit_date"},
    ]


def test_explicit_ids_over_the_text_budget_are_skipped_whole(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000118")
    _fill_profile(db_client, user)
    # 每条 5010 码点，两条 10020 超预算：先出的那条整条发送，后一条整条跳过
    newer = _case(db_client, user, visit_date=_days_ago(1), examinations="丙" * 5000)
    older = _case(db_client, user, visit_date=_days_ago(2), examinations="乙" * 5000)
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[older["id"], newer["id"]])

    records = capture.requests[0]["clinical_records"]
    assert len(records) == 1
    assert records[0]["examinations"] == "丙" * 5000
    assert sum(_cost(record) for record in records) <= CLINICAL_RECORD_TEXT_BUDGET
    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [newer["id"]]
    assert receipt["skipped"] == [{"id": older["id"], "reason": "budget"}]


def test_skipped_reasons_are_sorted_by_case_id_across_mixed_reasons(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """分类阶段记下的原因与预算循环追加的 budget 会乱序，回执必须统一成 id 升序。"""
    user = _register(db_client, "13800000125")
    _fill_profile(db_client, user)
    newer = _case(db_client, user, visit_date=_days_ago(1), examinations="丙" * 5000)
    older = _case(db_client, user, visit_date=_days_ago(2), examinations="乙" * 5000)
    undated = _case(db_client, user, chief_complaint="没有就诊日")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    # 请求顺序就是入库顺序：先出的 newer 占满预算，older 因预算被跳过，
    # 预算循环在分类之后才追加它，乱序下会排在 undated 后面
    _create(db_client, user, case_ids=[newer["id"], older["id"], undated["id"]])

    receipt = _latest_gate(run_db)["clinical_records"]
    assert receipt["case_ids"] == [newer["id"]]
    assert receipt["skipped"] == [
        {"id": older["id"], "reason": "budget"},
        {"id": undated["id"], "reason": "no_visit_date"},
    ]


def test_selection_reports_an_unknown_id_as_not_found(
    db_client: TestClient, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000119")
    kept = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="仍在")

    selection = _selection(run_db, user["user"]["id"], [kept["id"], 999999])

    assert [record["chief_complaint"] for record in selection.records] == ["仍在"]
    assert selection.case_ids == [kept["id"]]
    assert selection.skipped == [{"id": 999999, "reason": "not_found"}]


def test_digest_is_stable_for_the_same_content(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000120")
    _fill_profile(db_client, user)
    case = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="过去腹泻")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[case["id"]])
    _create(db_client, user, case_ids=[case["id"]])

    first, second = _gates(run_db)
    assert first["clinical_records"]["digest"] == second["clinical_records"]["digest"]


def test_digest_changes_on_edit_and_history_receipt_is_not_rewritten(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000121")
    _fill_profile(db_client, user)
    case = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="过去腹泻")
    fake = _Queued([_draft_ready(), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[case["id"]])
    first = _latest_gate(run_db)["clinical_records"]
    assert first["digest"] == _digest(fake.requests[0]["clinical_records"])
    episode_id = _latest_episode_id(run_db)

    assert (
        db_client.put(
            f"{CASES}/{case['id']}",
            headers=_auth(user),
            json={"visit_date": _days_ago(1), "chief_complaint": "过去腹泻，伴低热"},
        ).status_code
        == 200
    )
    _clarify(
        db_client,
        user,
        episode_id,
        {"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽"},
    )

    second = _latest_gate(run_db)["clinical_records"]
    assert fake.requests[1]["clinical_records"][0]["chief_complaint"] == "过去腹泻，伴低热"
    assert second["digest"] == _digest(fake.requests[1]["clinical_records"])
    assert second["digest"] != first["digest"]
    # 上一版快照里的回执保持出站当时的样子
    history = _latest_history(run_db)
    assert history[0]["gate"]["clinical_records"] == first


def test_switch_off_with_case_ids_sends_the_same_bytes_as_without(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000122")
    _fill_profile(db_client, user)
    case = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="合成")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", False)

    _create(db_client, user)
    _create(db_client, user, case_ids=[case["id"]])

    without, with_ids = capture.requests
    assert "clinical_records" not in without
    assert "clinical_records" not in with_ids
    assert _comparable(without) == _comparable(with_ids)
    assert "clinical_records" not in _latest_gate(run_db)
    # 开关关闭不影响记录本次选择：下次请求（开关打开后）仍沿用同一批
    assert _latest_case_ids(run_db) == [case["id"]]


def test_clarify_and_supplement_rounds_keep_the_persisted_case_ids(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    user = _register(db_client, "13800000123")
    _fill_profile(db_client, user)
    case = _case(db_client, user, visit_date=_days_ago(1), chief_complaint="过去腹泻")
    fake = _Queued([_clarify_response(), _draft_ready(), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[case["id"]])
    episode_id = _latest_episode_id(run_db)
    _clarify(
        db_client, user, episode_id, {"question_id": "q1", "action": "answer", "text": "三天了"}
    )
    _clarify(
        db_client,
        user,
        episode_id,
        {"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽"},
    )

    assert len(fake.requests) == 3
    for request in fake.requests:
        records = request["clinical_records"]
        assert [record["chief_complaint"] for record in records] == ["过去腹泻"]


def test_public_gate_reports_the_receipt_without_the_record_body(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch, run_db: Callable[..., Any]
) -> None:
    """前端要能如实解释「你选的这份为什么没发」，所以回执走公开 gate、正文不走。"""
    user = _register(db_client, "13800000124")
    _fill_profile(db_client, user)
    chosen = _case(db_client, user, visit_date=_days_ago(3), chief_complaint="公开回执的病例")
    outside = _case(db_client, user, visit_date=_days_ago(400), chief_complaint="窗口外")
    capture = _Capture()
    monkeypatch.setattr(platform, "call_triage", capture)
    monkeypatch.setattr(get_settings(), "agentarts_triage_clinical_records", True)

    _create(db_client, user, case_ids=[chosen["id"], outside["id"]])

    episode_id = _latest_episode_id(run_db)
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    receipt = detail["gate"]["clinical_records"]
    assert receipt["count"] == 1
    assert receipt["case_ids"] == [chosen["id"]]
    assert receipt["skipped"] == [{"id": outside["id"], "reason": "out_of_window"}]
    assert receipt["digest"] == _digest(capture.requests[0]["clinical_records"])
    assert "公开回执的病例" not in json.dumps(detail, ensure_ascii=False)
