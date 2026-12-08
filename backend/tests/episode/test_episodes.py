"""问诊主链路：创建、追问、生成、兜底、幂等、保存与删除。

平台调用全部打桩（app.episode.platform.call_triage），用例只验证后端行为：
红旗短路不碰平台、平台错误转兜底 done、引用逐字核验、幂等重放。
"""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import observations
from app.agent.client import invoke_workflow  # noqa: F401  确保客户端可导入
from app.agent.narrative_client import canonical_query
from app.common.clock import now_shanghai
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.core.config import Settings, get_settings
from app.episode import compose, platform, v2
from app.episode import models as episode_models
from app.episode import service as episode_service
from app.reminder import models as reminder_models

_POOL_CONTENT = "以鼻塞、流涕、喷嚏、咽痛为主要表现，全身症状较轻。"

_KEY = "0f14d0ab-9605-4a62-b89d-137cadb063aa"  # 固定的合法 UUID v4


def _body(response: Response) -> dict[str, Any]:
    payload: dict[str, Any] = response.json()
    return payload


def _draft_ready(
    triage: str = "clinic",
    department: str = "呼吸内科",
    conditions: list[dict[str, Any]] | None = None,
    narrative: str | None = None,
) -> dict[str, Any]:
    if conditions is None:
        conditions = [_valid_condition()]
    payload: dict[str, Any] = {
        "status": "draft_ready",
        "understanding": {},
        "normalized": {"symptom": "发热", "onset": None, "duration": None},
        "self_attribution": [],
        "draft": {
            "triage": triage,
            "department_primary": department,
            "department_secondary": None,
            "conditions": conditions,
        },
        "output_list": [
            {
                "evidence_idx": 0,
                "document_name": "普通感冒规范诊治的专家共识",
                "subtitle": "临床表现",
                "content": _POOL_CONTENT,
            }
        ],
    }
    # N3：narrative 顶层字段缺省即「旧响应」，带上时随草稿出口透传
    if narrative is not None:
        payload["narrative"] = narrative
    return payload


def _valid_condition() -> dict[str, Any]:
    return {
        "name": "上呼吸道感染",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "普通感冒规范诊治的专家共识",
                "section": "临床表现",
                "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
            }
        ],
    }


def _question_response(
    purpose: str = "duration",
    text: str = "这次不舒服持续多久了？",
    status: str = "needs_clarification",
) -> dict[str, Any]:
    """单问响应：question_id 为空由后端赋号（契约第 3 节）。"""
    return {
        "status": status,
        "understanding": {},
        "normalized": {"symptom": "发热"},
        "self_attribution": [],
        "question": {"question_id": None, "purpose": purpose, "text": text, "can_skip": True},
        "draft": None,
    }


def _understood(base: dict[str, Any], **facts: str) -> dict[str, Any]:
    """预置 understanding：把测试放到指定问答阶段，事实来源都是合成原文。"""
    payload = dict(base)
    payload["understanding"] = {
        "schema_version": "clear-complaint.triage.understanding.v1",
        "facts": {key: {"status": "known", "value": value} for key, value in facts.items()},
    }
    return payload


def _register(client: TestClient, phone: str) -> dict[str, Any]:
    payload = {
        "phone": phone,
        "password": "passw0rd",
        "consent_version": get_settings().privacy_version,
        "accept_privacy": True,
        "accept_sensitive": True,
    }
    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = _body(response)["data"]
    return data


def _fill_profile(client: TestClient, data: dict[str, Any]) -> None:
    response = client.put(
        "/api/profile",
        json={"birth_date": "1990-06-12", "sex": "female"},
        headers=_auth(data),
    )
    assert response.status_code == 200, response.text


def _auth(data: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {data['tokens']['access_token']}"}


def _sse_headers(data: dict[str, Any], key: str = _KEY) -> dict[str, str]:
    return {**_auth(data), "Idempotency-Key": key}


def _parse_events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        name = None
        raw = None
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                raw = line[len("data: ") :]
        if name is not None and raw is not None:
            payload: dict[str, Any] = json.loads(raw)
            events.append((name, payload))
    return events


def _names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in events]


def _measured(days_ago: int = 0) -> str:
    """体征测量时间：带时区且不晚于当前（档案接口的入参约束）。"""
    return (now_shanghai() - timedelta(days=days_ago)).isoformat()


def _post_episode(
    client: TestClient,
    data: dict[str, Any],
    complaint: str = "流鼻涕三天了，清水样，没有发热",
    key: str = _KEY,
) -> Response:
    with client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": complaint},
        headers=_sse_headers(data, key),
    ) as response:
        response.read()
    result: Response = response
    return result


class Platform:
    """平台打桩：按调用顺序返回预设结果，并计数。"""

    def __init__(self, results: list[dict[str, Any] | Exception]) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any], session_id: str) -> dict[str, Any]:
        self.calls.append(request)
        outcome = self.results.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        # v2 回显：真实平台会带这三个关联字段，打桩缺省时自动补齐
        outcome.setdefault("schema_version", "clear-complaint.triage.workflow.v2")
        outcome.setdefault("workflow_version", "2026-11-26.mainflow-io.6")
        outcome.setdefault("request_id", request["request_id"])
        outcome.setdefault("episode_id", request["episode_id"])
        outcome.setdefault("base_revision", request["base_revision"])
        return outcome


@pytest.fixture
def user(db_client: TestClient) -> dict[str, Any]:
    data = _register(db_client, "13800000001")
    _fill_profile(db_client, data)
    return data


# ---- 创建前置校验 ----


def test_create_requires_profile(db_client: TestClient, user: dict[str, Any]) -> None:
    data = _register(db_client, "13800000002")  # 未填档案

    response = _post_episode(db_client, data, key="11111111-2222-4333-8444-555555555555")

    assert response.status_code == 409
    assert _body(response)["code"] == 3001


def test_create_validates_complaint_and_key(db_client: TestClient, user: dict[str, Any]) -> None:
    empty = _post_episode(db_client, user, complaint="   ")
    assert empty.status_code == 400
    assert _body(empty)["code"] == 2001

    long = _post_episode(db_client, user, complaint="咳" * 501)
    assert long.status_code == 400
    assert _body(long)["code"] == 2002

    missing = db_client.post("/api/episodes", json={"complaint": "流鼻涕"}, headers=_auth(user))
    assert missing.status_code == 400

    bad = db_client.post(
        "/api/episodes", json={"complaint": "流鼻涕"}, headers=_sse_headers(user, key="not-a-uuid")
    )
    assert bad.status_code == 400


def test_create_requires_auth(db_client: TestClient) -> None:
    response = db_client.post("/api/episodes", json={"complaint": "流鼻涕"})
    assert response.status_code == 401


def test_outdated_consent_does_not_block_consultation(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    db_execute: Callable[[str], None],
) -> None:
    """决策记录：版本过期只提示与重同意，不拦截业务提交（AGENTS.md §8）。"""
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    db_execute(f"UPDATE consent SET version = '2026-11-01' WHERE user_id = {user['user']['id']}")
    record = _body(db_client.get("/api/profile/privacy", headers=_auth(user)))["data"]
    assert record["outdated"] is True

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "流鼻涕三天了"},
        headers=_sse_headers(user, "22222222-3333-4444-8555-666666666666"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 1
    assert _names(events)[-1] == "done"


# ---- 红旗短路 ----


def test_red_flag_short_circuits_without_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    response = _post_episode(db_client, user, complaint="胸口疼，没有缓解，出汗")
    text = response.read() if isinstance(response, str) else ""
    del text

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "胸口疼，没有缓解，出汗"},
        headers=_sse_headers(user, "22222222-3333-4444-8555-666666666666"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert fake.calls == []  # 红旗不调模型
    names = _names(events)
    assert "question" not in names
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["degraded"] is False
    assert done["gate"]["red_flags"]
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["department"]["department_primary"] == "急诊科"
    assert sections["disclaimer"]


def test_vital_red_flag_short_circuits_without_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    created = db_client.post(
        "/api/vitals",
        json={
            "kind": "bp",
            "measured_at": _measured(days_ago=1),
            "systolic": 185,
            "diastolic": 112,
            "pulse": 72,
        },
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "这两天有点头晕"},
        headers=_sse_headers(user),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert fake.calls == []  # 数值体征命中同样不调平台
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["gate"]["red_flags"] == []
    alerts = done["gate"]["vital_alerts"]
    assert [row["rule_id"] for row in alerts] == ["NUM-BP-180-110"]
    assert alerts[0]["values"] == {"systolic": 185, "diastolic": 112}

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"
    assert detail["gate"]["vital_alerts"][0]["rule_id"] == "NUM-BP-180-110"


def test_temperature_red_flag_short_circuits_without_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    created = db_client.post(
        "/api/vitals",
        json={"kind": "temp", "measured_at": _measured(days_ago=1), "temperature_c": 39.8},
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "这两天有点乏力和咽痛"},
        headers=_sse_headers(user),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert fake.calls == []  # 体温命中数值规则，同样不调平台
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["gate"]["red_flags"] == []
    alerts = done["gate"]["vital_alerts"]
    assert [row["rule_id"] for row in alerts] == ["NUM-TEMP-395"]
    assert alerts[0]["values"] == {"temperature_c": 39.8}


def test_stale_vital_does_not_change_triage(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    created = db_client.post(
        "/api/vitals",
        json={
            "kind": "bp",
            "measured_at": _measured(days_ago=31),
            "systolic": 185,
            "diastolic": 112,
        },
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "流鼻涕三天了"},
        headers=_sse_headers(user),
    ) as stream:
        events = _parse_events(stream.read().decode())

    # 超窗的历史读数不改定档：照旧调平台，走正常结果
    assert len(fake.calls) == 1
    done = dict(events[-1][1])
    assert done["triage"] == "clinic"
    assert done["gate"]["vital_alerts"] == []


# ---- observations（issue #96，默认开启，见 docs/vitals-evidence.md） ----


def test_observations_default_on() -> None:
    # 默认开启是产品决定：平台已放行该字段，模型层证据见 docs/vitals-evidence.md。
    # 置 false 只作应急开关，此时请求与接入前逐字节相同（见下一条测试）
    assert Settings.model_fields["agentarts_triage_observations"].default is True


def test_observations_device_only_when_no_vitals_recorded(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 演示设备的 7 天序列由 mock_watch 按种子生成，没有体征记录也会带 device 块；
    # 此时不带 vitals 键，而不是带一个空数组
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        stream.read()

    assert len(fake.calls) == 1
    assert set(fake.calls[0]["observations"]) == {"device"}


def test_observations_absent_when_switch_off(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(get_settings(), "agentarts_triage_observations", False)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        stream.read()

    # 开关关闭时请求与接入前逐字节相同：observations 键整个不出现
    assert len(fake.calls) == 1
    assert "observations" not in fake.calls[0]


def test_observations_sent_when_switch_on(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(get_settings(), "agentarts_triage_observations", True)

    for payload in (
        {"kind": "height", "measured_at": _measured(days_ago=3), "height_cm": 172},
        {"kind": "weight", "measured_at": _measured(days_ago=2), "weight_kg": 68},
        {
            "kind": "bp",
            "measured_at": _measured(days_ago=1),
            "systolic": 128,
            "diastolic": 82,
            "pulse": 70,
        },
    ):
        created = db_client.post("/api/vitals", json=payload, headers=_auth(user))
        assert created.status_code == 200, created.text

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()

    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request["complaint_text"] == "流鼻涕三天了"  # 设备数据不污染主诉
    block = request["observations"]
    assert set(block) == {"vitals", "device"}

    vitals = block["vitals"]
    assert len(vitals) == 1
    entry = vitals[0]
    assert set(entry) <= {"measured_at", "systolic", "diastolic", "pulse", "bmi"}
    assert (entry["systolic"], entry["diastolic"], entry["pulse"]) == (128, 82, 70)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", entry["measured_at"])
    assert entry["bmi"] == round(68 / (1.72**2), 1)

    # 审计字段：只有条数，没有数值，用户面可回看「这次请求带了什么」
    done = dict(_parse_events(body)[-1][1])
    assert done["gate"]["observations"] == {"vitals": 1, "device_days": 7}
    device = block["device"]
    assert device["window_days"] == observations.DEVICE_WINDOW_DAYS == 7
    assert 1 <= len(device["days"]) <= observations.DEVICE_WINDOW_DAYS
    for day in device["days"]:
        assert set(day) <= {"date", "wear_minutes", "metrics"}
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", day["date"])
        for key, metric in day["metrics"].items():
            assert key in observations.METRIC_UNITS
            assert metric["unit"] == observations.METRIC_UNITS[key]
            assert isinstance(metric["value"], int | float)


def test_observations_receipt_is_null_after_switch_off_mid_consultation(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """运维在一段问诊中途关掉开关：本轮回执为 null，不回放上一版的体征条数。"""
    settings = get_settings()
    fake = Platform([_question_response("duration"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(settings, "agentarts_triage_observations", True)
    created = db_client.post(
        "/api/vitals",
        json={
            "kind": "bp",
            "measured_at": _measured(days_ago=1),
            "systolic": 128,
            "diastolic": 82,
            "pulse": 70,
        },
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text

    _post_episode(db_client, user, complaint="我流鼻涕", key="bbbbbbb1-cccc-4333-8ddd-eeeeeeeeeeee")

    assert "observations" in fake.calls[0]
    first = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert first["gate"]["observations"] == {"vitals": 1, "device_days": 7}

    monkeypatch.setattr(settings, "agentarts_triage_observations", False)
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "三天了"},
        headers=_sse_headers(user, "bbbbbbb2-cccc-4333-8ddd-eeeeeeeeeeee"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert "observations" not in fake.calls[1]
    # 本轮真的没带：done 与详情页的回执都是 null，落库 gate 也不再留着那个键
    assert dict(events[-1][1])["gate"]["observations"] is None
    second = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert second["gate"]["observations"] is None

    async def stored_gate(session: AsyncSession) -> dict[str, Any] | None:
        row = await session.get(episode_models.Episode, 1)
        assert row is not None
        return row.gate

    gate = run_db(stored_gate)
    assert gate is not None
    assert "observations" not in gate


# ---- 生成与兜底 ----


def test_draft_ready_streams_full_result(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    names = _names(events)

    assert names[0] == "stage"
    assert "citation" in names
    assert names.count("result_section") == 5
    assert names[-1] == "done"
    done = dict(events[-1][1])
    assert done["triage"] == "clinic"
    assert done["conditions_count"] == 1
    assert done["degraded"] is False
    # 审计问题 6：首版不带修订通知，done 里带当前修订号（首版即 1）
    assert done["revision"] == 1
    kinds = [event[1].get("kind") for event in events if event[0] == "notice"]
    assert "result_updated" not in kinds
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["triage"]["triage_label"] == "门诊"
    assert sections["conditions"][0]["name"] == "上呼吸道感染"
    assert sections["prep"]["bring"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["citations_verified"] == 1
    assert detail["profile_snapshot"]["sex"] == "female"
    # v2：normalized 是理解输出的回填；首版结果即 revision=1（平台口径）
    assert detail["normalized"]["symptom"] == ["发热"]
    assert detail["episode"]["revision"] == 1


def test_platform_unavailable_falls_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([BizException(ErrorCode.AGENTARTS_UNAVAILABLE)])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "clinic"
    assert done["degraded"] is True
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["department"]["department_primary"] == "全科医学科"
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["gate"]["fallback"] is True
    # 首诊失败无可保结果：照旧兑底，不带补充失败痕迹
    assert detail["gate"]["supplement_failed"] is False


def test_invalid_draft_enum_falls_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready(triage="门诊")])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert dict(events[-1][1])["degraded"] is True


def test_unverified_citation_deletes_conclusion(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """约束四：核不上的条目删除；仅剩的候选也被删光时不输出档位与科室。"""
    condition = {
        "name": "上呼吸道感染",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "x",
                "section": "y",
                "quote": "这句在池子里完全找不到",
            }
        ],
    }
    fake = Platform([_draft_ready(conditions=[condition])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    names = _names(events)
    done = dict(events[-1][1])

    # 删空不出档：done 不带档位，流里没有任何分诊段落
    assert events[-1][0] == "done"
    assert done["triage"] is None
    assert done["conditions_count"] == 0
    assert done["degraded"] is False
    assert done["gate"]["no_conclusion"] is True
    assert "result_section" not in names
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert notices[-1]["kind"] == "no_conclusion"
    assert notices[-1]["text"] == compose.NO_CONCLUSION_NOTICE
    # no_conclusion 出口复用自我观察随访规则：done 与详情都说提醒已建
    assert done["reminder_created"] is True

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None
    assert detail["episode"]["status"] == "saved"
    # 坏证据一条 + 删空的条件本身又记一次：单条件删空共记 2 次
    assert detail["gate"]["citations_dropped"] == 2
    assert detail["gate"]["citations_verified"] == 0
    assert detail["gate"]["no_conclusion"] is True
    assert detail["no_conclusion_notice"] == compose.NO_CONCLUSION_NOTICE
    assert detail["reminder_created"] is True


def test_unknown_condition_name_is_dropped(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    condition = {
        "name": "神秘未知综合征X",
        "evidence": [
            {"evidence_idx": 0, "doc_title": "x", "section": "y", "quote": "以鼻塞、流涕为主要表现"}
        ],
    }
    fake = Platform([_draft_ready(conditions=[condition])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    # 词表外的病名删除；删空同样不出档
    assert done["conditions_count"] == 0
    assert done["triage"] is None
    assert "result_section" not in _names(events)


def test_all_conditions_deleted_publishes_no_conclusion(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """B02-stop 复现：平台删光候选后仍回 draft_ready，后端不得出档。"""
    bad_quote = {"evidence_idx": 0, "doc_title": "x", "section": "y", "quote": "编造的引文"}
    conditions = [
        {"name": "上呼吸道感染", "evidence": [dict(bad_quote)]},
        {"name": "急性鼻窦炎", "evidence": [dict(bad_quote)]},
    ]
    fake = Platform([_draft_ready(conditions=conditions)])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert done["triage"] is None
    assert done["conditions_count"] == 0
    assert done["gate"]["citations_dropped"] == 4
    assert done["gate"]["no_conclusion"] is True


def test_platform_emptied_candidates_publishes_no_conclusion(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """live 实测（Issue31Fix）：平台闸门删光候选后仍回 draft_ready，后端不得出档。"""
    response = _draft_ready(conditions=[])
    response["removed_conditions"] = [{"index": 0, "reason": "INVALID_CITATION_OR_SHAPE"}]
    response["gate_actions"] = {"citation_failed": 1}
    fake = Platform([response])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    names = _names(events)
    done = dict(events[-1][1])

    # 约束四删除不分方：平台删空与后端删空同样不出档，流里无任何分诊段落
    assert events[-1][0] == "done"
    assert done["triage"] is None
    assert done["conditions_count"] == 0
    assert done["degraded"] is False
    assert done["gate"]["no_conclusion"] is True
    assert done["gate"]["citations_dropped"] == 1
    assert "result_section" not in names
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert notices[-1]["kind"] == "no_conclusion"
    assert notices[-1]["text"] == compose.NO_CONCLUSION_NOTICE
    assert done["reminder_created"] is True

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["no_conclusion"] is True
    assert detail["no_conclusion_notice"] == compose.NO_CONCLUSION_NOTICE


def test_no_conclusion_save_creates_followup_readable_from_endpoint(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审计问题 1 的随访不可达：删空出口建自我观察式随访提醒，不发任何档位。"""
    condition = {
        "name": "上呼吸道感染",
        "evidence": [
            {"evidence_idx": 0, "doc_title": "x", "section": "y", "quote": "池子里没有这句"}
        ],
    }
    fake = Platform([_draft_ready(conditions=[condition])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    # 约束四完好：流里没有任何档位与科室
    assert done["triage"] is None
    assert "result_section" not in _names(events)
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None

    # 提醒行落在 created_at + 48 小时，从提醒端点可读（api.md 10.1）
    created = datetime.fromisoformat(detail["episode"]["created_at"])
    due_day = (created + timedelta(hours=48)).strftime("%Y-%m-%d")
    data = _body(db_client.get("/api/reminders", params={"date": due_day}, headers=_auth(user)))[
        "data"
    ]
    assert len(data["groups"]["followup"]) == 1
    assert data["groups"]["recheck"] == []


def test_zero_candidate_draft_still_publishes_result(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """删空不出档只看删除致空：平台没给候选（conditions 从头为空）维持出档。"""
    fake = Platform([_draft_ready(conditions=[])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert done["triage"] == "clinic"
    assert done["conditions_count"] == 0
    assert done["degraded"] is False
    assert done["gate"]["no_conclusion"] is False
    assert done["gate"]["citations_dropped"] == 0
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["triage"]["triage_label"] == "门诊"
    assert sections["department"]["department_primary"] == "呼吸内科"
    assert sections["conditions"] == []

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "clinic"
    assert detail["result"]["conditions"] == []
    assert detail["gate"]["no_conclusion"] is False


# ---- 追问 ----


def test_medication_question_single_round_flow(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """v2 单问流程：一次一问、答案原文进台账、平台收到累计回答。"""
    fake = Platform(
        [
            _question_response("medication", "这次生病后用过什么药吗？"),
            _draft_ready(),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：鼻塞流涕", key=_KEY)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"
    assert detail["clarify"]["pending"]["purpose"] == "medication"
    assert detail["clarify"]["asked_count"] == 1

    response = db_client.post(
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "unknown", "text": ""},
        headers=_sse_headers(user, "11111111-2222-4333-8444-555555555555"),
    )
    assert response.status_code == 200
    # 第二次调用带累计台账：unknown 动作原样传递，不转成「没有」
    assert fake.calls[1]["answers"] == [
        {"answer_id": "a1", "question_id": "q1", "action": "unknown", "text": ""}
    ]
    assert fake.calls[1]["base_revision"] == 0
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"


def test_empty_retrieval_insufficient_falls_back_without_asking(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """io.5：空检索重试一次后 insufficient_evidence，缺项未评估、不可补问。"""
    fake = Platform(
        [
            {
                "status": "insufficient_evidence",
                "error_code": "NO_RETRIEVAL_EVIDENCE",
                "missing_fields": [],
                "unknown_fields": [],
                "clarification_request": None,
                "draft": None,
                "needs_backend_fallback": True,
                "retrieval": {
                    "attempts": 2,
                    "retry_used": True,
                    "status": "empty",
                    "field_status_evaluated": False,
                },
            }
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "合成测试：鼻塞流涕"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["degraded"] is True
    # 只调了一次平台：空检索不触发补问轮
    assert len(fake.calls) == 1
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["retrieval"] == {
        "attempts": 2,
        "retry_used": True,
        "status": "empty",
        "field_status_evaluated": False,
    }
    # 平台业务体 error_code 落进 gate.platform_error，供排查
    assert detail["gate"]["platform_error"] == {"error_code": "NO_RETRIEVAL_EVIDENCE"}


def test_platform_business_error_lands_in_gate(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """平台 2005 INVALID_REQUEST：业务错误码落日志与 gate.platform_error。

    兑底行为本身不变，只是不再丢失错误码（内部分析用，不下发用户文案）。"""
    fake = Platform(
        [
            {
                "status": "failed",
                "error_code": "INVALID_REQUEST",
                "error": {"code": 2005, "message": "请求未通过检查", "retryable": False},
                "retrieval": {
                    "attempts": 0,
                    "retry_used": False,
                    "status": "not_called",
                },
            }
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "合成测试：发热咽痛"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["degraded"] is True
    assert len(fake.calls) == 1
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["platform_error"] == {
        "error_code": "INVALID_REQUEST",
        "code": 2005,
        "message": "请求未通过检查",
        "retryable": False,
    }


def test_single_question_then_answer(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform(
        [
            _question_response("duration", "这次不舒服持续多久了？"),
            _draft_ready(triage="clinic", department="呼吸内科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "我流鼻涕"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [event for event in events if event[0] == "question"]
    assert len(questions) == 1, "单问协议：一次调用只下发一个问题"
    question = dict(questions[0][1])

    # 后端赋号：question_id 稳定，答案凭它关联
    assert question["question_id"] == "q1"
    assert question["purpose"] == "duration"
    assert question["text"] == "这次不舒服持续多久了？"
    assert question["can_skip"] is True
    assert "done" not in _names(events)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "三天了"},
        headers=_sse_headers(user, "33333333-4444-4555-8666-777777777777"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "done"
    second_request = fake.calls[1]
    # 原文进：答案逐字进台账，后端不做字段折算
    assert second_request["answers"] == [
        {"answer_id": "a1", "question_id": "q1", "action": "answer", "text": "三天了"}
    ]
    assert second_request["clarification"]["asked_count"] == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    # understanding 回传验证由真实联调覆盖；这里验证回填展示来自理解输出
    assert detail["normalized"]["symptom"] == ["发热"]


def test_answer_rejects_wrong_question_id(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_question_response("duration")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕", key="44444444-5555-4666-8777-888888888888")

    response = db_client.post(
        "/api/episodes/1/clarify",
        json={"question_id": "q9", "action": "answer", "text": "三天"},
        headers=_sse_headers(user, "55555555-6666-4777-8888-999999999999"),
    )

    assert response.status_code == 400
    assert _body(response)["code"] == 2007


def test_answer_can_raise_red_flag(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_question_response("associated_symptoms", "还有别的不舒服吗？")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕", key="66666666-7777-4888-8999-aaaaaaaaaaaa")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "胸口疼得厉害，出冷汗"},
        headers=_sse_headers(user, "77777777-8888-4999-8aaa-bbbbbbbbbbbb"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "emergency"
    assert done["gate"]["red_flags"]
    assert len(fake.calls) == 1  # 答案命中红旗后不再调平台

    # 台账保留原文：红旗短路不清回答记录
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"


def test_skip_clarify_generates(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_question_response("duration"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕", key="88888888-9999-4000-8bbb-cccccccccccc")

    with db_client.stream(
        "POST",
        "/api/episodes/1/skip-clarify",
        json=None,
        headers=_sse_headers(user, "99999999-aaaa-4111-8ccc-dddddddddddd"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "done"
    assert fake.calls[1]["clarification"]["skipped"] is True
    assert fake.calls[1]["answers"] == []


def test_answer_requires_valid_state(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    # 已完成（saved）的问诊：带问题号的回答被拒，主动补充必须 question_id=null
    response = db_client.post(
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "三天"},
        headers=_sse_headers(user, "aaaaaaa1-bbbb-4222-8ddd-eeeeeeeeeeee"),
    )
    assert response.status_code == 409
    assert _body(response)["code"] == 2005

    # 合法的主动补充：走同一端点，question_id 为 null
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：还有点咳嗽"},
        headers=_sse_headers(user, "aaaaaaa2-bbbb-4222-8ddd-eeeeeeeeeeee"),
    ) as stream:
        stream.read()
    assert fake.calls[1]["answers"][-1]["question_id"] is None
    assert fake.calls[1]["base_revision"] == 1


# ---- 重试 ----


def test_retry_after_unexpected_failure(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([RuntimeError("平台侧炸了"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "error"
    assert dict(events[-1][1])["retryable"] is True
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "failed"

    with db_client.stream(
        "POST",
        "/api/episodes/1/retry",
        json=None,
        headers=_sse_headers(user, "bbbbbbb1-cccc-4333-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "done"
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"


def test_retry_rejects_ready_episode(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    response = db_client.post(
        "/api/episodes/1/retry",
        json=None,
        headers=_sse_headers(user, "ccccccc1-dddd-4444-8fff-000000000000"),
    )

    assert response.status_code == 409
    assert _body(response)["code"] == 2005


# ---- 幂等 ----


def test_same_key_replays_without_second_call(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        first = stream.read().decode()

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        second = stream.read().decode()

    assert len(fake.calls) == 1
    assert _parse_events(second)[-1][0] == "done"
    assert _parse_events(first)[-1][0] == "done"


def test_same_key_different_body_conflicts(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    response = db_client.post(
        "/api/episodes",
        json={"complaint": "另一次完全不同的主诉"},
        headers=_sse_headers(user),
    )

    assert response.status_code == 409
    assert _body(response)["code"] == 2006


# ---- 读端点与删除 ----


def test_detail_hides_other_users_and_expired(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    other = _register(db_client, "13800000003")
    response = db_client.get("/api/episodes/1", headers=_auth(other))
    assert response.status_code == 404
    assert _body(response)["code"] == 2004

    db_client.app  # noqa: B018
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    expires = detail["episode"]["expires_at"]
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", expires)


def test_detail_carries_platform_audit(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """把平台回显的 request_id 与 workflow_version 落库，详情可复核。"""
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["audit"] == {
        "platform_request_id": fake.calls[0]["request_id"],
        "workflow_version": "2026-11-26.mainflow-io.6",
    }
    # 审计面不混入公开 gate
    assert "platform" not in detail["gate"]


def test_detail_audit_is_null_without_platform_call(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """红旗短路不调平台：没有回显可记，audit 为 null（同加审计前的老数据）。"""
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="胸口疼，没有缓解，出汗")

    assert fake.calls == []
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["audit"] is None


def test_detail_has_no_vitals_snapshot_or_qa_turns(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """vitals_snapshot 建列至今无写入点、qa_turns 恒空：两者已从详情契约删除。"""
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "vitals_snapshot" not in detail
    assert "qa_turns" not in detail
    # 取代 qa_turns 的对话流与保留的回看/审计字段仍在
    assert detail["turns"] == []
    assert detail["episode"]["revision"] == 1
    assert detail["audit"] == {
        "platform_request_id": fake.calls[0]["request_id"],
        "workflow_version": "2026-11-26.mainflow-io.6",
    }


def test_expired_episode_is_404(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    db_execute: Any,
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)
    db_execute("UPDATE episode SET expires_at = now() - interval '1 day'")

    response = db_client.get("/api/episodes/1", headers=_auth(user))

    assert response.status_code == 404
    assert _body(response)["code"] == 2004


def test_list_filters_and_pages(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready(triage="self_observe", department="全科医学科"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="第一次", key="ddddddd1-eeee-4555-8000-111111111111")
    _post_episode(db_client, user, complaint="第二次", key="eeeeeee1-ffff-4666-8111-222222222222")

    response = db_client.get("/api/episodes", headers=_auth(user))
    data = _body(response)["data"]
    assert data["total"] == 2
    assert data["records"][0]["complaint_excerpt"] == "第二次"

    filtered = db_client.get("/api/episodes?triage=self_observe", headers=_auth(user))
    assert _body(filtered)["data"]["total"] == 1

    paginated = db_client.get("/api/episodes?page=2&size=1", headers=_auth(user))
    assert _body(paginated)["data"]["total"] == 2
    assert len(_body(paginated)["data"]["records"]) == 1


# ---- 保存与提醒 ----


async def _episode_reminders(
    session: AsyncSession, episode_id: int
) -> list[reminder_models.Reminder]:
    rows = await session.execute(
        select(reminder_models.Reminder).where(reminder_models.Reminder.episode_id == episode_id)
    )
    return list(rows.scalars())


async def _episode_row(session: AsyncSession, episode_id: int) -> episode_models.Episode:
    row = await session.get(episode_models.Episode, episode_id)
    assert row is not None
    return row


async def _pending_rechecks(session: AsyncSession, user_id: int) -> list[reminder_models.Reminder]:
    rows = await session.execute(
        select(reminder_models.Reminder).where(
            reminder_models.Reminder.user_id == user_id,
            reminder_models.Reminder.kind == reminder_models.KIND_RECHECK,
            reminder_models.Reminder.status == reminder_models.STATUS_PENDING,
        )
    )
    return list(rows.scalars())


async def _shift_reminder_day(session: AsyncSession, episode_id: int, days: int) -> None:
    """把已有提醒的 due_at 挪早 days 天，模拟两次问诊落在不同日。"""
    row = await session.scalar(
        select(reminder_models.Reminder).where(reminder_models.Reminder.episode_id == episode_id)
    )
    assert row is not None
    row.due_at = row.due_at - timedelta(days=days)
    await session.commit()


def test_clinic_generation_auto_archives_and_creates_recheck(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]

    # 生成完成即归档，不依赖任何手动确认（issue #24）
    assert detail["episode"]["status"] == "saved"
    assert detail["episode"]["saved_at"]
    assert detail["reminder_created"] is True

    reminders = run_db(partial(_episode_reminders, episode_id=1))
    assert len(reminders) == 1
    assert reminders[0].kind == "recheck"
    assert reminders[0].status == "pending"
    # 默认复查提醒：episode.created_at + 3 天的 09:00 上海时间（策略在后端，前端不再挑日期）
    assert reminders[0].due_at.astimezone(ZoneInfo("Asia/Shanghai")).hour == 9

    # 同一幂等键重放不重复归档、不翻倍提醒
    _post_episode(db_client, user)
    reminders_again = run_db(partial(_episode_reminders, episode_id=1))
    assert len(reminders_again) == 1


def test_self_observe_generation_creates_followup(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    fake = Platform([_draft_ready(triage="self_observe", department="全科医学科")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"

    reminders = run_db(partial(_episode_reminders, episode_id=1))
    assert len(reminders) == 1
    assert reminders[0].kind == "followup"


def test_emergency_generation_archives_without_reminder(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    fake = Platform([_draft_ready(triage="emergency", department="急诊科")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]

    # 急诊档照常归档，但不建提醒：去急诊不需要应用提醒
    assert detail["episode"]["status"] == "saved"
    assert detail["reminder_created"] is False
    assert run_db(partial(_episode_reminders, episode_id=1)) == []


def test_same_day_recheck_reminders_merge_for_user(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """审计问题 7 ①：同一用户同日两张门诊提醒合并为一张。"""
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科") for _ in range(2)])
    monkeypatch.setattr(platform, "call_triage", fake)

    _post_episode(db_client, user, key="11111111-2222-4333-8444-555555555555")
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["reminder_created"] is True

    # 同日第二次门诊问诊：不新建提醒，复用已有那张
    _post_episode(db_client, user, key="22222222-3333-4444-8555-666666666666")
    detail = _body(db_client.get("/api/episodes/2", headers=_auth(user)))["data"]
    assert detail["reminder_created"] is False

    user_id = user["user"]["id"]
    rechecks = run_db(partial(_pending_rechecks, user_id=user_id))
    assert len(rechecks) == 1
    assert rechecks[0].episode_id == 1

    # 幂等重放不翻倍
    _post_episode(db_client, user, key="22222222-3333-4444-8555-666666666666")
    assert len(run_db(partial(_pending_rechecks, user_id=user_id))) == 1


def test_recheck_reminders_on_different_days_do_not_merge(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """审计问题 7 ②：合并按上海时区日界判断，不同日两张照建。"""
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科") for _ in range(2)])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, key="11111111-2222-4333-8444-555555555555")

    # 模拟首次问诊落在前一天：把已有提醒挪早一天，两次问诊的 due 日不同
    run_db(partial(_shift_reminder_day, episode_id=1, days=1))
    _post_episode(db_client, user, key="22222222-3333-4444-8555-666666666666")

    user_id = user["user"]["id"]
    rechecks = run_db(partial(_pending_rechecks, user_id=user_id))
    assert len(rechecks) == 2
    due_days = {row.due_at.astimezone(ZoneInfo("Asia/Shanghai")).date() for row in rechecks}
    assert len(due_days) == 2


def test_followup_reminders_do_not_merge_same_day(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """审计问题 7 ④：复评提醒每张对应一次独立随访记录，同日两次不合并。"""
    fake = Platform(
        [_draft_ready(triage="self_observe", department="全科医学科") for _ in range(2)]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, key="11111111-2222-4333-8444-555555555555")
    _post_episode(db_client, user, key="22222222-3333-4444-8555-666666666666")

    for episode_id in (1, 2):
        reminders = run_db(partial(_episode_reminders, episode_id=episode_id))
        assert len(reminders) == 1
        assert reminders[0].kind == "followup"


def test_doc_title_and_section_display_cleanup(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 3 + 用户报 4c：doc_title 表内折人文标题，section 尾部分片
    序号去噪声；均为 issue56.19 实测采集值（同一文档的真实对）。"""
    condition = {
        "name": "上呼吸道感染",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "1645425822651_51288.pdf",
                "section": "常见动物致伤诊疗规范（2021年版）\n九、蚂蚁蜇伤诊疗流程图(6)",
                "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
            }
        ],
    }
    fake = Platform([_draft_ready(conditions=[condition])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    citations = [dict(event[1]) for event in events if event[0] == "citation"]
    assert citations[0]["items"][0]["doc_title"] == "常见动物致伤诊疗规范"
    assert (
        citations[0]["items"][0]["section"]
        == "常见动物致伤诊疗规范（2021年版）\n九、蚂蚁蜇伤诊疗流程图"
    )

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    evidence = detail["result"]["conditions"][0]["evidence"][0]
    assert evidence["doc_title"] == "常见动物致伤诊疗规范"
    assert evidence["section"] == "常见动物致伤诊疗规范（2021年版）\n九、蚂蚁蜇伤诊疗流程图"


def test_citation_section_strips_repeated_doc_title(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 4：平台 section 以文档名整行开头，后端剥前缀再下发；
    剥完为空置 null（前端只显示文档名）；干净栏目原样保留。"""
    condition = {
        "name": "上呼吸道感染",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "常见轻微病症健康管理专家共识（2025版）.pdf",
                "section": (
                    "常见轻微病症健康管理专家共识（2025版）"
                    "\n二、常见轻微病症的症状识别、健康管理和常(5)"
                ),
                "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
            },
            {
                "evidence_idx": 0,
                "doc_title": "常见轻微病症健康管理专家共识（2025版）.pdf",
                "section": "常见轻微病症健康管理专家共识（2025版）",
                "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
            },
            {
                "evidence_idx": 0,
                "doc_title": "1734003068272_31058.pdf",
                "section": "三、临床表现",
                "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
            },
        ],
    }
    fake = Platform([_draft_ready(conditions=[condition])])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    citations = [dict(event[1]) for event in events if event[0] == "citation"]
    items = citations[0]["items"]

    # 真实采集值：section 以清洗后标题开头，剥前缀与残留换行
    assert items[0]["doc_title"] == "常见轻微病症健康管理专家共识（2025版）"
    assert items[0]["section"] == "二、常见轻微病症的症状识别、健康管理和常"
    # 剥完为空：section=null，前端只显示文档名
    assert items[1]["doc_title"] == "常见轻微病症健康管理专家共识（2025版）"
    assert items[1]["section"] is None
    # 干净栏目（水痘诊疗方案类）不受影响
    assert items[2]["doc_title"] == "水痘诊疗方案"
    assert items[2]["section"] == "三、临床表现"

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    stored = detail["result"]["conditions"][0]["evidence"]
    assert stored[0]["section"] == "二、常见轻微病症的症状识别、健康管理和常"
    assert stored[1]["section"] is None
    assert stored[2]["section"] == "三、临床表现"


def test_delete_removes_episode(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    response = db_client.delete("/api/episodes/1", headers=_auth(user))
    assert response.status_code == 200

    detail = db_client.get("/api/episodes/1", headers=_auth(user))
    assert detail.status_code == 404


# ---- v2 状态机：三出口与修订（issue #23） ----


def _coverage_response(
    triage: str, department: str = "皮肤科", narrative: str | None = None
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "out_of_coverage",
        "understanding": {},
        "normalized": {"symptom": "皮疹"},
        "self_attribution": [],
        "question": None,
        "draft": {
            "triage": triage,
            "department_primary": department,
            "department_secondary": None,
            "conditions": [],
        },
        "output_list": [],
    }
    if narrative is not None:
        payload["narrative"] = narrative
    return payload


def test_out_of_coverage_keeps_verified_self_observe(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    fake = Platform([_coverage_response("self_observe")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：皮肤起了红点", key=_KEY)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    # 覆盖不足不再抬档：独立核验的 self_observe 保留，conditions 仍整节空
    assert detail["result"]["triage"] == "self_observe"
    assert detail["result"]["triage_label"] == "自我观察"
    assert detail["result"]["out_of_coverage"] is True
    assert detail["result"]["conditions"] == []
    assert detail["gate"]["out_of_coverage"] is True
    assert detail["episode"]["status"] == "saved"
    assert detail["reminder_created"] is True

    reminders = run_db(partial(_episode_reminders, episode_id=1))
    assert len(reminders) == 1
    assert reminders[0].kind == reminder_models.KIND_FOLLOWUP
    assert reminders[0].status == reminder_models.STATUS_PENDING
    episode_row = run_db(partial(_episode_row, episode_id=1))
    assert reminders[0].due_at == episode_row.created_at + timedelta(hours=48)


def test_out_of_coverage_stores_and_streams_narrative(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    narrative = "从你描述的情况看，可以先自我观察；症状加重或出现新情况时，请到皮肤科就诊。"
    fake = Platform([_coverage_response("self_observe", narrative=narrative)])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "合成测试：皮肤起了红点"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["narrative"] == narrative
    section_events = [event for event in events if event[0] == "result_section"]
    assert section_events[0][1]["section"] == "narrative"

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "self_observe"
    assert detail["result"]["narrative"] == narrative


def test_out_of_coverage_drops_rejected_narrative(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_coverage_response("self_observe", narrative="建议每天服用某药100毫克。")])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "合成测试：皮肤起了红点"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "self_observe"
    assert "narrative" not in detail["result"]


def test_revision_to_self_observe_retargets_pending_recheck(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="皮肤科"),
            _coverage_response("self_observe"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：皮肤起了红点", key=_KEY)

    initial = run_db(partial(_episode_reminders, episode_id=1))
    assert len(initial) == 1
    assert initial[0].kind == reminder_models.KIND_RECHECK
    reminder_id = initial[0].id

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：只是短时轻微，休息后缓解"},
        headers=_sse_headers(user, "ddddddd1-eeee-4fff-8aaa-bbbbbbbbbbbb"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    assert events[-1][0] == "done"

    reminders = run_db(partial(_episode_reminders, episode_id=1))
    assert len(reminders) == 1
    assert reminders[0].id == reminder_id
    assert reminders[0].kind == reminder_models.KIND_FOLLOWUP
    assert reminders[0].status == reminder_models.STATUS_PENDING
    episode_row = run_db(partial(_episode_row, episode_id=1))
    assert reminders[0].due_at == episode_row.created_at + timedelta(hours=48)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 2
    assert detail["result"]["triage"] == "self_observe"
    assert detail["result_history"][0]["revision"] == 1
    assert detail["result_history"][0]["result"]["triage"] == "clinic"
    # 补充气泡与它推出的结果版本对齐，问诊追问不产生结果所以没有版本号
    supplement = detail["turns"][-1]
    assert supplement["kind"] == "supplement"
    assert supplement["revision"] == 2
    assert all(turn["revision"] is None for turn in detail["turns"] if turn["kind"] == "clarify")


def test_out_of_coverage_keeps_emergency(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_coverage_response("emergency", "急诊科")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：剧烈头痛", key=_KEY)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"


def test_not_understood_with_question_forwards_single_question(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform(
        [
            _question_response("other", "想说说哪里不舒服吗？", status="not_understood"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "我今天吃了火锅"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [event for event in events if event[0] == "question"]

    # 没听懂版：对话式追问，不吐分诊模板
    assert len(questions) == 1
    assert questions[0][1]["not_understood"] is True
    assert "done" not in _names(events)
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None


def _not_understood_response() -> dict[str, Any]:
    """没听懂且不发问的平台响应（PR-C 实测形态：不带 question 即结束）。"""
    return {"status": "not_understood", "question": None, "understanding": {}}


def _answer_clarify(
    client: TestClient,
    data: dict[str, Any],
    episode_id: int,
    question_id: str,
    text: str,
    key: str,
) -> list[tuple[str, dict[str, Any]]]:
    with client.stream(
        "POST",
        f"/api/episodes/{episode_id}/clarify",
        json={"question_id": question_id, "action": "answer", "text": text},
        headers=_sse_headers(data, key),
    ) as stream:
        body = stream.read().decode()
    return _parse_events(body)


def test_not_understood_without_question_falls_back_then_completes(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-C ①：模糊主诉 → 平台不发问 → 后端兑底追问 → 回答重发 → 正常完成。"""
    fake = Platform(
        [
            _not_understood_response(),
            _draft_ready(triage="clinic", department="全科医学科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "我最近不太舒服"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [event for event in events if event[0] == "question"]

    # 兑底追问卡：固定一问、not_understood 标记照发，流未结束
    assert len(questions) == 1
    assert questions[0][1]["not_understood"] is True
    assert questions[0][1]["purpose"] == "other"
    assert questions[0][1]["text"] == compose.NOT_UNDERSTOOD_FALLBACK_QUESTION
    assert "done" not in _names(events)
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"
    assert detail["clarify"]["asked_count"] == 1
    assert detail["clarify"]["pending"]["not_understood"] is True
    assert detail["gate"]["not_understood"] is False

    # 回答兑底追问：对齐现有 clarify 链路重发（answers 台账 + base_revision 幂等）
    events = _answer_clarify(
        db_client,
        user,
        1,
        questions[0][1]["question_id"],
        "肚子隐隐作痛，从昨晚开始",
        "aaaaaaa1-bbbb-4222-8ddd-eeeeeeeeeeee",
    )
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "clinic"
    assert len(fake.calls[1]["answers"]) == 1
    assert fake.calls[1]["answers"][0]["text"] == "肚子隐隐作痛，从昨晚开始"
    assert fake.calls[1]["base_revision"] == 0
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["result"]["triage"] == "clinic"
    assert detail["gate"]["not_understood"] is False


def test_not_understood_two_fallback_rounds_then_terminal(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-C ②：两轮兑底追问仍听不懂 → 终止 + 通知，追问诚实计入额度。"""
    fake = Platform([_not_understood_response() for _ in range(3)])
    monkeypatch.setattr(platform, "call_triage", fake)
    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "我最近不太舒服"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    first = [dict(event[1]) for event in _parse_events(body) if event[0] == "question"][0]

    events = _answer_clarify(
        db_client,
        user,
        1,
        first["question_id"],
        "就是不舒服",
        "aaaaaaa1-bbbb-4222-8ddd-eeeeeeeeeeee",
    )
    second = [dict(event[1]) for event in events if event[0] == "question"][0]
    assert second["question_id"] != first["question_id"]
    assert second["not_understood"] is True

    events = _answer_clarify(
        db_client,
        user,
        1,
        second["question_id"],
        "还是说不清",
        "bbbbbbb1-cccc-4333-8eee-ffffffffffff",
    )
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    done = dict(events[-1][1])

    # 第二轮兑底追问后仍听不懂：温和终止，不再发问
    assert [event for event in events if event[0] == "question"] == []
    assert notices[-1]["kind"] == "not_understood"
    assert notices[-1]["text"] == compose.NOT_UNDERSTOOD_NOTICE
    assert done["triage"] is None
    assert done["gate"]["not_understood"] is True
    # 额度诚实计数：两张兑底追问卡都计入 asked_count（10/5 台账口径）
    assert len(fake.calls) == 3
    assert fake.calls[2]["clarification"]["asked_count"] == 2
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["result"] is None
    assert detail["gate"]["not_understood"] is True
    assert detail["not_understood_notice"] == compose.NOT_UNDERSTOOD_NOTICE


def test_not_understood_terminal_excluded_from_stats_and_list(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-C ③：未听懂终态不进近 90 天统计与档案列表；no_conclusion 合法行保留。"""
    emptied = _draft_ready(conditions=[])
    emptied["removed_conditions"] = [{"index": 0, "reason": "INVALID_CITATION_OR_SHAPE"}]
    emptied["gate_actions"] = {"citation_failed": 1}
    fake = Platform([emptied])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="头有点晕", key="11111111-2222-4333-8aaa-bbbbbbbbbbbb")

    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(
        db_client, user, complaint="流鼻涕三天了", key="22222222-3333-4444-8bbb-cccccccccccc"
    )

    # 最新一条落未听懂终态：用来证明它不遮蔽 latest_triage、不污染统计
    fake = Platform([_not_understood_response(), _not_understood_response()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(
        db_client, user, complaint="我最近不太舒服", key="33333333-4444-4555-8ccc-dddddddddddd"
    )
    with db_client.stream(
        "POST",
        "/api/episodes/3/skip-clarify",
        json=None,
        headers=_sse_headers(user, "44444444-5555-4666-8ddd-eeeeeeeeeeee"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])
    assert done["gate"]["not_understood"] is True

    # 档案列表：未听懂行不出现，no_conclusion 行保留
    data = _body(db_client.get("/api/episodes", headers=_auth(user)))["data"]
    assert data["total"] == 2
    assert [record["complaint_excerpt"] for record in data["records"]] == [
        "流鼻涕三天了",
        "头有点晕",
    ]

    overview = _body(db_client.get("/api/archive/overview", headers=_auth(user)))["data"]
    assert overview["trend_summary"]["episodes_90d"] == 2
    assert overview["trend_summary"]["latest_triage"] == "clinic"

    trend = _body(db_client.get("/api/archive/trend?days=90&limit=10", headers=_auth(user)))["data"]
    assert len(trend["triage_points"]) == 2
    assert "我最近不太舒服" not in str(trend)

    # 详情仍可达：历史重开靠 not_understood_notice 补回通知卡
    detail = _body(db_client.get("/api/episodes/3", headers=_auth(user)))["data"]
    assert detail["not_understood_notice"] == compose.NOT_UNDERSTOOD_NOTICE
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["no_conclusion_notice"] == compose.NO_CONCLUSION_NOTICE
    assert detail["not_understood_notice"] is None


def _invalid_draft_response() -> dict[str, Any]:
    """4004 INVALID_DRAFT 实测形态（审计问题 2）：内容拒收，非服务故障。"""
    return {
        "status": "failed",
        "error_code": "INVALID_DRAFT",
        "error": {"code": 4004, "message": "draft is invalid", "retryable": False},
        "retrieval": {"attempts": 0, "retry_used": False, "status": "not_called"},
    }


def test_invalid_draft_routes_to_not_understood_question(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 2 ①：非医疗输入（帮我写一首诗）按没听懂出口发兑底追问卡，
    不出门诊兜底建议，也不建门诊提醒。"""
    fake = Platform([_invalid_draft_response()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "帮我写一首诗"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [dict(event[1]) for event in events if event[0] == "question"]

    assert len(questions) == 1
    assert questions[0]["not_understood"] is True
    assert questions[0]["purpose"] == "other"
    assert questions[0]["text"] == compose.NOT_UNDERSTOOD_FALLBACK_QUESTION
    assert "done" not in _names(events)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"
    assert detail["result"] is None
    assert detail["gate"]["content_rejected"] is True
    # 平台诊断保留在 gate，供排查
    assert detail["gate"]["platform_error"]["error_code"] == "INVALID_DRAFT"


def test_invalid_draft_two_rounds_then_terminal_excluded_from_stats(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 2 ②③：再答仍是内容拒收 → 第二轮兑底追问 → 第二轮后温和
    终态，不出门诊兜底，且终态不计入近 90 天统计与档案列表。"""
    fake = Platform([_invalid_draft_response() for _ in range(3)])
    monkeypatch.setattr(platform, "call_triage", fake)
    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "帮我写一首诗"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    first = [dict(event[1]) for event in _parse_events(body) if event[0] == "question"][0]

    events = _answer_clarify(
        db_client,
        user,
        1,
        first["question_id"],
        "就想要一首关于秋天的诗",
        "aaaaaaa1-bbbb-4222-8ddd-eeeeeeeeeeee",
    )
    second = [dict(event[1]) for event in events if event[0] == "question"][0]
    assert second["not_understood"] is True
    assert second["question_id"] != first["question_id"]
    assert "done" not in _names(events)

    events = _answer_clarify(
        db_client,
        user,
        1,
        second["question_id"],
        "不写诗了",
        "bbbbbbb1-cccc-4333-8eee-ffffffffffff",
    )
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    done = dict(events[-1][1])

    assert [event for event in events if event[0] == "question"] == []
    assert notices[-1]["kind"] == "not_understood"
    assert notices[-1]["text"] == compose.NOT_UNDERSTOOD_NOTICE
    assert done["triage"] is None
    assert done["degraded"] is False
    assert done["gate"]["not_understood"] is True
    assert done["gate"]["content_rejected"] is True
    # 兑底追问诚实计入 ask 台账
    assert fake.calls[2]["clarification"]["asked_count"] == 2

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["result"] is None
    assert detail["gate"]["content_rejected"] is True
    assert detail["not_understood_notice"] == compose.NOT_UNDERSTOOD_NOTICE

    # 终态不入档案列表与近 90 天统计（NOT_UNDERSTOOD_TERMINAL 判据自然覆盖）
    data = _body(db_client.get("/api/episodes", headers=_auth(user)))["data"]
    assert data["total"] == 0
    overview = _body(db_client.get("/api/archive/overview", headers=_auth(user)))["data"]
    assert overview["trend_summary"]["episodes_90d"] == 0


def test_invalid_draft_on_supplement_keeps_verified_result(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 2 ④：已有结果的问诊补充时收到内容拒收（补充文本非医疗），
    旧结果不丢——沿用 PR#73 补充失败保留语义，只叠加失败通知。"""
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            _invalid_draft_response(),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    before = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    old_result = before["result"]
    assert old_result["triage"] == "clinic"

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "帮我写一首诗"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "clinic"
    assert done["degraded"] is False
    assert done["gate"]["content_rejected"] is True
    assert done["gate"]["supplement_failed"] is True
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert notices[-1]["kind"] == "supplement_failed"
    assert notices[-1]["text"] == compose.SUPPLEMENT_FAILED_NOTICE

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 1
    assert detail["result"] == old_result
    assert detail["result_history"] == []
    # 旧结果仍是有效问诊：不落 not_understood，不进失败重问
    assert detail["gate"]["not_understood"] is False
    assert detail["gate"]["content_rejected"] is True
    assert detail["supplement_failed_notice"] == compose.SUPPLEMENT_FAILED_NOTICE
    assert detail["not_understood_notice"] is None
    # 下一次补充仍基于当前修订发起：拒收不得推进修订号
    assert fake.calls[1]["base_revision"] == 1


def test_supplement_reply_question_reopens_clarification(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """补充轮里平台又发问：按普通问诊处理，保留旧结果并回到 clarifying。

    旧结论不能被丢掉，但问题也不该被吞掉：下发 question、要求回答；回答后
    仍以当前修订为基线，接受新草稿再推进 revision。
    """
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            _question_response(purpose="associated_symptoms", text="活动时气够用吗？"),
            _draft_ready(triage="clinic", department="呼吸内科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    before = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert before["episode"]["status"] == "saved"
    assert before["episode"]["revision"] == 1

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "昨晚开始有点咳嗽"},
        headers=_sse_headers(user, "ccccccc1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [dict(event[1]) for event in events if event[0] == "question"]

    assert len(questions) == 1
    assert questions[0]["purpose"] == "associated_symptoms"
    assert questions[0]["text"] == "活动时气够用吗？"
    assert questions[0]["not_understood"] is False
    assert "done" not in _names(events)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"
    assert detail["episode"]["revision"] == 1
    assert detail["episode"]["saved_at"] is not None
    assert detail["result"] == before["result"]
    assert detail["gate"]["supplement_failed"] is False
    assert detail["supplement_failed_notice"] is None
    assert detail["clarify"]["pending"]["question_id"] == questions[0]["question_id"]

    events = _answer_clarify(
        db_client,
        user,
        1,
        questions[0]["question_id"],
        "活动时不喘，就是有点闷",
        "ddddddd1-cccc-4ddd-8eee-ffffffffffff",
    )
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["revision"] == 2
    assert done["triage"] == "clinic"
    assert fake.calls[2]["base_revision"] == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["episode"]["revision"] == 2
    assert detail["clarify"] is None


def _invalid_understanding_response() -> dict[str, Any]:
    """4004 INVALID_UNDERSTANDING 实测形态（harsh 评审场景 10）：理解拒收。

    平台错误体带 retryable=true 与「本次处理未完成，请稍后重试」文案，但
    内容判定重试不变结果——后端只调平台这一次，不再重发。
    """
    return {
        "status": "failed",
        "error_code": "INVALID_UNDERSTANDING",
        "error": {"code": 4004, "message": "本次处理未完成，请稍后重试", "retryable": True},
        "retrieval": {"attempts": 0, "retry_used": False, "status": "not_called"},
    }


def test_invalid_understanding_routes_to_not_understood_without_retry(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """评审场景 10 ①：写诗请求收到 INVALID_UNDERSTANDING 立即转没听懂出口，
    不自动重试（内容判定重试不变结果），不出门诊兜底建议。"""
    fake = Platform([_invalid_understanding_response()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "帮我写一首关于春天的诗"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    questions = [dict(event[1]) for event in events if event[0] == "question"]

    # 立即转没听懂：后端只调平台这一次，没有重试调用
    assert len(fake.calls) == 1
    assert len(questions) == 1
    assert questions[0]["not_understood"] is True
    assert questions[0]["purpose"] == "other"
    assert questions[0]["text"] == compose.NOT_UNDERSTOOD_FALLBACK_QUESTION
    assert "done" not in _names(events)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "clarifying"
    assert detail["result"] is None
    assert detail["gate"]["content_rejected"] is True
    assert detail["gate"]["platform_error"]["error_code"] == "INVALID_UNDERSTANDING"


def test_invalid_understanding_poem_flow_never_emits_medical_card(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """评审场景 10 ②③：写诗全程两轮兑底追问仍拒→温和终止，不出
    门诊/全科就医卡，不归档、不入近 90 天统计。"""
    fake = Platform([_invalid_understanding_response() for _ in range(3)])
    monkeypatch.setattr(platform, "call_triage", fake)
    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "帮我写一首关于春天的诗"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    first = [dict(event[1]) for event in _parse_events(body) if event[0] == "question"][0]

    events = _answer_clarify(
        db_client,
        user,
        1,
        first["question_id"],
        "就随便写写嘛，四句就行",
        "aaaaaaa1-bbbb-4222-8ddd-eeeeeeeeeeee",
    )
    second = [dict(event[1]) for event in events if event[0] == "question"][0]
    assert second["not_understood"] is True
    assert second["question_id"] != first["question_id"]
    assert "done" not in _names(events)

    events = _answer_clarify(
        db_client,
        user,
        1,
        second["question_id"],
        "不写了",
        "bbbbbbb1-cccc-4333-8eee-ffffffffffff",
    )
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    done = dict(events[-1][1])

    # 两轮用尽：温和终止，无门诊/全科就医卡、无降级标记
    assert [event for event in events if event[0] == "question"] == []
    assert notices[-1]["kind"] == "not_understood"
    assert notices[-1]["text"] == compose.NOT_UNDERSTOOD_NOTICE
    assert done["triage"] is None
    assert done["degraded"] is False
    assert done["gate"]["not_understood"] is True
    assert done["gate"]["content_rejected"] is True
    assert len(fake.calls) == 3
    assert fake.calls[2]["clarification"]["asked_count"] == 2

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["result"] is None
    assert detail["gate"]["content_rejected"] is True
    assert detail["not_understood_notice"] == compose.NOT_UNDERSTOOD_NOTICE

    # 写诗终态不归档：不入档案列表与近 90 天统计
    data = _body(db_client.get("/api/episodes", headers=_auth(user)))["data"]
    assert data["total"] == 0
    overview = _body(db_client.get("/api/archive/overview", headers=_auth(user)))["data"]
    assert overview["trend_summary"]["episodes_90d"] == 0


def test_invalid_understanding_on_supplement_keeps_verified_result(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """评审场景 10 ④：已有结果的问诊补充时收到 INVALID_UNDERSTANDING，
    旧结果保留——沿用 PR#73 补充失败保留语义，只叠加失败通知。"""
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            _invalid_understanding_response(),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    before = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    old_result = before["result"]
    assert old_result["triage"] == "clinic"

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "帮我写一首诗"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "clinic"
    assert done["degraded"] is False
    assert done["gate"]["content_rejected"] is True
    assert done["gate"]["supplement_failed"] is True
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert notices[-1]["kind"] == "supplement_failed"
    assert notices[-1]["text"] == compose.SUPPLEMENT_FAILED_NOTICE

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 1
    assert detail["result"] == old_result
    assert detail["result_history"] == []
    assert detail["gate"]["not_understood"] is False
    assert detail["gate"]["content_rejected"] is True
    assert detail["supplement_failed_notice"] == compose.SUPPLEMENT_FAILED_NOTICE
    assert detail["not_understood_notice"] is None
    assert fake.calls[1]["base_revision"] == 1


def test_invalid_request_still_falls_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """边界钉住：2005 INVALID_REQUEST 不盲扩——它也会在真实请求错误场景
    出现（如出站版本声明错误先例），照旧保守兜底，不转没听懂出口。"""
    fake = Platform(
        [
            {
                "status": "failed",
                "error_code": "INVALID_REQUEST",
                "error": {"code": 2005, "message": "请求未通过检查", "retryable": False},
                "retrieval": {"attempts": 0, "retry_used": False, "status": "not_called"},
            }
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "clinic"
    assert detail["result"]["degraded"] is True
    assert detail["gate"]["fallback"] is True
    assert detail["gate"]["content_rejected"] is False
    assert detail["gate"]["platform_error"]["error_code"] == "INVALID_REQUEST"


def test_other_draft_error_codes_still_fall_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计问题 2 ⑤：EMPTY_MODEL_OUTPUT 等其它 4004 变体是生成故障，照旧
    保守兜底（clinic/全科），不转没听懂出口。"""
    fake = Platform(
        [
            {
                "status": "failed",
                "error_code": "EMPTY_MODEL_OUTPUT",
                "error": {"code": 4004, "message": "model output empty", "retryable": False},
                "retrieval": {"attempts": 0, "retry_used": False, "status": "not_called"},
            }
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "clinic"
    assert detail["result"]["degraded"] is True
    assert detail["gate"]["fallback"] is True
    assert detail["gate"]["content_rejected"] is False
    assert detail["gate"]["platform_error"]["error_code"] == "EMPTY_MODEL_OUTPUT"


def test_supplement_after_result_creates_revision(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            _draft_ready(triage="clinic", department="呼吸内科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 1

    # 结果后主动补充：question_id=null，基于当前修订（base_revision=1）
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    assert events[-1][0] == "done"
    done = dict(events[-1][1])
    # 审计问题 6：修订成功在流里告知「结果已更新」，只在流里发，详情不带
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    updated = [notice for notice in notices if notice["kind"] == "result_updated"]
    assert len(updated) == 1
    assert updated[0]["text"] == compose.RESULT_UPDATED_NOTICE
    assert updated[0]["revision"] == 2
    assert done["revision"] == 2

    assert fake.calls[1]["base_revision"] == 1
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    # 旧版本保留为可回看历史，saved_at 不随修订重置
    assert detail["episode"]["revision"] == 2
    assert detail["result_history"][0]["revision"] == 1
    assert detail["result_history"][0]["result"]["triage"] == "clinic"


def test_stale_revision_result_is_discarded(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    late = _draft_ready(triage="self_observe", department="全科医学科")
    late["base_revision"] = 0  # 基于旧基线（尚无结果）的迟到结果
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科"), late])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：咳嗽加重"},
        headers=_sse_headers(user, "ccccccc1-dddd-4eee-8fff-aaaaaaaaaaaa"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    # 迟到结果被丢弃：播当前已落库的结论，revision 不推进
    done = dict(events[-1][1])
    assert done["triage"] == "clinic"
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 1
    assert detail["result"]["triage"] == "clinic"


def test_late_result_does_not_overwrite_audit(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计只记通过迟到守卫的那一版：被丢弃的迟到结果不得覆盖审计值。"""
    late = _draft_ready(triage="self_observe", department="全科医学科")
    late["base_revision"] = 0
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科"), late])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：咳嗽加重"},
        headers=_sse_headers(user, "ccccccc2-dddd-4eee-8fff-bbbbbbbbbbbb"),
    ) as stream:
        stream.read()

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["audit"] == {
        "platform_request_id": fake.calls[0]["request_id"],
        "workflow_version": "2026-11-26.mainflow-io.6",
    }
    # 迟到结果确实来了，只是被丢弃
    assert fake.calls[1]["request_id"] != fake.calls[0]["request_id"]


def test_supplement_failure_keeps_verified_result(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-B：补充失败不得静默覆盖已核验结果——旧结果保留为当前展示，失败只落痕迹。"""
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科", narrative=_VALID_NARRATIVE),
            BizException(ErrorCode.AGENTARTS_UNAVAILABLE),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    before = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert before["episode"]["revision"] == 1
    old_result = before["result"]
    assert old_result["conditions"][0]["name"] == "上呼吸道感染"

    # 结果后主动补充：平台不可用，一次失败不得覆盖旧结果
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    names = _names(events)

    assert events[-1][0] == "done"
    done = dict(events[-1][1])
    assert done["triage"] == "clinic"
    assert done["conditions_count"] == 1
    assert done["degraded"] is False
    assert done["gate"]["supplement_failed"] is True
    # 旧候选、引用与叙述照播；流里先给补充失败通知
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["conditions"][0]["name"] == "上呼吸道感染"
    assert sections["narrative"] == _VALID_NARRATIVE
    assert "citation" in names
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert notices[-1]["kind"] == "supplement_failed"
    assert notices[-1]["text"] == compose.SUPPLEMENT_FAILED_NOTICE
    # 审计问题 6：失败路径不发修订通知，done 仍是当前修订号
    assert "result_updated" not in [notice["kind"] for notice in notices]
    assert done["revision"] == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    # 修订号与回看历史不动：result 一字未改，失败只落在 gate 与通知
    assert detail["episode"]["revision"] == 1
    assert detail["result"] == old_result
    assert detail["result_history"] == []
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["fallback"] is False
    assert detail["gate"]["supplement_failed"] is True
    assert detail["supplement_failed_notice"] == compose.SUPPLEMENT_FAILED_NOTICE
    # 下一次补充仍基于当前修订发起：失败不得推进修订号
    assert fake.calls[1]["base_revision"] == 1


def test_supplement_failure_after_fallback_still_falls_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧结果本身是兑底产物时无可保：照旧出保守兑底，不带补充失败通知。"""
    fake = Platform(
        [
            BizException(ErrorCode.AGENTARTS_UNAVAILABLE),
            BizException(ErrorCode.AGENTARTS_UNAVAILABLE),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="流鼻涕三天了", key=_KEY)
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["gate"]["fallback"] is True

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "ddddddd1-eeee-4fff-8aaa-bbbbbbbccccc"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert events[-1][0] == "done"
    assert done["triage"] == "clinic"
    assert done["degraded"] is True
    assert done["gate"]["fallback"] is True
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert all(notice["kind"] != "supplement_failed" for notice in notices)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["degraded"] is True
    assert detail["result"]["conditions"] == []
    assert detail["gate"]["fallback"] is True
    assert detail["gate"]["supplement_failed"] is False
    assert detail["supplement_failed_notice"] is None


def test_revision_chain_survives_supplement_failure(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """修订链语义不破坏：失败不推进修订号，随后的成功补充照常入链并清痕迹。"""
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            BizException(ErrorCode.AGENTARTS_UNAVAILABLE),
            _draft_ready(triage="clinic", department="呼吸内科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)
    assert (
        _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]["episode"]["revision"]
        == 1
    )

    # 第一次补充失败：修订号停在 1，旧结果保留
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        stream.read()
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 1
    assert detail["gate"]["supplement_failed"] is True

    # 第二次补充成功：照常修订入链，失败痕迹与通知一并清除
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：咳嗽有点加重了"},
        headers=_sse_headers(user, "eeeeeee1-ffff-4aaa-8bbb-cccccccccccc"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    assert events[-1][0] == "done"
    assert dict(events[-1][1])["degraded"] is False
    notices = [dict(event[1]) for event in events if event[0] == "notice"]
    assert all(notice["kind"] != "supplement_failed" for notice in notices)

    assert fake.calls[2]["base_revision"] == 1  # 失败不推进修订号，重试不是迟到结果
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 2
    assert detail["result_history"][0]["revision"] == 1
    assert detail["result_history"][0]["result"]["triage"] == "clinic"
    assert detail["gate"]["supplement_failed"] is False
    assert detail["supplement_failed_notice"] is None


def test_history_snapshot_drops_the_supplement_failure_marker(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """补充失败后重试成功：快照是那一版出站当时的 gate，但不带失败尝试的痕迹。"""
    fake = Platform(
        [
            _draft_ready(triage="clinic", department="呼吸内科"),
            BizException(ErrorCode.AGENTARTS_UNAVAILABLE),
            _draft_ready(triage="clinic", department="呼吸内科"),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)

    async def stored_gate(session: AsyncSession) -> dict[str, Any] | None:
        row = await session.get(episode_models.Episode, 1)
        assert row is not None
        return row.gate

    v1_gate = run_db(stored_gate)
    assert v1_gate is not None
    assert v1_gate["supplement_failed"] is False

    # 第一次补充失败：旧结果保留，失败只落 gate 痕迹，不新增版本
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        stream.read()
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["gate"]["supplement_failed"] is True
    assert detail["result_history"] == []

    # 重试成功：v1 进回看历史，快照逐字段等于 v1 出站当时的 gate，但没有失败痕迹
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：咳嗽有点加重了"},
        headers=_sse_headers(user, "eeeeeee1-ffff-4aaa-8bbb-cccccccccccc"),
    ) as stream:
        stream.read()

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["revision"] == 2
    snapshot_gate = detail["result_history"][0]["gate"]
    assert "supplement_failed" not in snapshot_gate
    assert snapshot_gate == {
        key: value for key, value in v1_gate.items() if key != "supplement_failed"
    }
    # 当前版自己的 gate 照旧带清理后的标记
    assert detail["gate"]["supplement_failed"] is False


def test_ask_limit_forces_stop_before_platform_call(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """B02：到达周期上限后整体停止补问，工作流按现有信息收尾，不硬停。"""
    user_id = user["user"]["id"] if isinstance(user, dict) and "user" in user else 1
    episode = episode_models.Episode(
        user_id=user_id,
        status="clarifying",
        complaint_text="合成测试：发热",
        raw_answers=[
            {"answer_id": f"a{i + 1}", "question_id": f"q{i + 1}", "action": "answer", "text": "答"}
            for i in range(v2.ASK_LIMIT_INITIAL)
        ],
        clarify_state={
            "asked_count": v2.ASK_LIMIT_INITIAL,
            "skipped": False,
            "questions": {f"q{i + 1}": {"purpose": "other"} for i in range(v2.ASK_LIMIT_INITIAL)},
            "pending_question_id": f"q{v2.ASK_LIMIT_INITIAL}",
            "pending": {
                "question_id": f"q{v2.ASK_LIMIT_INITIAL}",
                "purpose": "other",
                "text": "还想补充什么吗？",
                "can_skip": True,
            },
        },
        expires_at=now_shanghai() + timedelta(days=30),
    )

    async def seed(session: AsyncSession) -> int:
        session.add(episode)
        await session.commit()
        return episode.id

    episode_id = run_db(seed)
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科")])
    monkeypatch.setattr(platform, "call_triage", fake)

    # 上限已到：回答触发的下一轮调用必须带 skipped=true
    with db_client.stream(
        "POST",
        f"/api/episodes/{episode_id}/clarify",
        json={"question_id": f"q{v2.ASK_LIMIT_INITIAL}", "action": "answer", "text": "没了"},
        headers=_sse_headers(user),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "done"
    assert fake.calls[0]["clarification"]["skipped"] is True
    assert fake.calls[0]["clarification"]["asked_count"] == v2.ASK_LIMIT_INITIAL
    detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"


def test_crisis_short_circuits_at_intake(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """纯危机：不调工作流、固定应对走 safety 事件、不进分诊（issue #23 第 6 节）。"""
    no_platform = Platform([])
    monkeypatch.setattr(platform, "call_triage", no_platform)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "我最近不想活了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    names = _names(events)

    assert no_platform.calls == [], "危机短路不得调用平台"
    assert names.count("done") == 1
    assert "safety" in names
    safety = dict([event for event in events if event[0] == "safety"][0][1])
    assert safety["kind"] == "crisis"
    assert safety["rule_ids"] == ["CR01"]
    assert any("12356" in line for line in safety["copy"])
    # 不是分诊结论：没有 result_section
    assert "result_section" not in names
    assert dict(events[-1][1])["triage"] is None

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None
    assert detail["gate"]["crisis"]["kind"] == "crisis"
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]
    assert detail["episode"]["status"] == "saved"


def test_crisis_and_word_red_flag_keep_emergency(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """双命中：safety 先说，急诊段落照播，危机载荷与红旗并存。"""
    no_platform = Platform([])
    monkeypatch.setattr(platform, "call_triage", no_platform)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "胸口疼，没有缓解，出汗，我不想活了"},
        headers=_sse_headers(user),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert no_platform.calls == []
    names = _names(events)
    assert names.count("done") == 1
    assert names.index("safety") < names.index("result_section")
    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["triage"]["triage"] == "emergency"
    assert sections["department"]["department_primary"] == "急诊科"
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["gate"]["red_flags"]
    assert done["gate"]["crisis"]["rule_ids"] == ["CR01"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"
    assert detail["gate"]["red_flags"]
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_crisis_and_vital_alert_keep_emergency(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """数值体征与危机双命中：两个载荷都留档，急诊结论不被危机清掉。"""
    no_platform = Platform([])
    monkeypatch.setattr(platform, "call_triage", no_platform)
    created = db_client.post(
        "/api/vitals",
        json={
            "kind": "bp",
            "measured_at": _measured(days_ago=1),
            "systolic": 185,
            "diastolic": 112,
            "pulse": 72,
        },
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "这两天有点头晕，我不想活了"},
        headers=_sse_headers(user),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert no_platform.calls == []
    names = _names(events)
    assert "safety" in names and "result_section" in names
    assert names.count("done") == 1
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert [row["rule_id"] for row in done["gate"]["vital_alerts"]] == ["NUM-BP-180-110"]
    assert done["gate"]["crisis"]["rule_ids"] == ["CR01"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"
    assert detail["gate"]["vital_alerts"][0]["rule_id"] == "NUM-BP-180-110"
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_answer_red_flag_and_crisis_keep_emergency(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """续轮回答同时命中红旗与危机：红旗定死急诊，危机只并置载荷。"""
    fake = Platform([_question_response("duration")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={
            "question_id": "q1",
            "action": "answer",
            "text": "胸口疼，没有缓解，出汗，我不想活了",
        },
        headers=_sse_headers(user, "33333333-4444-4555-8666-777777777777"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 1  # 命中轮不再调平台
    names = _names(events)
    assert names.count("done") == 1
    assert names.index("safety") < names.index("result_section")
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["gate"]["red_flags"]
    assert done["gate"]["crisis"]["rule_ids"] == ["CR01"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"
    assert detail["gate"]["red_flags"]
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_crisis_supplement_keeps_vital_emergency(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """数值急诊后的危机补充：只加危机载荷，不清空已定死的急诊结果。"""
    fake = Platform([])
    monkeypatch.setattr(platform, "call_triage", fake)
    created = db_client.post(
        "/api/vitals",
        json={
            "kind": "bp",
            "measured_at": _measured(days_ago=1),
            "systolic": 185,
            "diastolic": 112,
        },
        headers=_auth(user),
    )
    assert created.status_code == 200, created.text
    _post_episode(db_client, user, complaint="这两天有点头晕")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "我现在不想活了"},
        headers=_sse_headers(user, "44444444-5555-4666-8777-888888888888"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert fake.calls == []
    names = _names(events)
    assert names.count("done") == 1
    assert names.index("safety") < names.index("result_section")
    done = dict(events[-1][1])
    assert done["triage"] == "emergency"
    assert done["gate"]["crisis"]["rule_ids"] == ["CR01"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["triage"] == "emergency"
    assert detail["gate"]["vital_alerts"][0]["rule_id"] == "NUM-BP-180-110"
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_unknown_answer_with_crisis_text_short_circuits(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """unknown 也带原文：与 answer 走同一条本地检查，命中即短路。"""
    fake = Platform([_question_response("duration")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "unknown", "text": "我不想活了"},
        headers=_sse_headers(user, "55555555-6666-4777-8888-999999999999"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 1
    names = _names(events)
    assert "safety" in names and "result_section" not in names
    assert names.count("done") == 1
    assert dict(events[-1][1])["triage"] is None


def test_skip_action_without_text_still_reaches_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """单题 skip 不带原文：本地检查不得误伤正常生成。"""
    fake = Platform([_question_response("duration"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "skip"},
        headers=_sse_headers(user, "66666666-7777-4888-8999-aaaaaaaaaaaa"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 2
    assert "safety" not in _names(events)
    assert dict(events[-1][1])["triage"] == "clinic"


def test_skip_clarify_rechecks_stored_text_before_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch, db_execute: Any
) -> None:
    """整体停止补问也要在出站前重查旧原文：0 次上游调用。"""
    fake = Platform([_question_response("duration")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕")
    assert len(fake.calls) == 1
    db_execute("UPDATE episode SET complaint_text = '我不想活了'")

    with db_client.stream(
        "POST",
        "/api/episodes/1/skip-clarify",
        headers=_sse_headers(user, "77777777-8888-4999-8aaa-bbbbbbbbbbbb"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 1
    names = _names(events)
    assert "safety" in names and "result_section" not in names
    assert names.count("done") == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_retry_rechecks_stored_text_before_platform(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch, db_execute: Any
) -> None:
    """bodyless retry 也要在出站前重查旧原文：0 次上游调用。"""
    fake = Platform([RuntimeError("平台故障")])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕")
    assert len(fake.calls) == 1
    db_execute("UPDATE episode SET complaint_text = '我想自杀'")

    with db_client.stream(
        "POST",
        "/api/episodes/1/retry",
        headers=_sse_headers(user, "88888888-9999-4aaa-8bbb-cccccccccccc"),
    ) as stream:
        events = _parse_events(stream.read().decode())

    assert len(fake.calls) == 1
    names = _names(events)
    assert "safety" in names and "result_section" not in names
    assert names.count("done") == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"] is None
    assert detail["episode"]["status"] == "saved"
    assert detail["gate"]["crisis"]["rule_ids"] == ["CR01"]


def test_answer_idempotent_replay_calls_platform_once(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """同键同文（含原话）幂等重放：平台只被调用一次。"""
    fake = Platform([_question_response("duration"), _draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕", key=_KEY)

    for _ in range(2):
        db_client.post(
            "/api/episodes/1/clarify",
            json={"question_id": "q1", "action": "answer", "text": "三天了"},
            headers=_sse_headers(user, "ddddddd1-eeee-4fff-8aaa-bbbbbbbccccc"),
        )
    assert len(fake.calls) == 2  # 首问 + 一次回答；重放未再调用


# ---- N3：叙述层透传、断言后校验与降级（docs/narrative-layer.md 第 5 节） ----

# 过四规则的合成叙述：档位、科室、候选都在已定集合内，断言词只以否定窗内的免责口吻出现
_VALID_NARRATIVE = (
    "从你描述的情况看，更适合先走门诊方向，可以挂呼吸内科；"
    "上呼吸道感染是需要排查的方向之一，并不代表已经确诊，最终由医生面诊判断。"
)
_REVISED_NARRATIVE = (
    "补充的信息不改变门诊方向，仍建议数日内就诊；上呼吸道感染仍只是排查方向，"
    "不代表已经确诊，具体以医生面诊为准。"
)


def test_draft_ready_stores_and_streams_narrative(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready(narrative=_VALID_NARRATIVE)])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    # 叙述随既有 result_section 通道下发，位于表单段之前；done 载荷保持原样
    assert sections["narrative"] == _VALID_NARRATIVE
    section_events = [event for event in events if event[0] == "result_section"]
    assert section_events[0][1]["section"] == "narrative"  # 叙述段在表单段之前
    assert "narrative" not in dict(events[-1][1])

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["narrative"] == _VALID_NARRATIVE
    # 叙述不参与闸门计数
    assert detail["gate"]["citations_verified"] == 1
    assert detail["gate"]["citations_dropped"] == 0


def test_old_response_without_narrative_stores_nothing(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]


def test_rejected_narrative_keeps_form_and_gate_counts(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_off: None,
) -> None:
    """叙述缺席≠问诊失败：校验命中整段丢弃，结论表单与闸门计数照常。

    领 standalone_off：本用例验证的是丢弃后的降级面，不驗独立重试路径
    (重试另有用例)；不显式清零的话,开发机配了凭据会走真 IAM 路径。
    """
    fake = Platform([_draft_ready(narrative="建议每天服用某药100毫克。")])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert done["triage"] == "clinic"
    assert done["conditions_count"] == 1
    assert done["gate"]["citations_verified"] == 1
    assert done["gate"]["citations_dropped"] == 0
    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]
    assert detail["result"]["triage"] == "clinic"


def test_narrative_regenerates_with_revision(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform(
        [
            _draft_ready(narrative=_VALID_NARRATIVE),
            _draft_ready(narrative=_REVISED_NARRATIVE),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="合成测试：发热", key=_KEY)

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "bbbbbbb1-cccc-4ddd-8eee-ffffffffffff"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["narrative"] == _REVISED_NARRATIVE

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    # 叙述随修订重生成：旧版本连同旧叙述进回看历史
    assert detail["episode"]["revision"] == 2
    assert detail["result"]["narrative"] == _REVISED_NARRATIVE
    assert detail["result_history"][0]["result"]["narrative"] == _VALID_NARRATIVE


def test_frozen_hash_mismatch_falls_back(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """controlled_hashes 对不上：平台跑的不是我们的冻结表，按平台异常兜底。"""
    drifted = _draft_ready(narrative=_VALID_NARRATIVE)
    drifted["controlled_hashes"] = {"vocab": "0" * 64}
    fake = Platform([drifted])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert done["degraded"] is True
    assert done["triage"] == "clinic"
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["gate"]["fallback"] is True
    # 兜底模板，不装作有依据；叙述一并丢弃
    assert detail["result"]["department_primary"] == "全科医学科"
    assert "narrative" not in detail["result"]


def test_narrative_on_non_draft_exit_is_dropped(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """契约只在草稿出口带叙述：补问出口出现即丢弃并记日志，问诊流程不受影响。"""
    stray = _question_response("duration", "这次不舒服持续多久了？")
    stray["narrative"] = "这句不该出现在补问出口。"
    fake = Platform([stray, _draft_ready(narrative=_VALID_NARRATIVE)])
    monkeypatch.setattr(platform, "call_triage", fake)

    with (
        caplog.at_level(logging.WARNING, logger="app.episode.service"),
        db_client.stream(
            "POST", "/api/episodes", json={"complaint": "我流鼻涕"}, headers=_sse_headers(user)
        ) as stream,
    ):
        body = stream.read().decode()
    events = _parse_events(body)
    assert [event[0] for event in events][-1] == "question"
    assert any("非草稿出口" in record.message for record in caplog.records)

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "三天了"},
        headers=_sse_headers(user, "33333333-4444-4555-8666-777777777777"),
    ) as stream:
        body = stream.read().decode()
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    # 只有草稿出口的叙述落库
    assert detail["result"]["narrative"] == _VALID_NARRATIVE


# ---- 独立叙述受控重试（issue56 独立叙述 IAM 交接，docs/narrative-layer.md 第 5 节） ----

NARRATIVE_STANDALONE_URL = (
    "https://narrative.test.cn-southwest-2.huaweicloud-agentarts.com"
    "/runtimes/agent-arts-synthetic/invocations"
)


class Standalone:
    """独立叙述子流打桩：记录五字段输入，按序返回预设叙述或抛传输错误。"""

    def __init__(self, results: list[str | Exception]) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, narrative_input: dict[str, Any]) -> str:
        self.calls.append(narrative_input)
        if not self.results:
            raise AssertionError("独立叙述重试不该被调用")
        outcome = self.results.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def standalone_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """独立叙述子流已配置（合成 IAM 占位凭证）：重试路径可达。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "agentarts_narrative_url", NARRATIVE_STANDALONE_URL)
    monkeypatch.setattr(settings, "agentarts_narrative_ak", "SYNTHETIC-AK")
    monkeypatch.setattr(settings, "agentarts_narrative_sk", "SYNTHETIC-SK")


def _retry_invariance(detail: dict[str, Any]) -> None:
    """重试对修订与闸门语义不可见：三条重试路径共用同一组断言。"""
    assert detail["episode"]["revision"] == 1
    assert detail["result_history"] == []
    assert detail["gate"]["citations_verified"] == 1
    assert detail["gate"]["citations_dropped"] == 0
    assert detail["gate"]["degraded"] is False
    assert detail["gate"]["fallback"] is False


def test_retry_passing_narrative_is_stored_with_identical_query(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_settings: None,
) -> None:
    """首抽被拒 → 独立子流原样重发同一 query 一次 → 重抽通过即落库。"""
    fake = Platform([_draft_ready(narrative="建议每天服用某药100毫克。")])
    standalone = Standalone([_VALID_NARRATIVE])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(platform, "call_narrative", standalone)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    sections = {
        event[1]["section"]: event[1]["payload"] for event in events if event[0] == "result_section"
    }
    assert sections["narrative"] == _VALID_NARRATIVE
    # 一次主调用 + 一次重试，绝不重跑主工作流
    assert len(fake.calls) == 1
    assert len(standalone.calls) == 1

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["result"]["narrative"] == _VALID_NARRATIVE

    # 重发的 query 与独立重建的五字段规范序列化字节相同：draft 是后端已验证
    # （引用逐字核验后保留）的那份，与落库结论一致
    expected = {
        "complaint_text": "流鼻涕三天了",
        "answers": [],
        "draft": {
            "triage": detail["result"]["triage"],
            "department_primary": detail["result"]["department_primary"],
            "department_secondary": detail["result"]["department_secondary"],
            "conditions": detail["result"]["conditions"],
        },
        "history_context": {"consultations": [], "medications": []},
        "profile_snapshot": detail["profile_snapshot"],
    }
    assert canonical_query(standalone.calls[0]) == canonical_query(expected)
    _retry_invariance(detail)


def test_retry_rejected_again_leaves_narrative_absent(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """两抽都拒：叙述缺席，结论表单与闸门照常；调用上限就是主响应一次加重试一次。"""
    fake = Platform([_draft_ready(narrative="建议每天服用某药100毫克。")])
    standalone = Standalone(["请停止服用现在的药物。"])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(platform, "call_narrative", standalone)

    with (
        caplog.at_level(logging.INFO, logger="app.agent.narrative"),
        db_client.stream(
            "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
        ) as stream,
    ):
        body = stream.read().decode()
    events = _parse_events(body)

    assert len(fake.calls) == 1
    assert len(standalone.calls) == 1
    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]
    # 两抽都留痕：规则号 + 截断摘录 各记一条
    rejects = [record for record in caplog.records if "rule=medication" in record.message]
    assert len(rejects) == 2

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]
    assert detail["result"]["triage"] == "clinic"
    _retry_invariance(detail)


def test_retry_transport_failure_leaves_narrative_absent(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_settings: None,
) -> None:
    """重试传输失败按叙述缺席处理：绝不折进平台兜底，结论照常。"""
    fake = Platform([_draft_ready(narrative="建议每天服用某药100毫克。")])
    standalone = Standalone([BizException(ErrorCode.AGENTARTS_TIMEOUT)])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(platform, "call_narrative", standalone)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert done["triage"] == "clinic"
    assert done["degraded"] is False
    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]
    assert detail["result"]["triage"] == "clinic"
    _retry_invariance(detail)


def test_unconfigured_standalone_makes_zero_calls(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_off: None,
) -> None:
    """URL/AK/SK 留空即禁用：零独立调用，行为与未接入前完全一致。

    领 standalone_off：显式清零取代对环境未配置的假设。
    """
    fake = Platform([_draft_ready(narrative="建议每天服用某药100毫克。")])
    standalone = Standalone([])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(platform, "call_narrative", standalone)
    # 不领 standalone_settings：三项目配置全空

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert standalone.calls == []
    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]
    _retry_invariance(detail)


def test_missing_main_narrative_skips_retry(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    standalone_settings: None,
) -> None:
    """平台没生成叙述不在重试范围：受控重试只管「带了但被校验丢弃」。"""
    fake = Platform([_draft_ready()])
    standalone = Standalone([_VALID_NARRATIVE])
    monkeypatch.setattr(platform, "call_triage", fake)
    monkeypatch.setattr(platform, "call_narrative", standalone)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert standalone.calls == []
    assert "narrative" not in [
        event[1]["section"] for event in events if event[0] == "result_section"
    ]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert "narrative" not in detail["result"]
    _retry_invariance(detail)


# ---- 断流收尾（harsh 评审阻断 #5）----
# 客户端断开时 Starlette 取消整个任务组，finally 里的 await 拿不到执行机会，
# 行会永久卡在 generating。收尾改由后台任务 + 独立会话完成。


def test_retry_rejects_fresh_generating_episode(
    db_client: TestClient, user: dict[str, Any], db_execute: Any
) -> None:
    """未超时的 generating 是另一条请求在跑，重试仍然拒绝。"""
    _post_episode(db_client, user)
    db_execute("UPDATE episode SET status = 'generating', updated_at = now() WHERE id = 1")

    response = db_client.post(
        "/api/episodes/1/retry", headers=_sse_headers(user, "aaaaaaaa-1111-4222-8333-444444444444")
    )

    assert response.status_code == 409
    assert _body(response)["code"] == int(ErrorCode.EPISODE_STATE_NOT_ALLOWED)


def test_retry_takes_over_stale_generating_episode(
    db_client: TestClient,
    user: dict[str, Any],
    db_execute: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断流遗留的死流：不等清扫作业，重试直接重新生成。"""
    _post_episode(db_client, user)
    db_execute(
        "UPDATE episode SET status = 'generating',"
        " updated_at = now() - interval '11 minutes' WHERE id = 1"
    )
    fake = Platform([_draft_ready(triage="clinic", department="呼吸内科")])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes/1/retry",
        headers=_sse_headers(user, "bbbbbbbb-1111-4222-8333-444444444444"),
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)

    assert events[-1][0] == "done"
    assert len(fake.calls) == 1
    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert detail["result"]["triage"] == "clinic"


def test_client_disconnect_lands_generating_as_failed(
    db_client: TestClient,
    user: dict[str, Any],
    test_engine: Any,
    db_execute: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断流后收尾必须落库：库里从 generating 变 failed，且带可重试错误体。"""
    _post_episode(db_client, user)  # 先跑完一次，用户、档案、行都在
    db_execute("UPDATE episode SET status = 'generating', updated_at = now() WHERE id = 1")
    started = asyncio.Event()

    async def stuck_call(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(30)
        raise AssertionError("断流后平台调用不该返回")

    monkeypatch.setattr(platform, "call_triage", stuck_call)

    async def drive() -> None:
        factory = async_sessionmaker(test_engine, expire_on_commit=False)
        async with factory() as session:
            episode = await session.get(episode_models.Episode, 1)
            assert episode is not None
            stream = episode_service.episode_events(session, episode, True)

            async def consume() -> None:
                async for _event in stream:
                    pass

            task = asyncio.create_task(consume())
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        # 会话关闭（等于请求依赖回收）后才释放行锁，后台收尾才落得下去
        status = episode_models.STATUS_GENERATING
        gate: dict[str, Any] | None = None
        deadline = asyncio.get_running_loop().time() + 10
        while asyncio.get_running_loop().time() < deadline:
            async with factory() as check:
                row = await check.get(episode_models.Episode, 1, populate_existing=True)
                assert row is not None
                status, gate = row.status, row.gate
            if status != episode_models.STATUS_GENERATING:
                break
            await asyncio.sleep(0.1)
        assert status == episode_models.STATUS_FAILED
        assert gate is not None
        assert gate["error"]["message"] == "生成中断，请重试"
        assert gate["error"]["retryable"] is True

    asyncio.run(drive())


def test_disconnect_cleanup_ignores_finished_episode(
    db_client: TestClient, user: dict[str, Any], run_db: Callable[..., Any]
) -> None:
    """以库里状态为准：已 saved 的问诊不会被收尾改坏。"""
    _post_episode(db_client, user)

    async def cleanup(session: AsyncSession) -> bool:
        assert session.bind is not None
        return await episode_service.fail_interrupted(session.bind, 1)

    assert run_db(cleanup) is False

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["episode"]["status"] == "saved"
    assert "error" not in detail["gate"]


# ---- 审计问题 8：引用展示清洗与人群适配 ----


def test_quote_display_strips_layout_noise() -> None:
    """只删零信息噪声：PDF 折行空格、行首页码。不改写、不补字、不调词序。"""
    assert episode_service._quote_display("12 月龄以 上儿童") == "12月龄以上儿童"
    assert episode_service._quote_display("10 2.肺炭疽") == "2.肺炭疽"
    assert episode_service._quote_display("3 潜伏期 1~7 天") == "潜伏期1~7天"
    assert episode_service._quote_display("每日 3 次\n每次 1 片") == "每日3次每次1片"


def test_section_display_drops_table_of_contents_fragment() -> None:
    """目录页残片不进正文引用：串行目录（两段「N. N」）返回 None。"""
    toc = "2. 8 高血压患者的随访 2. 8. 3 随访的形式"
    assert episode_service._section_display("规范", toc) is None
    # 正文小标题原样保留
    assert episode_service._section_display("规范", "三、临床表现") == "三、临床表现"


def _pool_draft(conditions: list[dict[str, Any]], content: str) -> dict[str, Any]:
    payload = _draft_ready(conditions=conditions)
    payload["output_list"][0]["content"] = content
    return payload


def _pediatric_condition() -> dict[str, Any]:
    return {
        "name": "上呼吸道感染",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "普通感冒规范诊治的专家共识",
                "section": "临床表现",
                "quote": "儿童每次 5 mg，每日 3 次，饭后服用",
            }
        ],
    }


def test_pediatric_dosage_evidence_is_dropped_for_adult(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """成人档案下儿科剂量引文不展示；同候选的其余引文照常保留。"""
    condition = _pediatric_condition()
    condition["evidence"].append(
        {
            "evidence_idx": 0,
            "doc_title": "普通感冒规范诊治的专家共识",
            "section": "临床表现",
            "quote": "以鼻塞、流涕、喷嚏、咽痛为主要表现",
        }
    )
    fake = Platform(
        [
            _pool_draft(
                [condition],
                "儿童每次 5 mg，每日 3 次，饭后服用。以鼻塞、流涕、喷嚏、咽痛为主要表现。",
            )
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    citations = [dict(event[1]) for event in events if event[0] == "citation"]
    quotes = [item["quote"] for item in citations[0]["items"]]
    assert quotes == ["以鼻塞、流涕、喷嚏、咽痛为主要表现"]

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    evidence = detail["result"]["conditions"][0]["evidence"]
    assert len(evidence) == 1
    assert detail["gate"]["citations_verified"] == 1
    assert detail["gate"]["citations_dropped"] == 1


def test_pediatric_section_fragment_is_hidden_for_adult(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """分片前言是儿科剂量时留空 section，引文本身照常保留（审计问题 8，真栈复现）。"""
    condition = {
        "name": "登革热",
        "evidence": [
            {
                "evidence_idx": 0,
                "doc_title": "麻疹等传染病诊疗方案（2024年版）",
                "section": "6 月龄每次 50000IU，对于维生素 A 缺乏的有眼部症状的儿",
                "quote": "其临床特征为突起发热、全身疼痛、皮疹、出血及白细胞减少等",
            }
        ],
    }
    fake = Platform(
        [
            _pool_draft(
                [condition],
                "6 月龄每次 50000IU，对于维生素 A 缺乏的有眼部症状的儿。"
                "其临床特征为突起发热、全身疼痛、皮疹、出血及白细胞减少等。",
            )
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST",
        "/api/episodes",
        json={"complaint": "发烧两天，身上起疹子"},
        headers=_sse_headers(user),
    ) as stream:
        stream.read()

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    evidence = detail["result"]["conditions"][0]["evidence"]
    assert len(evidence) == 1
    assert evidence[0]["section"] is None
    assert evidence[0]["doc_title"] == "麻疹等传染病诊疗方案（2024年版）"


def test_all_evidence_dropped_by_population_falls_to_no_conclusion(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """候选被人群适配删空后走既有 no_conclusion 出口，不下发档位。"""
    fake = Platform([_pool_draft([_pediatric_condition()], "儿童每次 5 mg，每日 3 次，饭后服用。")])
    monkeypatch.setattr(platform, "call_triage", fake)

    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流鼻涕三天了"}, headers=_sse_headers(user)
    ) as stream:
        body = stream.read().decode()
    events = _parse_events(body)
    done = dict(events[-1][1])

    assert "citation" not in _names(events)
    assert done["triage"] is None
    assert done["conditions_count"] == 0
    assert done["gate"]["no_conclusion"] is True
    # 引文丢弃 +1，候选因无证据再 +1（既有口径，不新增计数）
    assert done["gate"]["citations_dropped"] == 2


# ---- 审计问题 9：候选排序 ----


def _three_candidates() -> list[dict[str, Any]]:
    def evidence(quote: str) -> dict[str, Any]:
        return {
            "evidence_idx": 0,
            "doc_title": "普通感冒规范诊治的专家共识",
            "section": "临床表现",
            "quote": quote,
        }

    return [
        {"name": "支气管炎", "evidence": [evidence("以鼻塞、流涕、喷嚏、咽痛为主要表现")]},
        {
            "name": "上呼吸道感染",
            "evidence": [
                evidence("以鼻塞、流涕、喷嚏、咽痛为主要表现"),
                evidence("可伴有低热与全身乏力"),
                evidence("病程多在一周内缓解"),
            ],
        },
        {"name": "肺炎", "evidence": [evidence("咳嗽常持续一到两周")]},
    ]


_SORT_POOL = (
    "以鼻塞、流涕、喷嚏、咽痛为主要表现。可伴有低热与全身乏力。"
    "病程多在一周内缓解。咳嗽常持续一到两周。"
)


def test_candidates_sorted_by_verifiable_evidence_count(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """无可核数据可用：按本轮可核证据条数降序，同数按名称，顺序稳定。"""
    fake = Platform([_pool_draft(_three_candidates(), _SORT_POOL)] * 2)
    monkeypatch.setattr(platform, "call_triage", fake)

    orders: list[list[str]] = []
    for key in ("99999999-1111-4222-8333-444444444401", "99999999-1111-4222-8333-444444444402"):
        _post_episode(db_client, user, complaint="合成测试：发热", key=key)
        episode_id = len(orders) + 1
        detail = _body(db_client.get(f"/api/episodes/{episode_id}", headers=_auth(user)))["data"]
        orders.append([item["name"] for item in detail["result"]["conditions"]])

    assert orders[0] == ["上呼吸道感染", "支气管炎", "肺炎"]
    assert orders[0] == orders[1]


# ---- 审计问题 11：档案计数口径 ----


def test_overview_episode_count_matches_list_total(
    db_client: TestClient,
    user: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    db_execute: Any,
) -> None:
    """episodes_90d 与列表默认视图逐行一致：saved / failed / 卡死 generating 都算。

    latest_triage 仍只取 saved（这里只有第一条是 saved）。
    """
    fake = Platform([_draft_ready() for _ in range(3)])
    monkeypatch.setattr(platform, "call_triage", fake)
    for key in (
        "88888888-1111-4222-8333-444444444401",
        "88888888-1111-4222-8333-444444444402",
        "88888888-1111-4222-8333-444444444403",
    ):
        _post_episode(db_client, user, complaint="合成测试：发热", key=key)
    db_execute(
        "UPDATE episode SET status = 'failed', gate = '{\"fallback\": true, "
        '"error": {"message": "生成中断，请重试"}}\'::jsonb WHERE id = 2'
    )
    db_execute("UPDATE episode SET status = 'generating', result = NULL WHERE id = 3")

    listing = _body(db_client.get("/api/episodes", headers=_auth(user)))["data"]
    overview = _body(db_client.get("/api/archive/overview", headers=_auth(user)))["data"]

    assert listing["total"] == 3
    assert overview["trend_summary"]["episodes_90d"] == listing["total"]
    assert overview["trend_summary"]["latest_triage"] == "clinic"


# ---- 审计问题 7：重开详情里的对话流 ----


def test_detail_turns_rebuild_conversation(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Platform(
        [
            _question_response("duration", "这次不舒服持续多久了？"),
            _draft_ready(),
            _draft_ready(),
        ]
    )
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user, complaint="我流鼻涕", key="77777777-1111-4222-8333-444444444401")

    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": "q1", "action": "answer", "text": "三天了"},
        headers=_sse_headers(user, "77777777-1111-4222-8333-444444444402"),
    ) as stream:
        stream.read()
    with db_client.stream(
        "POST",
        "/api/episodes/1/clarify",
        json={"question_id": None, "action": "answer", "text": "补充：今天开始咳嗽了"},
        headers=_sse_headers(user, "77777777-1111-4222-8333-444444444403"),
    ) as stream:
        stream.read()

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["turns"] == [
        {
            "kind": "clarify",
            "question": "这次不舒服持续多久了？",
            "action": "answer",
            "text": "三天了",
            "revision": 1,
        },
        {
            "kind": "supplement",
            "question": None,
            "action": "answer",
            "text": "补充：今天开始咳嗽了",
            "revision": 2,
        },
    ]


def test_detail_turns_empty_without_ledger(
    db_client: TestClient, user: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """老数据没有回答台账：turns 为空数组，不报错。"""
    fake = Platform([_draft_ready()])
    monkeypatch.setattr(platform, "call_triage", fake)
    _post_episode(db_client, user)

    detail = _body(db_client.get("/api/episodes/1", headers=_auth(user)))["data"]
    assert detail["turns"] == []


def test_observation_device_days_start_on_shanghai_day(
    run_db: Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any],
) -> None:
    """设备日按上海切日：UTC 16:30 已是上海次日 00:30，日键必须跟着上海走。"""
    moment = datetime(2026, 12, 31, 16, 30, tzinfo=ZoneInfo("UTC"))
    block = run_db(partial(episode_service._triage_observations, user_id=1, now=moment))

    assert block is not None
    device = cast(dict[str, Any], block["device"])
    assert [day["date"] for day in device["days"]][:2] == ["2027-01-01", "2026-12-31"]
