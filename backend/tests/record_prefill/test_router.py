"""病例结构化预填（docs/api.md 第 18 节）。平台一律离线注入，不打真平台。

证据校验是本域唯一的静默失效点：每个字段的每段 evidence 必须能在同一份正文里
按下标切出同一段文字，任一段不成立只丢该字段。这里按字段逐个制造坏证据，
断言「只丢一个字段」而不是整份结果。
"""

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
from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.main import create_app
from app.record_prefill import platform, schema

_PATH = "/api/record-prefill/generate"
_URL = "https://runtime.test/record-prefill"
_KEY = "SYNTHETIC-PREFILL-KEY"
_JWT_SECRET = "synthetic-test-token-signing-secret"
_RECORD = "2026-12-01 市第一人民医院 内科 发热三天 既往高血压 血常规正常 急性咽炎 对症处理"
_PRIVATE = "SYNTHETIC-INTERNAL-ERROR-OR-TOKEN"
_SSE_HEADERS = {"Content-Type": "text/event-stream; charset=utf-8"}
_QUERY = "结构化预填病例"
_FIELDS = (
    "visit_date",
    "institution",
    "department",
    "chief_complaint",
    "medical_history",
    "examinations",
    "original_diagnosis",
    "original_management",
)
_NULL_FIELD: dict[str, object] = {"value": None, "quotes": []}
# 「发热三天」在正文里的起始下标；坏证据用例围着它造越界、错位与负下标
_HOT_START = _RECORD.index("发热三天")
_HOT_END = _HOT_START + len("发热三天")


def _span(quote: str) -> dict[str, object]:
    start = _RECORD.index(quote)
    return {"quote": quote, "start": start, "end": start + len(quote)}


def _extracted() -> dict[str, object]:
    return {
        "visit_date": {"value": "2026-12-01", "evidence": [_span("2026-12-01")]},
        "medical_institution": {"value": "市第一人民医院", "evidence": [_span("市第一人民医院")]},
        "department": {"value": "内科", "evidence": [_span("内科")]},
        "chief_complaint": {"value": "发热三天", "evidence": [_span("发热三天")]},
        "medical_history": {"value": "既往高血压", "evidence": [_span("既往高血压")]},
        "examinations": {"value": "血常规正常", "evidence": [_span("血常规正常")]},
        "original_diagnosis": {"value": "急性咽炎", "evidence": [_span("急性咽炎")]},
        "original_treatment": {"value": "对症处理", "evidence": [_span("对症处理")]},
    }


def _business(
    fields: object = None,
    *,
    status: str = "prefill_ready",
    error_code: object = None,
    schema_version: object = schema.SCHEMA_VERSION,
    workflow_version: object = schema.WORKFLOW_VERSION,
    error: object = None,
    ensure_ascii: bool = False,
) -> str:
    body: dict[str, object] = {
        "schema_version": schema_version,
        "workflow_version": workflow_version,
        "status": status,
        "fields": _extracted() if fields is None else fields,
        "backend_validation_required": True,
        "persisted": False,
        "error_code": error_code,
        "error": error,
    }
    return json.dumps(body, ensure_ascii=ensure_ascii)


def _frame(kind: str, **data: object) -> bytes:
    return (
        "data: " + json.dumps({"event": kind, "data": data}, ensure_ascii=False) + "\n\n"
    ).encode()


def _finished(
    content: object, *, code: object = 1, desc: str = "succeeded", **data: object
) -> bytes:
    return _frame(
        "workflow_finished",
        status={"code": code, "desc": desc},
        outputs={"responseContent": content},
        **data,
    )


_END = _frame("end")


def _frames(content: object) -> bytes:
    return _finished(content) + _END


def _stream(content: object) -> httpx.Response:
    return httpx.Response(200, headers=_SSE_HEADERS, content=_frames(content))


class _Source(httpx.AsyncByteStream):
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
        self.response = _stream(_business())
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
    monkeypatch.setattr(settings, "agentarts_record_prefill_enabled", True)
    monkeypatch.setattr(settings, "agentarts_record_prefill_url", _URL)
    monkeypatch.setattr(settings, "agentarts_record_prefill_api_key", _KEY)
    monkeypatch.setattr(settings, "agentarts_invoke_mode", "published")
    app = create_app()
    app.dependency_overrides[get_session] = _UserLookup
    upstream = _Upstream()
    monkeypatch.setattr(
        platform,
        "generate_record_prefill",
        partial(platform.generate_record_prefill, transport=httpx.MockTransport(upstream.handle)),
    )
    # No lifespan or real DB: the dependency supplies only the account lookup needed by auth.
    return TestClient(app), upstream


def _auth() -> dict[str, str]:
    token = jwt.encode({"sub": "17", "type": "access"}, _JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _assert_error(response: httpx.Response, error: ErrorCode) -> None:
    assert response.status_code == error.http_status
    assert response.json() == {"code": error.value, "message": error.message, "data": None}
    assert _RECORD not in response.text and _PRIVATE not in response.text


def test_generate_returns_renamed_fields_with_quotes(
    endpoint: tuple[TestClient, _Upstream],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, upstream = endpoint
    caplog.set_level("DEBUG")
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()["data"]
    assert data == {
        "schema_version": "clear-complaint.record-prefill.workflow.v1",
        "workflow_version": "2026-12-06.record-prefill.4",
        "status": "prefill_ready",
        "fields": {
            "visit_date": {"value": "2026-12-01", "quotes": ["2026-12-01"]},
            "institution": {"value": "市第一人民医院", "quotes": ["市第一人民医院"]},
            "department": {"value": "内科", "quotes": ["内科"]},
            "chief_complaint": {"value": "发热三天", "quotes": ["发热三天"]},
            "medical_history": {"value": "既往高血压", "quotes": ["既往高血压"]},
            "examinations": {"value": "血常规正常", "quotes": ["血常规正常"]},
            "original_diagnosis": {"value": "急性咽炎", "quotes": ["急性咽炎"]},
            "original_management": {"value": "对症处理", "quotes": ["对症处理"]},
        },
        "dropped_fields": [],
        "backend_validation_required": True,
        "persisted": False,
    }
    # 下标只用于后端校验：前端按 quote 字面展示，拿不到 start/end 也就不会按 UTF-16 错位
    assert "start" not in json.dumps(data)
    (request,) = upstream.calls
    assert request.method == "POST" and str(request.url) == _URL
    assert request.headers["Authorization"] == f"Bearer {_KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept"] == "text/event-stream"
    assert request.headers["X-Invoke-Mode"] == "published"
    assert UUID(request.headers["x-hw-agentarts-session-id"]).version == 4
    assert json.loads(request.content) == {"inputs": {"query": _QUERY, "record_text": _RECORD}}
    assert all(secret not in caplog.text for secret in (_RECORD, _PRIVATE, _KEY))


def test_every_evidence_segment_is_kept_in_order(endpoint: tuple[TestClient, _Upstream]) -> None:
    client, upstream = endpoint
    fields = _extracted()
    fields["examinations"] = {
        "value": "血常规正常",
        "evidence": [_span("血常规正常"), _span("急性咽炎")],
    }
    upstream.response = _stream(_business(fields))
    data = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}).json()["data"]
    assert data["fields"]["examinations"] == {
        "value": "血常规正常",
        "quotes": ["血常规正常", "急性咽炎"],
    }
    assert data["dropped_fields"] == []


def test_null_value_field_is_kept_not_dropped(endpoint: tuple[TestClient, _Upstream]) -> None:
    client, upstream = endpoint
    fields = _extracted()
    fields["medical_history"] = {"value": None, "evidence": []}
    upstream.response = _stream(_business(fields))
    data = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}).json()["data"]
    assert data["fields"]["medical_history"] == _NULL_FIELD
    assert data["dropped_fields"] == []


def test_leading_bom_is_stripped_before_sending_and_slicing(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    response = client.post(_PATH, headers=_auth(), json={"record_text": "\ufeff" + _RECORD})
    assert response.status_code == 200
    # 切片用的是剥离后的正文：留着 BOM 会让每段 evidence 整体错位一位、全字段被丢
    assert response.json()["data"]["dropped_fields"] == []
    (request,) = upstream.calls
    assert json.loads(request.content)["inputs"]["record_text"] == _RECORD


def test_bom_is_not_counted_against_the_length_limit(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    text = "🧪" * schema.MAX_RECORD_TEXT
    response = client.post(_PATH, headers=_auth(), json={"record_text": "\ufeff" + text})
    assert response.status_code == 200
    assert json.loads(upstream.calls[0].content)["inputs"]["record_text"] == text


@pytest.mark.parametrize("text", ["🧪" * 5001, "\ufeff" + "🧪" * 5001], ids=["5001", "bom-5001"])
def test_text_over_the_limit_never_calls_upstream(
    endpoint: tuple[TestClient, _Upstream], text: str
) -> None:
    client, upstream = endpoint
    response = client.post(_PATH, headers=_auth(), json={"record_text": text})
    _assert_error(response, ErrorCode.INVALID_PARAM)
    assert not upstream.calls


@pytest.mark.parametrize(
    "text",
    ["发热三天", "🧪", "\u200b发热三天", "发热\u200b三天"],
    ids=["chinese", "emoji", "leading-zero-width", "inner-zero-width"],
)
def test_substantive_text_is_accepted(endpoint: tuple[TestClient, _Upstream], text: str) -> None:
    client, upstream = endpoint
    response = client.post(_PATH, headers=_auth(), json={"record_text": text})
    assert response.status_code == 200
    # 零宽字符不在后端剥除：证据下标以平台实际收到的串为坐标系
    assert json.loads(upstream.calls[0].content)["inputs"]["record_text"] == text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"record_text": None},
        {"record_text": 42},
        {"record_text": [_PRIVATE]},
        {"record_text": ""},
        {"record_text": " \t\r\n\u3000"},
        {"record_text": "\u3000\u3000"},
        {"record_text": "\u200b"},
        {"record_text": "\u200b \u200b"},
        {"record_text": "\ufeff\u200b"},
        {"record_text": "\ufeff"},
        {"record_text": "a\x00b"},
        {"record_text": "\ud800"},
        {"record_text": _RECORD, _PRIVATE: _RECORD},
        {"query": "other", "record_text": _RECORD},
    ],
    ids=[
        "missing",
        "null",
        "int",
        "array",
        "empty",
        "blank",
        "ideographic-space",
        "zero-width",
        "zero-width-spaced",
        "bom-zero-width",
        "bom-only",
        "nul",
        "surrogate",
        "extra-sensitive-key",
        "query-override",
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
    "field",
    [
        # end 越过正文末尾
        {"value": "发热三天", "evidence": [{"quote": "发热三天", "start": _HOT_START, "end": 999}]},
        # 下标落在正文里，但切出来的字与 quote 对不上
        {
            "value": "发热三天",
            "evidence": [{"quote": "发热四天", "start": _HOT_START, "end": _HOT_END}],
        },
        # bool 是 int 子类：不拦的话 body[True:3] 会当成 body[1:3]
        {"value": "x", "evidence": [{"quote": _RECORD[1:3], "start": True, "end": 3}]},
        # 负下标：不拦的话 body[-2:] 会切出正文末尾两字
        {"value": "x", "evidence": [{"quote": _RECORD[-2:], "start": -2, "end": len(_RECORD)}]},
        # 空跨度：start == end
        {"value": "x", "evidence": [{"quote": "发", "start": _HOT_START, "end": _HOT_START}]},
        # quote 不是字符串
        {"value": "x", "evidence": [{"quote": 1, "start": _HOT_START, "end": _HOT_END}]},
        # 超过 8 段
        {"value": "x", "evidence": [_span("发热三天")] * 9},
        # 有 value 但证据为空
        {"value": "发热三天", "evidence": []},
        # evidence 不是数组
        {"value": "发热三天", "evidence": {"quote": "发热三天"}},
        # 证据项不是对象
        {"value": "发热三天", "evidence": ["发热三天"]},
        # value 类型不对
        {"value": 42, "evidence": [_span("发热三天")]},
        # value 全空白
        {"value": "  ", "evidence": [_span("发热三天")]},
        # 缺 value 键
        {"evidence": [_span("发热三天")]},
        # 整个字段不是对象
        "发热三天",
    ],
    ids=[
        "end-past-body",
        "quote-mismatch",
        "boolean-index",
        "negative-index",
        "empty-span",
        "non-string-quote",
        "too-many-segments",
        "empty-evidence",
        "evidence-not-list",
        "item-not-object",
        "value-not-string",
        "blank-value",
        "missing-value",
        "field-not-object",
    ],
)
def test_bad_evidence_drops_only_that_field(
    endpoint: tuple[TestClient, _Upstream], field: object
) -> None:
    client, upstream = endpoint
    fields = _extracted()
    fields["chief_complaint"] = field
    upstream.response = _stream(_business(fields))
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "prefill_ready"
    assert data["dropped_fields"] == ["chief_complaint"]
    assert data["fields"]["chief_complaint"] == _NULL_FIELD
    # 其它字段原样保留：一个字段的证据坏了不清空整份结果
    assert data["fields"]["department"] == {"value": "内科", "quotes": ["内科"]}
    assert data["fields"]["original_management"] == {"value": "对症处理", "quotes": ["对症处理"]}


def test_lone_surrogate_in_a_value_drops_only_that_field(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    fields = _extracted()
    # 孤立代理字符无法安全写进 JSON 响应：只丢这个字段，不能连累其它字段或让响应炸掉
    fields["medical_history"] = {"value": "\ud800", "evidence": [_span("既往高血压")]}
    upstream.response = _stream(_business(fields, ensure_ascii=True))
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dropped_fields"] == ["medical_history"]
    assert data["fields"]["medical_history"] == _NULL_FIELD
    assert data["fields"]["chief_complaint"] == {"value": "发热三天", "quotes": ["发热三天"]}


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"visit_date": {"value": "2026-12-01", "evidence": [{"quote": "x", "start": 0, "end": 1}]}},
    ],
    ids=["no-fields", "only-one-bad-field"],
)
def test_all_fields_dropped_still_returns_prefill_ready(
    endpoint: tuple[TestClient, _Upstream], fields: object
) -> None:
    client, upstream = endpoint
    upstream.response = _stream(_business(fields))
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "prefill_ready"
    assert data["dropped_fields"] == list(_FIELDS)
    assert all(data["fields"][name] == _NULL_FIELD for name in _FIELDS)
    assert data["backend_validation_required"] is True
    assert data["persisted"] is False


@pytest.mark.parametrize(
    ("schema_version", "workflow_version"),
    [
        ("clear-complaint.record-prefill.workflow.v0", schema.WORKFLOW_VERSION),
        (schema.SCHEMA_VERSION, "2025-01-01.record-prefill.1"),
        (None, schema.WORKFLOW_VERSION),
        (schema.SCHEMA_VERSION, 4),
    ],
    ids=["schema", "workflow", "schema-missing", "workflow-type"],
)
def test_version_mismatch_is_rejected(
    endpoint: tuple[TestClient, _Upstream], schema_version: object, workflow_version: object
) -> None:
    client, upstream = endpoint
    upstream.response = _stream(
        _business(schema_version=schema_version, workflow_version=workflow_version)
    )
    _assert_error(
        client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}),
        ErrorCode.AGENTARTS_DRAFT_INVALID,
    )
    assert len(upstream.calls) == 1


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        ("INVALID_RECORD_TEXT", ErrorCode.RECORD_PREFILL_TEXT_REJECTED),
        ("INVALID_MODEL_OUTPUT", ErrorCode.RECORD_PREFILL_OUTPUT_INVALID),
        ("MODEL_UNAVAILABLE", ErrorCode.RECORD_PREFILL_MODEL_UNAVAILABLE),
        # 平台给了契约外的码：协议不合规，不猜它的含义
        ("SOMETHING_ELSE", ErrorCode.AGENTARTS_DRAFT_INVALID),
    ],
    ids=["text", "model-output", "model-unavailable", "unknown"],
)
def test_business_failure_maps_to_its_own_code(
    endpoint: tuple[TestClient, _Upstream], error_code: str, expected: ErrorCode
) -> None:
    client, upstream = endpoint
    upstream.response = _stream(
        _business(
            status="failed",
            error_code=error_code,
            error={"code": error_code, "message": _PRIVATE},
        )
    )
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    _assert_error(response, expected)
    assert error_code not in response.json()["message"]


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (_frame("error", detail=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (b"event: error\n\n", ErrorCode.AGENTARTS_UNAVAILABLE),
        (_frame("workflow_error", detail=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business(), code=2, desc="failed") + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business(), code=True) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business(), error_code=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business()) + _finished(_business()) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_frame("message", content=_PRIVATE) + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business()) + b"data: not-json\n\n" + _END, ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business()) + b"data: \xff\n\n", ErrorCode.AGENTARTS_UNAVAILABLE),
        (_finished(_business()).rstrip(b"\n") + b"\n", ErrorCode.AGENTARTS_UNAVAILABLE),
        (_frames(" \n"), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames(None), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames(f"not-json {_PRIVATE}"), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames("[1, 2]"), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames('"just a string"'), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames(_business(status="weird")), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (_frames(_business(fields=["内科"])), ErrorCode.AGENTARTS_DRAFT_INVALID),
        (
            _frames(_business(status="failed", error_code=None)),
            ErrorCode.AGENTARTS_DRAFT_INVALID,
        ),
        (
            _frames(_business(status="failed", error_code=7)),
            ErrorCode.AGENTARTS_DRAFT_INVALID,
        ),
    ],
    ids=[
        "error-event",
        "named-error-event",
        "workflow-error-event",
        "non-success-terminal",
        "boolean-code",
        "terminal-error-code",
        "duplicate-terminal",
        "missing-terminal",
        "no-terminal",
        "malformed-frame",
        "invalid-utf8",
        "truncated-frame",
        "blank-content",
        "null-content",
        "non-json-content",
        "array-content",
        "string-content",
        "unknown-status",
        "fields-not-object",
        "failed-without-code",
        "failed-with-numeric-code",
    ],
)
def test_unusable_streams_never_return_platform_content(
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
    ("setting", "value"),
    [
        ("agentarts_record_prefill_url", ""),
        ("agentarts_record_prefill_api_key", ""),
        ("agentarts_record_prefill_url", "http://runtime.test/record-prefill"),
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


def test_disabled_switch_never_calls_upstream(
    endpoint: tuple[TestClient, _Upstream], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, upstream = endpoint
    monkeypatch.setattr(get_settings(), "agentarts_record_prefill_enabled", False)
    response = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD})
    _assert_error(response, ErrorCode.RECORD_PREFILL_DISABLED)
    assert response.json()["message"] == "病例结构化预填未启用"
    assert not upstream.calls


def test_switch_defaults_to_off() -> None:
    assert Settings.model_fields["agentarts_record_prefill_enabled"].default is False


def test_anonymous_or_bad_token_never_calls_upstream(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    for headers in ({}, {"Authorization": "Bearer synthetic-invalid"}):
        response = client.post(_PATH, headers=headers, json={"record_text": _RECORD})
        _assert_error(response, ErrorCode.UNAUTHORIZED)
    assert not upstream.calls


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
        chunks = [_finished(_business())]
        error = ErrorCode.AGENTARTS_TIMEOUT
    stream = _Source(chunks, stall=True)
    upstream.response = httpx.Response(200, headers=_SSE_HEADERS, stream=stream)
    _assert_error(client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}), error)
    assert stream.closed
    assert len(upstream.calls) == 1
