"""提醒域测试：按日列表、响应动作、随访八条规则与第二层、定时任务幂等。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import narrative_client
from app.common.clock import SHANGHAI, now_shanghai
from app.core.config import get_settings
from app.episode import platform as episode_platform
from app.episode.models import Episode
from app.reminder import models as reminder_models
from app.reminder import platform, service
from app.scheduler import (
    fail_stale_generating,
    generate_medication_reminders,
    purge_expired_episodes,
)

if TYPE_CHECKING:
    RunDb = Callable[[Callable[[AsyncSession], Awaitable[object]]], object]


def _body(response: Response) -> dict[str, Any]:
    payload: dict[str, Any] = response.json()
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


def _auth(data: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {data['tokens']['access_token']}"}


def _draft_ready(triage: str, department: str) -> dict[str, Any]:
    return {
        "status": "draft_ready",
        "draft": {
            "triage": triage,
            "department_primary": department,
            "department_secondary": None,
            "conditions": [],
        },
        "output_list": [],
    }


@pytest.fixture
def user(db_client: TestClient) -> dict[str, Any]:
    data = _register(db_client, "13800000001")
    response = db_client.put(
        "/api/profile",
        json={"birth_date": "1990-06-12", "sex": "female"},
        headers=_auth(data),
    )
    assert response.status_code == 200
    return data


def _create_episode(
    db_client: TestClient,
    data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    triage: str,
) -> None:
    async def fake_call(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        return _draft_ready(triage, "呼吸内科")

    monkeypatch.setattr(episode_platform, "call_triage", fake_call)
    headers = {
        **_auth(data),
        "Idempotency-Key": "1f2e3d4c-5b6a-4978-8a79-0123456789ab",
    }
    with db_client.stream(
        "POST", "/api/episodes", json={"complaint": "流涕三天了"}, headers=headers
    ) as stream:
        stream.read()


def _episode_reminder_id(run_db: RunDb) -> int:
    """生成完成即自动建提醒（issue #24）：直接查库取第一条 episode 提醒。"""

    async def query(session: AsyncSession) -> int:
        row: int | None = await session.scalar(select(reminder_models.Reminder.id).limit(1))
        assert row is not None
        return row

    return cast(int, run_db(query))


def _episode_id_for_reminder(run_db: RunDb, reminder_id: int) -> int:
    async def query(session: AsyncSession) -> int:
        row = await session.scalar(
            select(reminder_models.Reminder.episode_id).where(
                reminder_models.Reminder.id == reminder_id
            )
        )
        assert isinstance(row, int)
        return row

    return cast(int, run_db(query))


def _medication_reminder_row(user_id: int, due_at: datetime) -> reminder_models.Reminder:
    return reminder_models.Reminder(
        user_id=user_id,
        episode_id=None,
        kind=reminder_models.KIND_MEDICATION,
        status=reminder_models.STATUS_PENDING,
        due_at=due_at,
        title="氨氯地平 1 片",
        body="你录入的用法，请按医嘱或说明书使用。",
        snooze_count=0,
    )


def _today_at(hour: int) -> datetime:
    """项目时区当天的整点。按日列表以 Asia/Shanghai 切日，所以不能拿 now()+若干小时造 due_at。"""
    return datetime.combine(now_shanghai().date(), time(hour), tzinfo=SHANGHAI)


def _insert(run_db: RunDb, row: reminder_models.Reminder) -> int:
    async def operation(session: AsyncSession) -> int:
        session.add(row)
        await session.commit()
        return int(row.id)

    result = run_db(operation)
    return result if isinstance(result, int) else 0


def _recheck_day() -> str:
    """闭环问诊默认的复查日：创建日 + RECHECK_EARLIEST_DAYS。"""
    return (now_shanghai().date() + timedelta(days=service.RECHECK_EARLIEST_DAYS)).isoformat()


def _recheck_listing(db_client: TestClient, user: dict[str, Any], day: str) -> dict[str, Any]:
    response = db_client.get(f"/api/reminders?date={day}", headers=_auth(user))
    records: list[dict[str, Any]] = _body(response)["data"]["groups"]["recheck"]
    assert records, f"{day} 应有一条复查提醒"
    return records[0]


# ---- 按日列表 ----


def test_list_groups_by_day_and_kind(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
) -> None:
    today = now_shanghai().date()
    due = _today_at(8)
    row = _medication_reminder_row(1, due)
    reminder_id = _insert(run_db, row)

    response = db_client.get(f"/api/reminders?date={today.isoformat()}", headers=_auth(user))
    data = _body(response)["data"]

    assert data["pending_count"] == 1
    assert data["groups"]["medication"][0]["id"] == reminder_id
    assert data["groups"]["medication"][0]["title"] == "氨氯地平 1 片"

    other_day = db_client.get(
        f"/api/reminders?date={(today + timedelta(days=1)).isoformat()}",
        headers=_auth(user),
    )
    assert _body(other_day)["data"]["pending_count"] == 0

    bad_date = db_client.get("/api/reminders?date=not-a-date", headers=_auth(user))
    assert bad_date.status_code == 400


def test_list_recheck_carries_source_excerpt(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复查提醒带来源问诊主诉摘要，口径同档案列表的 complaint_excerpt。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)

    record = _recheck_listing(db_client, user, _recheck_day())

    assert record["id"] == reminder_id
    assert record["source_excerpt"] == "流涕三天了"
    assert record["source_episode_id"] == _episode_id_for_reminder(run_db, reminder_id)


def test_recheck_due_uses_shanghai_day_for_late_utc_creation(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    """UTC 晚间创建（上海次日凌晨）时复查日按上海日 +3，且能按该日列出。

    created_at 是 TIMESTAMPTZ，asyncpg 读出来是 UTC；直接取 UTC 日会早一天。
    """
    created_at = datetime(2026, 1, 1, 16, 30, tzinfo=UTC)  # 上海 2026-01-02 00:30
    due_at = service._recheck_due(created_at, None)
    assert due_at.date() == date(2026, 1, 5)
    reminder_id = _insert(
        run_db,
        reminder_models.Reminder(
            user_id=1,
            episode_id=None,
            kind=reminder_models.KIND_RECHECK,
            status=reminder_models.STATUS_PENDING,
            due_at=due_at,
            title="门诊就诊提醒",
            body="按问诊建议尽快就诊，带上问诊记录与正在服用的药物清单。",
        ),
    )

    record = _recheck_listing(db_client, user, "2026-01-05")
    assert record["id"] == reminder_id
    assert record["due_at"] == "2026-01-05 09:00:00"
    assert "source_excerpt" not in record
    assert "source_episode_id" not in record
    early = db_client.get("/api/reminders?date=2026-01-04", headers=_auth(user))
    assert _body(early)["data"]["groups"]["recheck"] == []


def test_list_medication_omits_source_excerpt(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    """用药提醒没有来源问诊，整个字段省略，不是给 null。"""
    reminder_id = _insert(run_db, _medication_reminder_row(1, _today_at(9)))

    response = db_client.get(
        f"/api/reminders?date={now_shanghai().date().isoformat()}", headers=_auth(user)
    )
    record = _body(response)["data"]["groups"]["medication"][0]

    assert record["id"] == reminder_id
    assert "source_excerpt" not in record
    assert "source_episode_id" not in record


def test_list_followup_carries_source_episode_id(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """随访完成前也能拿到原问诊 ID，供前端直接返回原上下文。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    recheck_id = _episode_reminder_id(run_db)
    episode_id = _episode_id_for_reminder(run_db, recheck_id)
    due = _today_at(10)
    reminder_id = _insert(run_db, _followup_reminder(1, episode_id, due_at=due))

    response = db_client.get(
        f"/api/reminders?date={now_shanghai().date().isoformat()}", headers=_auth(user)
    )
    record = _body(response)["data"]["groups"]["followup"][0]

    assert record["id"] == reminder_id
    assert record["source_excerpt"] == "流涕三天了"
    assert record["source_episode_id"] == episode_id


# ---- 用药与复查响应 ----


def test_medication_taken_and_snooze_limit(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    row = _medication_reminder_row(1, _today_at(9))
    reminder_id = _insert(run_db, row)

    taken = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "taken"}, headers=_auth(user)
    )
    assert _body(taken)["data"]["status"] == "done"

    # 已处理再响应 → 409 + 3004
    again = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "taken"}, headers=_auth(user)
    )
    assert again.status_code == 409
    assert _body(again)["code"] == 3004


def test_snooze_twice_then_rejected(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    row = _medication_reminder_row(1, _today_at(9))
    reminder_id = _insert(run_db, row)

    first = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "snooze"}, headers=_auth(user)
    )
    assert _body(first)["data"]["status"] == "pending"
    assert _body(first)["data"]["due_at"]

    second = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "snooze"}, headers=_auth(user)
    )
    assert _body(second)["data"]["status"] == "pending"

    third = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "snooze"}, headers=_auth(user)
    )
    assert third.status_code == 409
    assert _body(third)["code"] == 3004


def test_recheck_actions(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)

    planned = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "planned"}, headers=_auth(user)
    )
    assert _body(planned)["data"]["status"] == "pending"

    invalid = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "flying"}, headers=_auth(user)
    )
    assert invalid.status_code == 400

    visited = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "visited"}, headers=_auth(user)
    )
    assert _body(visited)["data"]["status"] == "done"


def test_recheck_planned_due_date_reschedules(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """planned 带日期：写当日 09:00（与建单口径一致），并出现在那一天列表里。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    target = (now_shanghai().date() + timedelta(days=30)).isoformat()

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={"action": "planned", "due_date": target},
        headers=_auth(user),
    )

    assert response.status_code == 200, response.text
    assert _body(response)["data"]["status"] == "pending"

    # 落库为当日 09:00：列表读到的 due_at 就是同一列
    moved = _recheck_listing(db_client, user, target)
    assert moved["id"] == reminder_id
    assert moved["due_at"] == f"{target} 09:00:00"


def test_recheck_planned_without_due_date_keeps_due_at(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧行为不变：planned 不带日期只保留待办，不动 due_at。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    day = _recheck_day()
    before = _recheck_listing(db_client, user, day)["due_at"]

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond", json={"action": "planned"}, headers=_auth(user)
    )

    assert response.status_code == 200, response.text
    assert _body(response)["data"]["status"] == "pending"
    assert _recheck_listing(db_client, user, day)["due_at"] == before


def test_recheck_due_date_out_of_range_rejected(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """过去、超一年、非真实日期都拒，且不落库。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    day = _recheck_day()
    before = _recheck_listing(db_client, user, day)["due_at"]
    today = now_shanghai().date()

    for due_date in (
        (today - timedelta(days=1)).isoformat(),
        (today + timedelta(days=366)).isoformat(),
        "2026-02-30",
        "下周一",
    ):
        response = db_client.post(
            f"/api/reminders/{reminder_id}/respond",
            json={"action": "planned", "due_date": due_date},
            headers=_auth(user),
        )
        assert response.status_code == 400, due_date
        assert _body(response)["code"] == 400

    assert _recheck_listing(db_client, user, day)["due_at"] == before


def test_recheck_due_date_blank_rejected(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空串和纯空白是客户端 bug，不能当没传：要 400，且不改期。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    day = _recheck_day()
    before = _recheck_listing(db_client, user, day)["due_at"]

    for due_date in ("", "   "):
        response = db_client.post(
            f"/api/reminders/{reminder_id}/respond",
            json={"action": "planned", "due_date": due_date},
            headers=_auth(user),
        )
        assert response.status_code == 400, due_date
        assert _body(response)["code"] == 400

    assert _recheck_listing(db_client, user, day)["due_at"] == before


def test_recheck_due_date_only_for_planned(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """visited / improved 不接受改期，提醒保持待处理。"""
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    due_date = _recheck_day()
    target = (now_shanghai().date() + timedelta(days=7)).isoformat()

    for action in ("visited", "improved"):
        response = db_client.post(
            f"/api/reminders/{reminder_id}/respond",
            json={"action": action, "due_date": target},
            headers=_auth(user),
        )
        assert response.status_code == 400, action
        assert _body(response)["code"] == 400

    assert _recheck_listing(db_client, user, due_date)["status"] == "pending"


def test_recheck_reschedule_ownership(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = _register(db_client, "13800000002")
    _create_episode(db_client, user, monkeypatch, "clinic")
    reminder_id = _episode_reminder_id(run_db)
    target = (now_shanghai().date() + timedelta(days=30)).isoformat()

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={"action": "planned", "due_date": target},
        headers=_auth(other),
    )

    assert response.status_code == 404
    assert _body(response)["code"] == 3004


def test_reminder_ownership(db_client: TestClient, user: dict[str, Any], run_db: RunDb) -> None:
    other = _register(db_client, "13800000002")
    row = _medication_reminder_row(1, _today_at(9))
    reminder_id = _insert(run_db, row)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={"action": "taken"},
        headers=_auth(other),
    )

    assert response.status_code == 404
    assert _body(response)["code"] == 3004


# ---- 随访第一层：八条规则 ----


def test_followup_body_overdue_reads_due_copy(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    """时态文案：due_at 已过读取为「到时间了」，库存 body 不决定展示。"""
    overdue = now_shanghai() - timedelta(hours=1)
    row = _followup_reminder(1, None, due_at=overdue)
    row.body = "旧文案：到时间了，请复评这次不适"
    reminder_id = _insert(run_db, row)

    listing = db_client.get(
        f"/api/reminders?date={overdue.date().isoformat()}", headers=_auth(user)
    )
    record = _body(listing)["data"]["groups"]["followup"][0]

    assert record["id"] == reminder_id
    assert record["body"] == service.FOLLOWUP_BODY_DUE


def test_followup_body_upcoming_reads_due_date(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    """时态文案：未到期读取为「将于 … 到期」，日期为项目时区约定 yyyy-MM-dd。"""
    upcoming = now_shanghai() + timedelta(hours=48)
    row = _followup_reminder(1, None, due_at=upcoming)
    reminder_id = _insert(run_db, row)

    listing = db_client.get(
        f"/api/reminders?date={upcoming.date().isoformat()}", headers=_auth(user)
    )
    record = _body(listing)["data"]["groups"]["followup"][0]

    assert record["id"] == reminder_id
    assert record["body"] == service.FOLLOWUP_BODY_UPCOMING.format(
        due_date=upcoming.astimezone(SHANGHAI).strftime("%Y-%m-%d")
    )
    assert "将于" in str(record["body"])


def test_followup_body_boundary_due_at_equals_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """时态判定口径：due_at 恰好等于当前时刻视为已到期（含边界）。"""
    moment = now_shanghai()
    row = reminder_models.Reminder(
        user_id=1,
        episode_id=None,
        kind=reminder_models.KIND_FOLLOWUP,
        status=reminder_models.STATUS_PENDING,
        due_at=moment,
        title="上次不适的复评提醒",
        body=None,
        snooze_count=0,
    )
    monkeypatch.setattr(service, "now_shanghai", lambda: moment)

    assert service._followup_body(row.due_at) == service.FOLLOWUP_BODY_DUE

    row.due_at = moment + timedelta(seconds=1)
    assert service._followup_body(row.due_at) == service.FOLLOWUP_BODY_UPCOMING.format(
        due_date=row.due_at.strftime("%Y-%m-%d")
    )


def test_followup_title_uses_complaint_excerpt() -> None:
    """随访标题与档案同口径：复评提醒：<主诉摘要>。"""
    reminder = service.create_episode_reminder(
        user_id=1,
        episode_id=1,
        created_at=datetime.now(tz=SHANGHAI),
        triage="self_observe",
        recheck_date=None,
        complaint="早上起来喉咙痒",
    )

    assert reminder is not None
    assert reminder.title == "复评提醒：早上起来喉咙痒"


def test_followup_list_title_reflects_source_complaint() -> None:
    """历史行存旧固定标题时，列表读取按来源主诉现算，旧提醒也能辨识。"""
    row = _followup_reminder(1, 7)
    row.title = "上次不适的复评提醒"

    record = service._reminder_out(row, "早上起来喉咙痒")

    assert record["title"] == "复评提醒：早上起来喉咙痒"


def _followup_reminder(
    user_id: int, episode_id: int | None, due_at: datetime | None = None
) -> reminder_models.Reminder:
    return reminder_models.Reminder(
        user_id=user_id,
        episode_id=episode_id,
        kind=reminder_models.KIND_FOLLOWUP,
        status=reminder_models.STATUS_PENDING,
        due_at=due_at or datetime.now(tz=SHANGHAI) + timedelta(hours=48),
        title="上次不适的复评提醒",
        body=None,
        snooze_count=0,
    )


@pytest.fixture(autouse=True)
def no_narrative_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """随访叙述会真调平台：默认关掉，只有叙述用例自己打开。"""
    monkeypatch.setattr(narrative_client, "standalone_configured", lambda: False)


@pytest.mark.parametrize(
    ("answers", "note", "level"),
    [
        ({"relieved": "no", "visited": "no", "new_symptom": "no"}, "", "clinic"),
        ({"relieved": "worse", "visited": "no", "new_symptom": "no"}, "", "clinic"),
        ({"relieved": "no", "visited": "no", "new_symptom": "yes"}, "", "clinic"),
        ({"relieved": "no", "visited": "yes", "new_symptom": "no"}, "", "clinic"),
        ({"relieved": "yes", "visited": "no", "new_symptom": "no"}, "", "closed"),
        (
            {"relieved": "no", "visited": "yes", "new_symptom": "no"},
            "胸口疼，没有缓解，出汗",
            "emergency",
        ),
    ],
)
def test_followup_rules(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[str, str],
    note: str,
    level: str,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    async def no_supplement(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        raise AssertionError("closed/emergency 档不应调第二层")

    monkeypatch.setattr(platform, "call_followup", no_supplement)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={"action": "answer", "answers": answers, "note": note},
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == level
    assert data["supplement"] is None


def test_followup_clinic_with_valid_supplement(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    async def fake_call(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        catalogs = request["catalogs"]
        assert isinstance(catalogs, dict)
        watch = catalogs["watch_for"]
        assert isinstance(watch, list) and watch
        return {
            "status": "supplement_ready",
            "supplement": {
                "watch_for": [watch[0]["text"]],
                "prepare_idx": [0],
                "next_question": "这两天夜里睡得怎么样？",
            },
        }

    monkeypatch.setattr(platform, "call_followup", fake_call)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "clinic"
    supplement = data["supplement"]
    assert supplement is not None
    assert supplement["watch_for"]
    assert supplement["prepare_idx"] == [0]


def test_followup_supplement_invalid_degrades(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    async def fake_call(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        # watch_for 不在本轮目录里，prepare_idx 越界：整层应为 null
        return {
            "status": "supplement_ready",
            "supplement": {
                "watch_for": ["平台自编的观察项"],
                "prepare_idx": [99],
                "next_question": "",
            },
        }

    monkeypatch.setattr(platform, "call_followup", fake_call)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "clinic"
    assert data["supplement"] is None


def test_followup_narrative_lands_with_supplement(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))
    copy = "这次随访症状没有缓解，建议近期到门诊复评一次。如果胸痛加重或出现呼吸困难，请立即就医。"

    async def fake_supplement(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        catalogs = request["catalogs"]
        assert isinstance(catalogs, dict)
        watch = catalogs["watch_for"]
        assert isinstance(watch, list) and watch
        return {
            "status": "supplement_ready",
            "supplement": {
                "watch_for": [watch[0]["text"]],
                "prepare_idx": [0],
                "next_question": "这两天夜里睡得怎么样？",
            },
        }

    async def fake_narrative(
        narrative_input: dict[str, Any], *, timeout_seconds: float | None = None
    ) -> str:
        assert narrative_input["draft"]["advice"]["level"] == "clinic"
        return copy

    monkeypatch.setattr(platform, "call_followup", fake_supplement)
    monkeypatch.setattr(narrative_client, "standalone_configured", lambda: True)
    monkeypatch.setattr(narrative_client, "invoke_standalone_narrative", fake_narrative)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "clinic"
    assert data["advice"]["narrative"] == copy
    assert data["supplement"] is not None

    async def stored(session: AsyncSession) -> str | None:
        row = await session.scalar(select(reminder_models.FollowupRecord))
        assert row is not None
        return cast("str | None", row.narrative)

    assert run_db(stored) == copy


def test_followup_narrative_rejected_absent(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    async def fake_narrative(
        narrative_input: dict[str, Any], *, timeout_seconds: float | None = None
    ) -> str:
        # 剂量指令违反 N3：叙述缺席，第一层结论不动
        return "建议服用布洛芬 400mg，每天三次。"

    async def fake_supplement(request: dict[str, Any], session_id: str) -> dict[str, Any]:
        return {"status": "not_applicable"}

    monkeypatch.setattr(platform, "call_followup", fake_supplement)
    monkeypatch.setattr(narrative_client, "standalone_configured", lambda: True)
    monkeypatch.setattr(narrative_client, "invoke_standalone_narrative", fake_narrative)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "clinic"
    assert data["advice"]["narrative"] is None
    assert data["supplement"] is None


def test_followup_emergency_never_calls_narrative(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    async def fake_narrative(
        narrative_input: dict[str, Any], *, timeout_seconds: float | None = None
    ) -> str:
        raise AssertionError("急诊档不应调叙述")

    monkeypatch.setattr(narrative_client, "standalone_configured", lambda: True)
    monkeypatch.setattr(narrative_client, "invoke_standalone_narrative", fake_narrative)

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "yes", "new_symptom": "no"},
            "note": "胸口疼，没有缓解，出汗",
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "emergency"
    assert data["advice"]["narrative"] is None


def test_followup_clinic_creates_recheck_reminder(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "no", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )
    data = _body(response)["data"]

    reminder = cast("dict[str, Any]", data["reminder"])
    assert data["advice"]["level"] == "clinic"
    assert reminder["kind"] == "recheck"
    assert reminder["title"] == "门诊就诊提醒"
    expected = datetime.combine(
        now_shanghai().date() + timedelta(days=service.RECHECK_EARLIEST_DAYS),
        time(9, 0),
        tzinfo=SHANGHAI,
    )
    assert reminder["due_at"] == expected.strftime("%Y-%m-%d %H:%M:%S")

    async def statuses(session: AsyncSession) -> dict[int, str]:
        rows = (await session.execute(select(reminder_models.Reminder))).scalars().all()
        return {int(row.id): row.status for row in rows}

    by_id = cast("dict[int, str]", run_db(statuses))
    assert by_id[reminder_id] == "done"
    assert by_id[reminder["id"]] == "pending"


@pytest.mark.parametrize(
    "answers",
    [
        {"relieved": "yes", "visited": "no", "new_symptom": "no"},
        {"relieved": "yes", "visited": "yes", "new_symptom": "no"},
    ],
)
def test_followup_closed_creates_no_reminder(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
    answers: dict[str, str],
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={"action": "answer", "answers": answers},
        headers=_auth(user),
    )
    data = _body(response)["data"]

    assert data["advice"]["level"] == "closed"
    assert data["reminder"] is None


def test_followup_rejects_bad_answers(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    reminder_id = _insert(run_db, _followup_reminder(1, 1))

    response = db_client.post(
        f"/api/reminders/{reminder_id}/respond",
        json={
            "action": "answer",
            "answers": {"relieved": "maybe", "visited": "no", "new_symptom": "no"},
        },
        headers=_auth(user),
    )

    assert response.status_code == 400


# ---- 定时任务 ----


def test_scheduler_generates_idempotent_medication_reminders(
    db_client: TestClient, user: dict[str, Any], run_db: RunDb
) -> None:
    data = user
    med = db_client.post(
        "/api/medications",
        json={
            "name": "氨氯地平",
            "dosage_text": "1 片",
            "kind": "long_term",
            "started_on": "2026-01-01",
        },
        headers=_auth(data),
    )
    assert med.status_code == 200
    plan = db_client.post(
        "/api/medication-plans",
        # 相对日期：绝对日期会在越过 started_on+30d 默认结束日后过期，调度器过滤后零行。
        json={
            "medication_id": 1,
            "times": ["08:00", "20:00"],
            "started_on": date.today().isoformat(),
        },
        headers=_auth(data),
    )
    assert plan.status_code == 200

    def generate() -> None:
        async def operation(session: AsyncSession) -> None:
            await generate_medication_reminders(session, date.today())

        run_db(operation)
        run_db(operation)  # 第二遍不翻倍

    generate()

    today = date.today().isoformat()
    listing = db_client.get(f"/api/reminders?date={today}", headers=_auth(data))
    records = _body(listing)["data"]["groups"]["medication"]

    assert len(records) == 2  # 重复执行不翻倍
    assert {record["title"] for record in records} == {"氨氯地平 1 片"}


def test_purge_deletes_expired_unsaved_episodes(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    db_execute: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_episode(db_client, user, monkeypatch, "self_observe")
    db_execute("UPDATE episode SET expires_at = now() - interval '1 day'")

    async def purge(session: AsyncSession) -> None:
        await purge_expired_episodes(session, datetime.now())

    run_db(purge)

    detail = db_client.get("/api/episodes/1", headers=_auth(user))
    assert detail.status_code == 404


def test_stale_generating_episode_is_swept_to_failed(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    db_execute: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断流收尾也没跑成（进程重启/后台作业被砍）时，清扫是第二道防线。"""
    _create_episode(db_client, user, monkeypatch, "self_observe")
    db_execute(
        "UPDATE episode SET status = 'generating',"
        " updated_at = now() - interval '11 minutes' WHERE id = 1"
    )

    async def sweep(session: AsyncSession) -> int:
        return await fail_stale_generating(session, now_shanghai())

    assert run_db(sweep) == 1

    async def read_gate(session: AsyncSession) -> dict[str, Any]:
        episode = await session.get(Episode, 1)
        assert episode is not None and episode.status == "failed"
        return dict(episode.gate or {})

    gate = cast("dict[str, Any]", run_db(read_gate))
    assert cast("dict[str, Any]", gate["error"])["message"] == "生成中断，请重试"


def test_fresh_generating_episode_is_not_swept(
    db_client: TestClient,
    user: dict[str, Any],
    run_db: RunDb,
    db_execute: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """还在正常生成窗口内的行不能动，否则会打断另一条在跑的请求。"""
    _create_episode(db_client, user, monkeypatch, "self_observe")
    db_execute("UPDATE episode SET status = 'generating', updated_at = now() WHERE id = 1")

    async def sweep(session: AsyncSession) -> int:
        return await fail_stale_generating(session, now_shanghai())

    assert run_db(sweep) == 0


def test_reminders_require_auth(db_client: TestClient) -> None:
    assert db_client.get("/api/reminders").status_code == 401
