"""病例结构化预填（docs/api.md 第 18 节）。平台一律离线注入，不打真平台。

证据校验是本域唯一的静默失效点：v1 要求每个字段的每段 evidence 都能在同一份正文里
按下标切出同一段文字，任一段不成立只丢该字段；v2 放宽为「value 可以是改写过的原文，
坏锚点只丢那一条」。这里按字段逐个制造坏证据，断言「只丢一个字段」而不是整份结果。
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
from record_prefill import v2_samples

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
    schema_version: object = schema.SCHEMA_VERSION_V1,
    workflow_version: object = schema.WORKFLOW_VERSION_V1,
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


def test_v1_value_need_not_equal_its_quote(endpoint: tuple[TestClient, _Upstream]) -> None:
    # 证据规则只约束 quote 与原文：value 写成平台归一化后的样子是允许的，
    # 本轮没有、也不该凭空加一条「value 必须等于 quote」的限制
    client, upstream = endpoint
    fields = _extracted()
    fields["chief_complaint"] = {"value": "发热 3 天（自述）", "evidence": [_span("发热三天")]}
    upstream.response = _stream(_business(fields))
    data = client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}).json()["data"]
    assert data["fields"]["chief_complaint"] == {
        "value": "发热 3 天（自述）",
        "quotes": ["发热三天"],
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
        (schema.SCHEMA_VERSION_V1, "2025-01-01.record-prefill.1"),
        (schema.SCHEMA_VERSION_V1, schema.WORKFLOW_VERSION_V2),
        (schema.SCHEMA_VERSION_V1, 4),
        (schema.SCHEMA_VERSION_V2, schema.WORKFLOW_VERSION_V1),
        (schema.SCHEMA_VERSION_V2, "2025-01-01.record-prefill.1"),
        (schema.SCHEMA_VERSION_V2, None),
    ],
    ids=[
        "v1-unknown-workflow",
        "v1-with-v2-workflow",
        "workflow-type",
        "v2-with-v1-workflow",
        "v2-unknown-workflow",
        "v2-workflow-missing",
    ],
)
def test_known_schema_with_wrong_workflow_is_a_protocol_error(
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
    "schema_version",
    [
        "clear-complaint.record-prefill.workflow.v0",
        "clear-complaint.record-prefill.workflow.v3",
        "clear-complaint.record-prefill.workflow",
        None,
        4,
        ["clear-complaint.record-prefill.workflow.v2"],
    ],
    ids=["unknown-v0", "unknown-v3", "unknown-bare", "missing", "int", "list"],
)
def test_unknown_schema_rejects_the_output_as_unusable(
    endpoint: tuple[TestClient, _Upstream], schema_version: object
) -> None:
    # 认不出 schema 就不知道这批字段该按哪套证据规则校验：6003（输出不可用），不是猜版本
    client, upstream = endpoint
    upstream.response = _stream(_business(schema_version=schema_version))
    _assert_error(
        client.post(_PATH, headers=_auth(), json={"record_text": _RECORD}),
        ErrorCode.RECORD_PREFILL_OUTPUT_INVALID,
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


# --- schema v2：value 允许改写，evidence 降为可选锚点 -------------------------
#
# 两份真实 v2 响应（脱敏后原样落成 tests/record_prefill/v2_samples.py）走同一条产品
# 链路重放：平台声明的 value 与原文常常对不上字面（咽严→咽炎、口语→书面），
# 这正是 v2 契约要的，所以这些用例断言 value 逐字保留，而证据只影响附带的 quotes。


def _v2_fields() -> dict[str, object]:
    fields: dict[str, object] = json.loads(v2_samples.PAYLOAD_1)["fields"]
    return fields


def _v2_null_fields() -> dict[str, object]:
    # 键用平台侧的线上字段名（medical_institution/original_treatment），不是 API 名
    return {name: {"value": None, "evidence": []} for name in _v2_fields()}


def _v2_span(quote: str, body: str = v2_samples.RECORD_TEXT_1) -> dict[str, object]:
    start = body.index(quote)
    return {"quote": quote, "start": start, "end": start + len(quote)}


def _v2_stream(
    fields: object = None,
    *,
    status: str = "prefill_ready",
    error_code: object = None,
    schema_version: object = schema.SCHEMA_VERSION_V2,
    workflow_version: object = schema.WORKFLOW_VERSION_V2,
    ensure_ascii: bool = False,
) -> httpx.Response:
    return _stream(
        _business(
            _v2_fields() if fields is None else fields,
            status=status,
            error_code=error_code,
            schema_version=schema_version,
            workflow_version=workflow_version,
            ensure_ascii=ensure_ascii,
        )
    )


def _v2_post(client: TestClient, record: str = v2_samples.RECORD_TEXT_1) -> httpx.Response:
    response: httpx.Response = client.post(_PATH, headers=_auth(), json={"record_text": record})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response


def _v2_expected(fields: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": "clear-complaint.record-prefill.workflow.v2",
        "workflow_version": "2026-12-06.record-prefill.5",
        "status": "prefill_ready",
        "fields": fields,
        "dropped_fields": [],
        "backend_validation_required": True,
        "persisted": False,
    }


_V2_EXPECTED_1 = _v2_expected(
    {
        "visit_date": {
            "value": "2026-12-01",
            "quotes": ["2026年12月1日就诊于合成医院内科"],
        },
        "institution": {"value": "合成医院", "quotes": ["合成医院"]},
        "department": {"value": "内科", "quotes": ["内科"]},
        "chief_complaint": {"value": "咽痛3天。", "quotes": ["主诉：咽痛3天"]},
        "medical_history": {
            "value": "咽痛3天，无呼吸困难。",
            "quotes": ["主诉：咽痛3天。无呼吸困难"],
        },
        "examinations": _NULL_FIELD,
        "original_diagnosis": {"value": "上呼吸道感染。", "quotes": ["原诊断：上呼吸道感染"]},
        "original_management": {"value": "休息并复诊。", "quotes": ["原处理：休息并复诊"]},
    }
)

_V2_EXPECTED_2 = _v2_expected(
    {
        "visit_date": _NULL_FIELD,
        "institution": {"value": "市一", "quotes": ["后来去市一看的"]},
        "department": _NULL_FIELD,
        "chief_complaint": {
            "value": "咽痛3～4天，伴低热，无呼吸困难。",
            "quotes": ["嗓子疼了有三四天了吧，还有点低烧，没有喘不过气"],
        },
        "medical_history": {
            "value": "咽痛3～4天，伴低热，无呼吸困难。",
            "quotes": ["嗓子疼了有三四天了吧，还有点低烧，没有喘不过气"],
        },
        "examinations": _NULL_FIELD,
        "original_diagnosis": {"value": "急性咽炎", "quotes": ["大夫说是急性咽严"]},
        "original_management": {
            "value": "嘱多休息，未嘱自行加药。",
            "quotes": ["叫我多休息，没让我自己加药"],
        },
    }
)


@pytest.mark.parametrize(
    ("record", "payload", "expected"),
    [
        (v2_samples.RECORD_TEXT_1, v2_samples.PAYLOAD_1, _V2_EXPECTED_1),
        (v2_samples.RECORD_TEXT_2, v2_samples.PAYLOAD_2, _V2_EXPECTED_2),
    ],
    ids=["call1", "call2"],
)
def test_v2_real_responses_keep_rewritten_values(
    endpoint: tuple[TestClient, _Upstream],
    record: str,
    payload: str,
    expected: dict[str, object],
) -> None:
    # 只证明契约与证据规则，不证明医学语义：value 对不对由人工核对
    client, upstream = endpoint
    body = json.loads(payload)
    assert body["schema_version"] == schema.SCHEMA_VERSION_V2
    assert body["workflow_version"] == schema.WORKFLOW_VERSION_V2
    upstream.response = _v2_stream(body["fields"])
    response = client.post(_PATH, headers=_auth(), json={"record_text": record})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()["data"]
    assert data == expected
    # 预填不落库、必须人工核对；下标不外泄
    assert data["persisted"] is False
    assert data["backend_validation_required"] is True
    assert "start" not in json.dumps(data) and "evidence" not in json.dumps(data)
    (request,) = upstream.calls
    assert request.method == "POST"
    assert json.loads(request.content) == {"inputs": {"query": _QUERY, "record_text": record}}


@pytest.mark.parametrize("anchor", ["absent", "empty"], ids=["absent", "empty-list"])
def test_v2_value_survives_without_any_anchor(
    endpoint: tuple[TestClient, _Upstream], anchor: str
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["chief_complaint"] = (
        {"value": "咽痛3天。"} if anchor == "absent" else {"value": "咽痛3天。", "evidence": []}
    )
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # 没有锚点就没有来源可显示：quotes 为空，但字段不算坏、不进 dropped_fields
    assert data["fields"]["chief_complaint"] == {"value": "咽痛3天。", "quotes": []}
    assert data["dropped_fields"] == []
    assert data["fields"]["department"] == {"value": "内科", "quotes": ["内科"]}


_V2_QUOTE = "主诉：咽痛3天"

_V2_BAD_ANCHORS: list[object] = [
    # end 越过正文末尾
    {"quote": _V2_QUOTE, "start": 29, "end": 999},
    # 切出来的字与 quote 对不上
    {"quote": "主诉：咽痛4天", "start": 29, "end": 36},
    # 负下标：不拦的话 body[-2:] 会切出正文末尾
    {"quote": v2_samples.RECORD_TEXT_1[-2:], "start": -2, "end": len(v2_samples.RECORD_TEXT_1)},
    # 反序
    {"quote": _V2_QUOTE, "start": 36, "end": 29},
    # 空跨度
    {"quote": "主", "start": 29, "end": 29},
    # bool 是 int 子类
    {"quote": _V2_QUOTE, "start": True, "end": 36},
    {"quote": _V2_QUOTE, "start": 29, "end": False},
    # 浮点下标
    {"quote": _V2_QUOTE, "start": 29.0, "end": 36},
    # quote 不是字符串 / 是空串
    {"quote": 1, "start": 29, "end": 36},
    {"quote": "", "start": 29, "end": 36},
    # 缺键 / 证据项不是对象
    {"quote": _V2_QUOTE, "start": 29},
    _V2_QUOTE,
    None,
]
_V2_BAD_ANCHOR_IDS = [
    "end-past-body",
    "quote-mismatch",
    "negative-index",
    "reversed-span",
    "empty-span",
    "boolean-start",
    "boolean-end",
    "float-index",
    "non-string-quote",
    "empty-quote",
    "missing-end",
    "item-not-object",
    "item-null",
]


@pytest.mark.parametrize("anchor", _V2_BAD_ANCHORS, ids=_V2_BAD_ANCHOR_IDS)
def test_v2_bad_anchor_costs_only_the_anchor(
    endpoint: tuple[TestClient, _Upstream], anchor: object
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["chief_complaint"] = {"value": "咽痛3天。", "evidence": [anchor]}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # 坏锚点只意味着「说不出这段改写后的 value 来自哪儿」，value 照样是可用预填
    assert data["fields"]["chief_complaint"] == {"value": "咽痛3天。", "quotes": []}
    assert data["dropped_fields"] == []
    assert data["fields"]["medical_history"] == {
        "value": "咽痛3天，无呼吸困难。",
        "quotes": ["主诉：咽痛3天。无呼吸困难"],
    }


@pytest.mark.parametrize("bad_first", [True, False], ids=["bad-then-good", "good-then-bad"])
def test_v2_mixed_anchors_keep_only_the_binding_ones(
    endpoint: tuple[TestClient, _Upstream], bad_first: bool
) -> None:
    client, upstream = endpoint
    good = _v2_span(_V2_QUOTE)
    bad = {"quote": _V2_QUOTE, "start": 29, "end": 999}
    fields = _v2_fields()
    fields["chief_complaint"] = {
        "value": "咽痛3天。",
        "evidence": [bad, good] if bad_first else [good, bad],
    }
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # 一段坏锚点不连坐同一字段里的好锚点
    assert data["fields"]["chief_complaint"] == {"value": "咽痛3天。", "quotes": [_V2_QUOTE]}
    assert data["dropped_fields"] == []


_V2_NON_BMP = "🧪发热三天，内科，急性咽炎。"


def test_v2_anchor_offsets_are_codepoints_not_utf16(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    start = _V2_NON_BMP.index("发热三天")
    # 非 BMP 字符在 UTF-16 里占两个码元：按 UTF-16 算出来的位置在码点坐标系里必然错位
    codepoint_anchor = {"quote": "发热三天", "start": start, "end": start + 4}
    utf16_anchor = {"quote": "发热三天", "start": start + 1, "end": start + 5}
    fields = _v2_null_fields()
    fields["chief_complaint"] = {"value": "发热三天", "evidence": [utf16_anchor, codepoint_anchor]}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client, _V2_NON_BMP).json()["data"]
    assert data["fields"]["chief_complaint"] == {"value": "发热三天", "quotes": ["发热三天"]}
    assert data["dropped_fields"] == []

    # 只有错位锚点时同样只丢锚点：value 不因此消失
    fields["chief_complaint"] = {"value": "发热三天", "evidence": [utf16_anchor]}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client, _V2_NON_BMP).json()["data"]
    assert data["fields"]["chief_complaint"] == {"value": "发热三天", "quotes": []}
    assert data["dropped_fields"] == []


def test_v2_iso_date_without_anchor_is_kept(endpoint: tuple[TestClient, _Upstream]) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["visit_date"] = {"value": "2026-02-28"}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # v2 的 visit_date 由自身格式兜住，不再依赖锚点
    assert data["fields"]["visit_date"] == {"value": "2026-02-28", "quotes": []}
    assert data["dropped_fields"] == []


@pytest.mark.parametrize(
    "value",
    [
        "2026-02-30",
        "2026-13-01",
        "2026-12-00",
        "2026年12月1日",
        "2026-12-01T08:00:00",
        "20261201",
        "2026-1-1",
        "２０２６-１２-０１",
    ],
    ids=[
        "day-out-of-range",
        "month-out-of-range",
        "day-zero",
        "chinese-format",
        "datetime",
        "no-separators",
        "unpadded",
        "fullwidth-digits",
    ],
)
def test_v2_invalid_date_drops_the_field(
    endpoint: tuple[TestClient, _Upstream], value: str
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    # 锚点再合法也救不回一个填不进日期框的 value
    fields["visit_date"] = {
        "value": value,
        "evidence": [_v2_span("2026年12月1日就诊于合成医院内科")],
    }
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    assert data["dropped_fields"] == ["visit_date"]
    assert data["fields"]["visit_date"] == _NULL_FIELD
    assert data["fields"]["department"] == {"value": "内科", "quotes": ["内科"]}


@pytest.mark.parametrize(
    "field",
    [
        {"value": 42, "evidence": []},
        {"value": "  ", "evidence": []},
        {"evidence": []},
        "咽痛3天。",
        {"value": "\ud800", "evidence": []},
    ],
    ids=["value-not-string", "blank-value", "missing-value", "field-not-object", "lone-surrogate"],
)
def test_v2_value_bounds_are_not_relaxed(
    endpoint: tuple[TestClient, _Upstream], field: object
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["chief_complaint"] = field
    upstream.response = _v2_stream(fields, ensure_ascii=True)
    data = _v2_post(client).json()["data"]
    # v2 只放宽「value 与原文是否同一段字」，不放宽类型、空白与可编码性
    assert data["dropped_fields"] == ["chief_complaint"]
    assert data["fields"]["chief_complaint"] == _NULL_FIELD
    assert data["fields"]["original_diagnosis"] == {
        "value": "上呼吸道感染。",
        "quotes": ["原诊断：上呼吸道感染"],
    }


@pytest.mark.parametrize("anchor", ["with-anchor", "without-anchor"])
def test_v2_nul_in_value_drops_the_field(
    endpoint: tuple[TestClient, _Upstream], anchor: str
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    # NUL 会跟着 value 原样展示、并可能进确认保存：整字段丢掉，不等人工核对才发现
    field: dict[str, object] = {"value": "咽痛\x003天。"}
    if anchor == "with-anchor":
        field["evidence"] = [_v2_span(_V2_QUOTE)]
    fields["chief_complaint"] = field
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # 锚点合不合法都不影响这条：含 NUL 的 value 不能下发给前端
    assert data["dropped_fields"] == ["chief_complaint"]
    assert data["fields"]["chief_complaint"] == _NULL_FIELD
    assert data["fields"]["original_diagnosis"] == {
        "value": "上呼吸道感染。",
        "quotes": ["原诊断：上呼吸道感染"],
    }


@pytest.mark.parametrize(
    "evidence",
    [{"quote": _V2_QUOTE, "start": 29, "end": 36}, _V2_QUOTE, 3, None],
    ids=["object", "string", "int", "null"],
)
def test_v2_illegal_evidence_container_drops_the_field(
    endpoint: tuple[TestClient, _Upstream], evidence: object
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["chief_complaint"] = {"value": "咽痛3天。", "evidence": evidence}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    # 缺席与 [] 才是「没有锚点」；容器类型错了仍是结构错误，与 v1 同一口径丢字段
    assert data["dropped_fields"] == ["chief_complaint"]
    assert data["fields"]["chief_complaint"] == _NULL_FIELD


def test_v2_more_than_eight_anchors_drops_the_field(
    endpoint: tuple[TestClient, _Upstream],
) -> None:
    client, upstream = endpoint
    fields = _v2_fields()
    fields["chief_complaint"] = {"value": "咽痛3天。", "evidence": [_v2_span("内科")] * 9}
    upstream.response = _v2_stream(fields)
    data = _v2_post(client).json()["data"]
    assert data["dropped_fields"] == ["chief_complaint"]
    assert data["fields"]["chief_complaint"] == _NULL_FIELD


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        ("INVALID_RECORD_TEXT", ErrorCode.RECORD_PREFILL_TEXT_REJECTED),
        ("INVALID_MODEL_OUTPUT", ErrorCode.RECORD_PREFILL_OUTPUT_INVALID),
        ("MODEL_UNAVAILABLE", ErrorCode.RECORD_PREFILL_MODEL_UNAVAILABLE),
        ("SOMETHING_ELSE", ErrorCode.AGENTARTS_DRAFT_INVALID),
    ],
    ids=["text", "model-output", "model-unavailable", "unknown"],
)
def test_v2_business_failure_maps_to_its_own_code(
    endpoint: tuple[TestClient, _Upstream], error_code: str, expected: ErrorCode
) -> None:
    client, upstream = endpoint
    upstream.response = _v2_stream(
        fields={},
        status="failed",
        error_code=error_code,
    )
    response = client.post(_PATH, headers=_auth(), json={"record_text": v2_samples.RECORD_TEXT_1})
    _assert_error(response, expected)


def test_v2_gates_never_call_upstream(
    endpoint: tuple[TestClient, _Upstream], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, upstream = endpoint
    body = {"record_text": v2_samples.RECORD_TEXT_1}
    # 多余输入（含想覆盖 query 的键）在入口就被挡掉
    response = client.post(_PATH, headers=_auth(), json={**body, "query": "other"})
    _assert_error(response, ErrorCode.INVALID_PARAM)
    # 匿名
    _assert_error(client.post(_PATH, headers={}, json=body), ErrorCode.UNAUTHORIZED)
    # 开关关闭
    monkeypatch.setattr(get_settings(), "agentarts_record_prefill_enabled", False)
    _assert_error(client.post(_PATH, headers=_auth(), json=body), ErrorCode.RECORD_PREFILL_DISABLED)
    assert not upstream.calls
