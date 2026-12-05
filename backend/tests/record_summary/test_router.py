import asyncio
import json
from collections.abc import AsyncIterator
from functools import partial
from uuid import UUID

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app.account.models import User
from app.common.codes import ErrorCode
from app.core.config import get_settings
from app.db.session import get_session
from app.main import create_app
from app.record_summary import platform

_PATH = "/api/record-summary/generate"
_URL = "https://runtime.test/invocations"
_KEY = "SYNTHETIC-UPSTREAM-KEY"
_JWT_SECRET = "synthetic-test-token-signing-secret"
_RECORD = " \n合成正文 🧪\t"
_SUMMARY = "## 合成文书草稿\n- 待人工核对"
_PRIVATE = "SYNTHETIC-INTERNAL-ERROR-OR-TOKEN"
_SSE_HEADERS = {"Content-Type": "text/event-stream; charset=utf-8"}


def _frame(kind: str, **data: object) -> bytes:
    return (
        "data: " + json.dumps({"event": kind, "data": data}, ensure_ascii=False) + "\n\n"
    ).encode()


def _finished(
    text: object = _SUMMARY, *, code: object = 1, desc: str = "succeeded", **data: object
) -> bytes:
    return _frame(
        "workflow_finished",
        status={"code": code, "desc": desc},
        outputs={"responseContent": text},
        **data,
    )


_END = _frame("end")


class _Stream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], *, stall: bool = False) -> None:
        self.chunks = chunks
        self.stall = stall
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk
        if self.stall:
            await asyncio.sleep(10)
            raise AssertionError("mock stream was not closed")

    async def aclose(self) -> None:
        self.closed = True


class _UserLookup:
    async def get(self, model: type[User], user_id: int) -> User:
        assert model is User and user_id == 17
        return User(id=user_id)


class _Upstream:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.response = httpx.Response(200, headers=_SSE_HEADERS, content=_finished() + _END)
        self.failure: type[httpx.RequestError] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.failure is not None:
            raise self.failure(_PRIVATE, request=request)
        return self.response


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, _Upstream]:
    settings = get_settings()
    monkeypatch.setattr(settings, "jwt_secret", _JWT_SECRET)
    monkeypatch.setattr(settings, "agentarts_record_summary_url", _URL)
    monkeypatch.setattr(settings, "agentarts_record_summary_api_key", _KEY)
    monkeypatch.setattr(settings, "agentarts_invoke_mode", "published")
    app = create_app()
    app.dependency_overrides[get_session] = _UserLookup
    upstream = _Upstream()
    monkeypatch.setattr(
        platform,
        "generate_record_summary",
        partial(platform.generate_record_summary, transport=httpx.MockTransport(upstream.handle)),
    )
    # No lifespan or real DB: the dependency supplies only the account lookup needed by auth.
    return TestClient(app), upstream


def _auth() -> dict[str, str]:
    token = jwt.encode({"sub": "17", "type": "access"}, _JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _assert_error(response: httpx.Response, error: ErrorCode) -> None:
    assert response.status_code == error.http_status
    assert response.json() == {"code": error.value, "message": error.message, "data": None}


def test_generate_waits_for_terminal_draft_and_stops_at_end(
    endpoint: tuple[TestClient, _Upstream],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, upstream = endpoint
    caplog.set_level("DEBUG")
    monkeypatch.setattr(platform, "_TIMEOUT_SECONDS", 1.0)
    # Include UTF-8 and CRLF split across network chunks, and multiple data lines per frame.
    body = (
        _frame("workflow_started")
        + _frame("message", content=_PRIVATE) * 4
        + _finished().replace(b'"data": ', b'\ndata: "data": ', 1)
        + _END
    ).replace(b"\n", b"\r\n")
    stream = _Stream([bytes([byte]) for byte in body], stall=True)
    upstream.response = httpx.Response(200, headers=_SSE_HEADERS, stream=stream)
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"code": 0, "message": "ok", "data": {"summary": _SUMMARY}}
    assert stream.closed
    (request,) = upstream.calls
    assert request.method == "POST" and str(request.url) == _URL
    assert request.headers["Authorization"] == f"Bearer {_KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept"] == "text/event-stream"
    assert request.headers["X-Invoke-Mode"] == "published"
    assert UUID(request.headers["x-hw-agentarts-session-id"]).version == 4
    assert json.loads(request.content) == {"inputs": {"record_text": _RECORD, "query": "整理病历"}}
    assert all(secret not in caplog.text for secret in (_RECORD, _PRIVATE, _KEY, _SUMMARY))


@pytest.mark.parametrize("text", ["字", "🧪" * 5000], ids=["1", "5000-unicode"])
def test_unicode_boundaries_keep_original_text(
    endpoint: tuple[TestClient, _Upstream], text: str
) -> None:
    client, upstream = endpoint
    for _ in range(2):
        upstream.response = httpx.Response(200, headers=_SSE_HEADERS, content=_finished())
        assert client.post(_PATH, headers=_auth(), json={"record_text": text}).status_code == 200
    first, second = upstream.calls
    assert json.loads(first.content)["inputs"]["record_text"] == text
    assert first.content == second.content
    assert first.headers["x-hw-agentarts-session-id"] != second.headers["x-hw-agentarts-session-id"]


def test_anonymous_or_bad_token_never_calls_upstream(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    for headers in ({}, {"Authorization": "Bearer synthetic-invalid"}):
        response = client.post(_PATH, headers=headers, json={"record_text": _RECORD})
        _assert_error(response, ErrorCode.UNAUTHORIZED)
    assert not upstream.calls


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"record_text": None},
        {"record_text": 42},
        {"record_text": [_PRIVATE]},
        {"record_text": ""},
        {"record_text": " \t\r\n\u3000"},
        {"record_text": "🧪" * 5001},
        {"record_text": _RECORD, _PRIVATE: _RECORD},
        {"query": "other", "record_text": _RECORD},
        {"record_text": "\ud800"},
    ],
    ids=[
        "missing",
        "null",
        "int",
        "array",
        "empty",
        "blank",
        "5001-unicode",
        "extra-sensitive-key",
        "query-override",
        "surrogate",
    ],
)
def test_invalid_record_never_calls_upstream_or_echoes_input(
    endpoint: tuple[TestClient, _Upstream], body: object
) -> None:
    client, upstream = endpoint
    response = client.post(
        _PATH, headers={**_auth(), "Content-Type": "application/json"}, content=json.dumps(body)
    )
    _assert_error(response, ErrorCode.INVALID_PARAM)
    assert not upstream.calls


def test_invalid_json_never_echoes_input(endpoint: tuple[TestClient, _Upstream]) -> None:
    client, upstream = endpoint
    response = client.post(
        _PATH, headers={**_auth(), "Content-Type": "application/json"}, content=f'{{"{_PRIVATE}":'
    )
    _assert_error(response, ErrorCode.INVALID_PARAM)
    assert not upstream.calls


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("agentarts_record_summary_url", ""),
        ("agentarts_record_summary_api_key", ""),
        ("agentarts_record_summary_url", "http://runtime.test/invocations"),
    ],
    ids=["no-url", "no-key", "non-tls-url"],
)
def test_missing_or_insecure_configuration_never_calls_upstream(
    endpoint: tuple[TestClient, _Upstream],
    setting: str,
    value: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, upstream = endpoint
    monkeypatch.setattr(get_settings(), setting, value)
    _assert_error(
        client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}),
        ErrorCode.AGENTARTS_UNAVAILABLE,
    )
    assert not upstream.calls


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (
            _finished(code=2, desc="failed", error_code=_PRIVATE) + _END,
            ErrorCode.AGENTARTS_UNAVAILABLE,
        ),
        (_finished(code=True) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(error_code=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_frame("message", content=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(" \t\n") + _END, ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_finished(None) + _END, ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_finished() + _finished() + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished() + _frame("error", detail=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished() + b"event: error\n\n", ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished() + b"data: not-json\n\n" + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished() + b"data: \xff\n\n", ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished().rstrip(b"\n") + b"\n", ErrorCode.AGENTARTS_UNAVAILABLE),
    ],
    ids=[
        "legacy-http-200-failed",
        "boolean-code",
        "terminal-error-code",
        "missing-terminal",
        "blank-draft",
        "null-draft",
        "duplicate-terminal",
        "error-after-terminal",
        "named-error",
        "malformed-frame",
        "invalid-utf8",
        "truncated-frame",
    ],
)
def test_failed_sse_never_returns_upstream_content(
    endpoint: tuple[TestClient, _Upstream], body: bytes, error: ErrorCode
) -> None:
    client, upstream = endpoint
    upstream.response = httpx.Response(200, headers=_SSE_HEADERS, content=body)
    _assert_error(client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}), error)
    assert len(upstream.calls) == 1


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (302, ErrorCode.AGENTARTS_UNAVAILABLE),
        (429, ErrorCode.AGENTARTS_THROTTLED),
        (500, ErrorCode.AGENTARTS_UNAVAILABLE),
        (200, ErrorCode.AGENTARTS_UNAVAILABLE),
    ],
)
def test_http_errors_redirect_and_non_sse_are_not_exposed(
    endpoint: tuple[TestClient, _Upstream], status: int, error: ErrorCode
) -> None:
    client, upstream = endpoint
    upstream.response = httpx.Response(
        status, headers={"Location": "https://elsewhere.test"}, text=_PRIVATE
    )
    _assert_error(client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}), error)
    assert len(upstream.calls) == 1


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.ReadTimeout, ErrorCode.AGENTARTS_TIMEOUT),
        (httpx.ConnectError, ErrorCode.AGENTARTS_UNAVAILABLE),
    ],
)
def test_network_error_and_timeout_are_not_exposed(
    endpoint: tuple[TestClient, _Upstream],
    failure: type[httpx.RequestError],
    error: ErrorCode,
) -> None:
    client, upstream = endpoint
    upstream.failure = failure
    _assert_error(client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}), error)
    assert len(upstream.calls) == 1


@pytest.mark.parametrize(
    "oversize", [True, False], ids=["partial-line-over-limit", "stall-after-terminal"]
)
def test_stream_is_bounded_and_closed(
    endpoint: tuple[TestClient, _Upstream], monkeypatch: pytest.MonkeyPatch, oversize: bool
) -> None:
    client, upstream = endpoint
    if oversize:
        monkeypatch.setattr(platform, "_MAX_RESPONSE_BYTES", 100)
        chunks = [b": keepalive\n\n", b"data: " + b"x" * 91]
        error = ErrorCode.AGENTARTS_UNAVAILABLE
    else:
        monkeypatch.setattr(platform, "_TIMEOUT_SECONDS", 0.05)
        chunks = [_finished()]
        error = ErrorCode.AGENTARTS_TIMEOUT
    stream = _Stream(chunks, stall=True)
    upstream.response = httpx.Response(200, headers=_SSE_HEADERS, stream=stream)
    _assert_error(client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}), error)
    assert stream.closed
    assert len(upstream.calls) == 1


def test_transport_does_not_swallow_cancellation(endpoint: tuple[TestClient, _Upstream]) -> None:
    _, upstream = endpoint

    async def run() -> None:
        class CancelledStream(_Stream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(0)
                yield b""

        stream = CancelledStream([])
        upstream.response = httpx.Response(200, headers=_SSE_HEADERS, stream=stream)
        with pytest.raises(asyncio.CancelledError):
            await platform.generate_record_summary(_RECORD)
        assert stream.closed

    asyncio.run(run())
