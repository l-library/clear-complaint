"""门诊病例结构化预填工作流（issue #108）的调用缝，测试在这里打桩。

与 `record_summary` 是两条独立工作流，URL 与 Key 各自独立。本模块只负责传输、
SSE 终态判定与业务对象形状核对；证据校验、字段改名与错误码映射在 service。
平台在成功终态里用业务对象的 `status=failed` 表达业务失败（正文非法、模型输出
不可用、模型不可用），原生失败（超时、限流、异常）不承诺返回业务对象 ——
两条路径在这里就已分开，不会被合并成同一个错误。
"""

import asyncio
import json
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import httpx

from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.common.sse import MAX_RESPONSE_BYTES, read_sse_lines
from app.core.config import get_settings
from app.record_prefill import schema

_TIMEOUT_SECONDS = 60.0
_MAX_RESPONSE_BYTES = MAX_RESPONSE_BYTES
_QUERY = "结构化预填病例"
_ERROR_EVENTS = {"error", "exception", "workflow_error", "node_wait"}

PrefillStatus = Literal["prefill_ready", "failed"]


@dataclass(frozen=True)
class PrefillWire:
    """平台终态里的业务对象，只核对形状，字段内容一律视为不可信。"""

    status: PrefillStatus
    # 命中的 schema_version 决定字段该怎么校验：v1 与 v2 的证据规则不同，不能靠 value 猜
    schema_version: str
    fields: dict[str, object]
    error_code: str | None


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _unavailable() -> BizException:
    return BizException(ErrorCode.AGENTARTS_UNAVAILABLE)


def _invalid_output() -> BizException:
    # 平台说谎或换了协议：业务对象不合约，不是「暂时不可用」，重试无用
    return BizException(ErrorCode.AGENTARTS_DRAFT_INVALID)


async def _read_prefill(response: httpx.Response) -> PrefillWire:
    terminal: dict[str, object] | None = None
    data: list[str] = []
    event_name: str | None = None
    async for line in read_sse_lines(response, max_bytes=_MAX_RESPONSE_BYTES):
        if line:
            field, _, value = line.partition(":")
            if field == "data":
                data.append(value.removeprefix(" "))
            elif field == "event":
                if event_name is not None:
                    raise _unavailable()
                event_name = value.removeprefix(" ")
            continue
        if not data and event_name is None:
            continue
        if event_name in _ERROR_EVENTS or not data:
            raise _unavailable()
        event = _mapping(json.loads("\n".join(data)))
        kind = event.get("event", event_name)
        if (
            not isinstance(kind, str)
            or not kind
            or (event_name is not None and kind != event_name)
            or kind in _ERROR_EVENTS
        ):
            raise _unavailable()
        data.clear()
        event_name = None
        if kind == "end":
            break
        if kind != "workflow_finished":
            continue
        if terminal is not None:
            raise _unavailable()
        terminal = _mapping(event.get("data"))
    if terminal is None or data or event_name is not None:
        raise _unavailable()
    return _business_object(terminal)


def _business_object(terminal: dict[str, object]) -> PrefillWire:
    status = _mapping(terminal.get("status"))
    code = status.get("code")
    if (
        type(code) is not int
        or code != 1
        or status.get("desc") != "succeeded"
        or terminal.get("error_code") not in (None, "", 0)
    ):
        raise _unavailable()
    content = _mapping(terminal.get("outputs")).get("responseContent")
    if not isinstance(content, str) or not content.strip():
        raise _invalid_output()
    try:
        result: object = json.loads(content)
    except json.JSONDecodeError:
        raise _invalid_output() from None
    if not isinstance(result, dict):
        raise _invalid_output()
    payload = _mapping(result)
    schema_version = payload.get("schema_version")
    if not isinstance(schema_version, str) or schema_version not in schema.PREFILL_WORKFLOWS:
        # 不认识的 schema 意味着不知道这批字段该按哪套证据规则校验：平台输出不可用，
        # 与「已知 schema 但 workflow 版本对不上」的协议错误分开报
        raise BizException(ErrorCode.RECORD_PREFILL_OUTPUT_INVALID)
    if payload.get("workflow_version") != schema.PREFILL_WORKFLOWS[schema_version]:
        raise _invalid_output()
    business_status = payload.get("status")
    if business_status == "failed":
        error_code = payload.get("error_code")
        if not isinstance(error_code, str) or not error_code:
            raise _invalid_output()
        return PrefillWire(
            status="failed", schema_version=schema_version, fields={}, error_code=error_code
        )
    if business_status != "prefill_ready":
        raise _invalid_output()
    fields = payload.get("fields")
    if not isinstance(fields, dict):
        raise _invalid_output()
    return PrefillWire(
        status="prefill_ready",
        schema_version=schema_version,
        fields=_mapping(fields),
        error_code=None,
    )


async def generate_record_prefill(
    record_text: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> PrefillWire:
    settings = get_settings()
    try:
        url = httpx.URL(settings.agentarts_record_prefill_url)
        key = settings.agentarts_record_prefill_api_key.strip()
        if (
            not key
            or url.scheme != "https"
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise _unavailable()
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
            "X-Invoke-Mode": settings.agentarts_invoke_mode,
            "x-hw-agentarts-session-id": str(uuid4()),
        }
        payload = {"inputs": {"query": _QUERY, "record_text": record_text}}
        async with (
            asyncio.timeout(_TIMEOUT_SECONDS),
            httpx.AsyncClient(
                transport=transport,
                timeout=_TIMEOUT_SECONDS,
                verify=True,
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream("POST", url, headers=headers, json=payload) as response,
        ):
            if response.status_code == 429:
                raise BizException(ErrorCode.AGENTARTS_THROTTLED)
            if (
                not response.is_success
                or response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                != "text/event-stream"
                or response.headers.get("Content-Encoding", "identity").strip().lower()
                != "identity"
            ):
                raise _unavailable()
            return await _read_prefill(response)
    except TimeoutError, httpx.TimeoutException:
        raise BizException(ErrorCode.AGENTARTS_TIMEOUT) from None
    except httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError:
        raise _unavailable() from None
