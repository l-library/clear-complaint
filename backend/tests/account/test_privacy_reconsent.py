"""老账号重新同意：升版后旧行保留、重同意按版本追加、幂等与校验口径。

全部使用合成数据。`consent` 按版本存行（`app/account/models.py`），历史行不删。
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.account.models import Consent, User
from app.account.schema import ConsentUpdateRequest, PrivacyRecord
from app.account.service import accept_privacy_consent
from app.core.config import get_settings

_FORMAT = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
RunDb = Callable[[Callable[[AsyncSession], Awaitable[Any]]], Any]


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


def _consent_rows(run_db: RunDb, user_id: int) -> list[Consent]:
    async def fetch(session: AsyncSession) -> list[Consent]:
        rows = await session.scalars(select(Consent).where(Consent.user_id == user_id))
        return list(rows)

    return cast(list[Consent], run_db(fetch))


def _rewrite_latest_version(run_db: RunDb, user_id: int, version: str) -> None:
    """把注册写下的行改成旧版本，模拟升版前的历史行。"""

    async def rewrite(session: AsyncSession) -> None:
        rows = list(await session.scalars(select(Consent).where(Consent.user_id == user_id)))
        rows[-1].version = version
        await session.commit()

    run_db(rewrite)


def _consent_body(**overrides: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "consent_version": get_settings().privacy_version,
        "accept_privacy": True,
        "accept_sensitive": True,
    }
    body.update(overrides)
    return body


def test_upgraded_account_keeps_old_row_and_reports_outdated(
    db_client: TestClient, run_db: RunDb
) -> None:
    data = _register(db_client, "13800000021")
    user_id = data["user"]["id"]
    _rewrite_latest_version(run_db, user_id, "2026-11-01")

    record = _body(db_client.get("/api/profile/privacy", headers=_auth(data)))["data"]

    assert record["current_version"] == get_settings().privacy_version
    assert record["consented_version"] == "2026-11-01"
    assert record["outdated"] is True
    assert [row.version for row in _consent_rows(run_db, user_id)] == ["2026-11-01"]


def test_reconsent_appends_row_and_clears_outdated(db_client: TestClient, run_db: RunDb) -> None:
    data = _register(db_client, "13800000022")
    user_id = data["user"]["id"]
    _rewrite_latest_version(run_db, user_id, "2026-11-01")

    response = db_client.post(
        "/api/profile/privacy/consent", json=_consent_body(), headers=_auth(data)
    )

    assert response.status_code == 200, response.text
    record = _body(response)["data"]
    assert record["outdated"] is False
    assert record["consented_version"] == get_settings().privacy_version
    assert _FORMAT.match(record["consented_at"])
    rows = sorted(row.version for row in _consent_rows(run_db, user_id))
    assert rows == sorted(["2026-11-01", get_settings().privacy_version]), "旧行必须保留"


def test_reconsent_rejects_stale_version(db_client: TestClient) -> None:
    data = _register(db_client, "13800000023")

    response = db_client.post(
        "/api/profile/privacy/consent",
        json=_consent_body(consent_version="2026-11-01"),
        headers=_auth(data),
    )

    assert response.status_code == 403
    assert _body(response)["code"] == 1006


def test_reconsent_rejects_future_version(db_client: TestClient) -> None:
    data = _register(db_client, "13800000024")

    response = db_client.post(
        "/api/profile/privacy/consent",
        json=_consent_body(consent_version="2999-01-01"),
        headers=_auth(data),
    )

    assert response.status_code == 403
    assert _body(response)["code"] == 1006


def test_reconsent_requires_both_accepts(db_client: TestClient) -> None:
    data = _register(db_client, "13800000025")

    for overrides in ({"accept_privacy": False}, {"accept_sensitive": False}):
        response = db_client.post(
            "/api/profile/privacy/consent", json=_consent_body(**overrides), headers=_auth(data)
        )
        assert response.status_code == 403
        assert _body(response)["code"] == 1006


def test_reconsent_requires_auth(db_client: TestClient) -> None:
    response = db_client.post("/api/profile/privacy/consent", json=_consent_body())

    assert response.status_code == 401


def test_reconsent_rejects_unknown_fields(db_client: TestClient) -> None:
    data = _register(db_client, "13800000026")

    response = db_client.post(
        "/api/profile/privacy/consent",
        json={**_consent_body(), "extra": "nope"},
        headers=_auth(data),
    )

    assert response.status_code == 400


def _version_counts(run_db: RunDb, user_id: int) -> dict[str, int]:
    async def fetch(session: AsyncSession) -> dict[str, int]:
        rows = await session.execute(
            select(Consent.version, func.count())
            .where(Consent.user_id == user_id)
            .group_by(Consent.version)
        )
        return {version: count for version, count in rows}

    return cast(dict[str, int], run_db(fetch))


def test_concurrent_reconsent_keeps_one_row_per_version(
    db_client: TestClient, run_db: RunDb, test_engine: AsyncEngine
) -> None:
    """两个独立会话同时重同意：同一版本只落一行。

    只用 barrier 让两个会话同时进入函数，不做任何 sleep；循环 5 轮新账号，
    防止单轮偶然命中串行时序。
    """
    current = get_settings().privacy_version
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    payload = ConsentUpdateRequest(
        consent_version=current, accept_privacy=True, accept_sensitive=True
    )

    async def race(user_id: int) -> list[PrivacyRecord]:
        barrier = asyncio.Barrier(2)

        async def accept() -> PrivacyRecord:
            async with factory() as session:
                user = await session.get(User, user_id)
                assert user is not None
                await barrier.wait()
                return await accept_privacy_consent(session, user, payload)

        return list(await asyncio.gather(accept(), accept()))

    for round_number in range(5):
        data = _register(db_client, f"1380000010{round_number}")
        user_id = data["user"]["id"]
        _rewrite_latest_version(run_db, user_id, "2026-11-01")

        started = time.perf_counter()
        records = asyncio.run(race(user_id))
        elapsed = time.perf_counter() - started

        assert [record.consented_version for record in records] == [current, current]
        assert [record.outdated for record in records] == [False, False]
        counts = _version_counts(run_db, user_id)
        print(f"round {round_number}: rows={counts} elapsed={elapsed:.3f}s")
        assert counts == {"2026-11-01": 1, current: 1}, f"round {round_number}: {counts}"


def test_reconsent_same_version_is_idempotent(db_client: TestClient, run_db: RunDb) -> None:
    data = _register(db_client, "13800000027")
    user_id = data["user"]["id"]
    _rewrite_latest_version(run_db, user_id, "2026-11-01")

    for _ in range(2):
        response = db_client.post(
            "/api/profile/privacy/consent", json=_consent_body(), headers=_auth(data)
        )
        assert response.status_code == 200, response.text

    current = get_settings().privacy_version
    rows = [row.version for row in _consent_rows(run_db, user_id)]
    assert rows.count(current) == 1, "同一版本连续同意只落一行"
    assert len(rows) == 2
