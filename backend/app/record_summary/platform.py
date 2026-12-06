"""病历正文直传（#104）：仅返回成功终态中的文书草稿，不返回增量 token。"""

import asyncio
import json
from uuid import uuid4

import httpx

from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.common.sse import MAX_RESPONSE_BYTES, read_sse_lines
from app.core.config import get_settings

_TIMEOUT_SECONDS = 60.0
# 保留模块级名字：体积上限的用例按这个名字调小上限
_MAX_RESPONSE_BYTES = MAX_RESPONSE_BYTES
_ERROR_EVENTS = {"error", "exception", "workflow_error", "node_wait"}


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


async def _read_summary(response: httpx.Response) -> str:
    summary: str | None = None
    data: list[str] = []
    event_name: str | None = None
    async for line in read_sse_lines(response, max_bytes=_MAX_RESPONSE_BYTES):
        if line:
            field, _, value = line.partition(":")
            if field == "data":
                data.append(value.removeprefix(" "))
            elif field == "event":
                if event_name is not None:
                    raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
                event_name = value.removeprefix(" ")
            continue
        if not data and event_name is None:
            continue
        if event_name in _ERROR_EVENTS or not data:
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        event = _mapping(json.loads("\n".join(data)))
        kind = event.get("event", event_name)
        if (
            not isinstance(kind, str)
            or not kind
            or (event_name is not None and kind != event_name)
            or kind in _ERROR_EVENTS
        ):
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        data.clear()
        event_name = None
        if kind == "end":
            break
        if kind != "workflow_finished":
            continue
        if summary is not None:
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        terminal = _mapping(event.get("data"))
        status = _mapping(terminal.get("status"))
        code = status.get("code")
        if (
            type(code) is not int
            or code != 1
            or status.get("desc") != "succeeded"
            or terminal.get("error_code") not in (None, "", 0)
        ):
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        content = _mapping(terminal.get("outputs")).get("responseContent")
        if not isinstance(content, str) or not content.strip():
            raise BizException(ErrorCode.AGENTARTS_DRAFT_INVALID)
        content.encode("utf-8")  # Reject escaped lone surrogates before making a JSON response.
        summary = content
    if summary is None or data or event_name is not None:
        raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
    return summary


async def generate_record_summary(
    record_text: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    settings = get_settings()
    try:
        url = httpx.URL(settings.agentarts_record_summary_url)
        key = settings.agentarts_record_summary_api_key.strip()
        if (
            not key
            or url.scheme != "https"
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
            "X-Invoke-Mode": settings.agentarts_invoke_mode,
            "x-hw-agentarts-session-id": str(uuid4()),
        }
        payload = {"inputs": {"record_text": record_text, "query": "整理病历"}}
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
                raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE)
            return await _read_summary(response)
    except TimeoutError, httpx.TimeoutException:
        raise BizException(ErrorCode.AGENTARTS_TIMEOUT) from None
    except httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError:
        raise BizException(ErrorCode.AGENTARTS_UNAVAILABLE) from None
