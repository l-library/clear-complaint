"""独立叙述子流的 IAM 调用客户端（docs/api-agentarts.md 16.3-v2 叙述段）。

主分诊运行时走 Bearer Key（client.py）；叙述子流是另一条运行时，鉴权是华为云
IAM AK/SK 签名：算法 V11-HMAC-SHA256、区域 cn-southwest-2、
X-Sdk-Content-Sha256: UNSIGNED-PAYLOAD，官方签名 SDK 2.0.7 原样 vendored 在
app/agent/iam_sdk/（字节级不改），每次调用重新签名、新会话 ID。职责边界与
client.py 相同——只管传输与终态判定：query 规范序列化、IAM 签名、SSE 终态
核对、错误映射（4001–4003）；返回文本的业务审查（N3 断言后校验）由调用方
执行，HTTP 200 不等于成功，缺少成功终态即本次调用未完成。

配置留空即禁用：URL / AK / SK 任一为空白时不发起调用（standalone_configured），
本地开发与 CI 行为与未接入前完全一致。AK/SK 只经环境变量注入，永不入库、
不进日志。

超时 10 秒（TIMEOUT_SECONDS）：叙述重试骑在最长可达数十秒的主调用之后，前端
SSE 总预算 65 秒，慢重试必须切断成叙述缺席而不是拖垮整条流；平台实测叙述
子流 3.8–19.6 秒，取 10 秒覆盖多数情况、保留流预算的完整主调用余量。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx

from app.agent.iam_sdk.apig_sdk import signer
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.core.config import get_settings

logger = logging.getLogger(__name__)

__all__ = [
    "TIMEOUT_SECONDS",
    "canonical_query",
    "invoke_standalone_narrative",
    "standalone_configured",
]

# 平台叙述子流的固定区域（交接包 IAM 契约）；URL 校验也按它把关
REGION = "cn-southwest-2"
# 独立重试的客户端总预算（见模块 docstring 的取值依据）
TIMEOUT_SECONDS = 10.0
# 响应体体积护栏：叙述 ≤600 字，事件流总量远小于此；异常大响应按失败处理
_MAX_RESPONSE_BYTES = 8_000_000

_QUERY_FIELDS = frozenset(
    {"complaint_text", "answers", "draft", "history_context", "profile_snapshot"}
)


def canonical_query(narrative_input: Mapping[str, object]) -> str:
    """五字段输入 → 规范 JSON 字符串（inputs.query 的内容）。

    sort_keys + 紧凑分隔符：键序与构造顺序无关，同一份输入序列化两次字节
    相同——重试必须原样重发同一 query，字节可复现是硬要求。字段集是封闭的
    五项，多字段或缺字段是调用方程序错误。
    """
    if not isinstance(narrative_input, Mapping) or set(narrative_input) != _QUERY_FIELDS:
        raise ValueError("narrative_input 必须且只能是叙述五字段")
    return json.dumps(
        narrative_input, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )


def standalone_configured() -> bool:
    """URL / AK / SK 全部非空才算启用；留空即静默禁用（不调用、不报错）。"""
    settings = get_settings()
    return bool(
        settings.agentarts_narrative_url
        and settings.agentarts_narrative_ak
        and settings.agentarts_narrative_sk
    )


def _unavailable(message: str) -> BizException:
    return BizException(ErrorCode.AGENTARTS_UNAVAILABLE, message)


def _check_runtime_url(url: str) -> None:
    """运行时地址把关：HTTPS、AgentArts 网关域、本区域、invocations 路径。

    挡住两类配置事故：把主分诊（Bearer）运行时地址填进叙述位，或区域不符——
    签名按 REGION 计算，域名却在别的区域必失败，早失败早排查。
    """
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise _unavailable("叙述子流运行时地址不合规")
    if not hostname.endswith(".huaweicloud-agentarts.com") or f".{REGION}." not in hostname:
        raise _unavailable("叙述子流运行时域名或区域不合规")
    if not parsed.path.endswith("/invocations"):
        raise _unavailable("叙述子流运行时地址不是 invocations 路径")


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _read_terminal(raw: str) -> str:
    """SSE 帧缓存解析：成功终态 workflow_finished 直接给出叙述正文。

    平台 error 事件、缺少成功终态、终态状态码非 1、正文缺失或空白都按本次
    调用未完成处理，不以 HTTP 200 代替成功。成功终态的 outputs.responseContent
    （兼容 response_content）就是中文叙述文本本身，不是再包裹一层的 JSON。
    """
    buffer: list[str] = []
    event_name = ""
    for line in raw.splitlines():
        stripped = line.rstrip("\r\n")
        if stripped.startswith("event:"):
            event_name = stripped[6:].strip()
        elif stripped.startswith("data:"):
            buffer.append(stripped[5:].lstrip())
        elif not stripped:
            if event_name in {"error", "workflow_error"}:
                raise _unavailable(f"平台事件异常: {event_name}")
            if not buffer:
                event_name = ""
                continue
            try:
                event: object = json.loads("\n".join(buffer))
            except json.JSONDecodeError:
                raise _unavailable("平台事件不是合法 JSON") from None
            buffer = []
            if not isinstance(event, dict):
                raise _unavailable("平台事件不是对象")
            kind = str(event.get("event", event_name))
            event_name = ""
            if kind in {"error", "workflow_error"}:
                raise _unavailable(f"平台事件异常: {kind}")
            if kind == "workflow_finished":
                terminal = _mapping(event.get("data"))
                status = _mapping(terminal.get("status"))
                if status.get("code") != 1:
                    raise _unavailable("叙述子流执行未成功")
                outputs = _mapping(terminal.get("outputs"))
                text = outputs.get("responseContent", outputs.get("response_content"))
                if not isinstance(text, str) or not text.strip():
                    raise _unavailable("叙述子流正文缺失或为空")
                return text
    raise _unavailable("响应流结束但未收到成功终态")


async def invoke_standalone_narrative(
    narrative_input: Mapping[str, object],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_seconds: float | None = None,
) -> str:
    """调用一次独立叙述子流，返回叙述正文；失败抛 BizException（4001–4003）。

    IAM AK/SK 签名（非 Bearer），每次调用新会话 ID、重新签名；签好的请求
    不跟随重定向（签名的 Authorization 与安全令牌绝不能流向跳转目标，
    httpx 默认即不跟随，这里显式依赖该默认）。返回的文本未经过任何业务
    校验，调用方必须自行过 N3。

    timeout_seconds 缺省沿用 TIMEOUT_SECONDS；随访叙述冷启动实测 10.1 秒，
    调用方要更大的预算时显式传入。
    """
    budget = TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    settings = get_settings()
    if not standalone_configured():
        raise _unavailable("叙述子流未配置")
    url = settings.agentarts_narrative_url
    _check_runtime_url(url)

    query = canonical_query(narrative_input)
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "X-Invoke-Mode": settings.agentarts_invoke_mode,
        "X-Sdk-Content-Sha256": "UNSIGNED-PAYLOAD",
        "x-hw-agentarts-session-id": uuid.uuid4().hex,
    }
    if settings.agentarts_narrative_security_token:
        headers["X-Security-Token"] = settings.agentarts_narrative_security_token
    body = json.dumps({"inputs": {"query": query}}, ensure_ascii=False)

    # vendored 签名 SDK 无类型标注（字节级不改），调用点就地豁免严格模式
    request = signer.HttpRequest("POST", url, headers, body)  # type: ignore[no-untyped-call]
    signing = signer.Signer(algorithm="V11-HMAC-SHA256", region_id=REGION)  # type: ignore[no-untyped-call]
    signing.Key = settings.agentarts_narrative_ak
    signing.Secret = settings.agentarts_narrative_sk
    signing.Sign(request)  # type: ignore[no-untyped-call]
    signed_headers: dict[str, str] = dict(request.headers)
    signed_body: bytes | str = request.body

    try:
        async with asyncio.timeout(budget):
            async with httpx.AsyncClient(
                transport=transport, timeout=httpx.Timeout(budget)
            ) as client:
                response = await client.post(
                    f"{request.scheme}://{request.host}{request.uri}",
                    headers=signed_headers,
                    content=signed_body,
                )
    except TimeoutError:
        raise BizException(ErrorCode.AGENTARTS_TIMEOUT) from None

    if response.status_code != 200:
        code = (
            ErrorCode.AGENTARTS_THROTTLED
            if response.status_code == 429
            else ErrorCode.AGENTARTS_UNAVAILABLE
        )
        raise BizException(code, f"平台 HTTP {response.status_code}")
    if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
        raise _unavailable("响应不是事件流")
    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise _unavailable("响应体超出体积上限")
    text = _read_terminal(response.content.decode("utf-8", errors="strict"))

    # 重试契约的最后一道保险：调用期间输入不得变化，query 必须字节可复现
    if canonical_query(narrative_input) != query:
        raise _unavailable("调用期间输入发生变化")
    return text
