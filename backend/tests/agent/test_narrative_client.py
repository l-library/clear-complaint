"""独立叙述子流客户端测试：query 规范序列化、IAM 签名、SSE 终态与错误映射。

全部用 MockTransport 合成事件流与捕获请求；IAM AK/SK 用合成占位值，真实平台
调用待凭证后人工联调，不进 CI。
"""

import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient  # noqa: F401  仅确保应用可导入

from app.agent import narrative_client
from app.agent.narrative_client import (
    canonical_query,
    invoke_standalone_narrative,
    standalone_configured,
)
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.core.config import get_settings

NARRATIVE_URL = "https://narrative.test.cn-southwest-2.huaweicloud-agentarts.com/runtimes/agent-arts-synthetic/invocations"

# 合成五字段输入：字段形状对齐交接包 synthetic-narrative-input.json，值为测试自造
NARRATIVE_INPUT: dict[str, Any] = {
    "complaint_text": "合成主诉：昨晚开始嗓子疼",
    "answers": [{"answer_id": "a1", "question_id": "q1", "action": "answer", "text": "一天了"}],
    "history_context": {"consultations": [], "medications": []},
    "profile_snapshot": {"age": 35, "sex": "male", "conditions": [], "allergies": []},
    "draft": {
        "triage": "clinic",
        "department_primary": "呼吸内科",
        "department_secondary": None,
        "conditions": [
            {
                "name": "上呼吸道感染",
                "evidence": [{"doc_title": "共识", "section": "表现", "quote": "咽痛"}],
            }
        ],
    },
}


@pytest.fixture
def standalone_config(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "agentarts_narrative_url", NARRATIVE_URL)
    monkeypatch.setattr(settings, "agentarts_narrative_ak", "SYNTHETIC-AK")
    monkeypatch.setattr(settings, "agentarts_narrative_sk", "SYNTHETIC-SK")


def _finished_frame(text: str, *, response_key: str = "responseContent", code: int = 1) -> str:
    return json.dumps(
        {
            "event": "workflow_finished",
            "data": {"status": {"code": code}, "outputs": {response_key: text}},
        },
        ensure_ascii=False,
    )


def _transport(
    frames: list[str],
    status: int = 200,
    calls: list[httpx.Request] | None = None,
    delay: float = 0.0,
    per_call: bool = False,
) -> httpx.MockTransport:
    """合成事件流。per_call=True 时每次调用消耗一帧（顺序返回不同响应）。"""
    headers = {"content-type": "text/event-stream"}
    remaining = list(frames)

    async def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if delay:
            await asyncio.sleep(delay)
        served = remaining.pop(0) if per_call else None
        body = (
            f"data: {served}\n\n".encode()
            if per_call
            else "".join(f"data: {frame}\n\n" for frame in frames).encode()
        )
        return httpx.Response(status, headers=headers, content=body)

    return httpx.MockTransport(handler)


def _run_invoke(frames: list[str], **kwargs: Any) -> str:
    async def run() -> str:
        return await invoke_standalone_narrative(NARRATIVE_INPUT, **kwargs)

    return asyncio.run(run())


# ---- query 规范序列化：重试要求字节可复现 ----


def test_canonical_query_is_byte_stable() -> None:
    """同一输入不同构造顺序序列化结果字节相同：sort_keys 与构造顺序解耦。"""
    reordered = dict(reversed(list(NARRATIVE_INPUT.items())))
    assert canonical_query(NARRATIVE_INPUT) == canonical_query(reordered)
    # 两次序列化字节相同（重试原样重发的硬要求）
    assert canonical_query(NARRATIVE_INPUT) == canonical_query(NARRATIVE_INPUT)
    # 紧凑、非 ASCII 原样：中文不转义、无空白分隔
    assert "合成主诉" in canonical_query(NARRATIVE_INPUT)
    assert ", " not in canonical_query(NARRATIVE_INPUT)


def test_canonical_query_requires_exactly_five_fields() -> None:
    missing = {key: value for key, value in NARRATIVE_INPUT.items() if key != "draft"}
    with pytest.raises(ValueError):
        canonical_query(missing)
    extra = {**NARRATIVE_INPUT, "extra": 1}
    with pytest.raises(ValueError):
        canonical_query(extra)


def test_standalone_configured_requires_url_ak_sk(standalone_off: None) -> None:
    """任一留空即禁用：清零起步，逐项补齐验证门槛（不依赖环境配置）。"""
    assert standalone_configured() is False
    with pytest.MonkeyPatch.context() as patch:
        settings = get_settings()
        patch.setattr(settings, "agentarts_narrative_url", NARRATIVE_URL)
        assert standalone_configured() is False
        patch.setattr(settings, "agentarts_narrative_ak", "SYNTHETIC-AK")
        assert standalone_configured() is False
        patch.setattr(settings, "agentarts_narrative_sk", "SYNTHETIC-SK")
        assert standalone_configured() is True


def test_unconfigured_invoke_raises_unavailable(standalone_off: None) -> None:
    with pytest.raises(BizException) as excinfo:
        _run_invoke([])
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


# ---- IAM 签名：V11 头在场，无 Bearer，会话逐次新建 ----


def test_signs_with_iam_headers_not_bearer(standalone_config: None) -> None:
    calls: list[httpx.Request] = []
    _run_invoke([], transport=_transport([_finished_frame("合成叙述")], calls=calls))

    request = calls[0]
    headers = {key.lower(): value for key, value in request.headers.items()}
    authorization = headers["authorization"]
    # IAM V11 签名不以 Bearer 开头；SDK-HMAC-SHA256 是旧算法，不应出现
    assert authorization.startswith("V11-HMAC-SHA256 ")
    assert "Credential=SYNTHETIC-AK/" in authorization
    assert "cn-southwest-2" in authorization
    assert headers["x-sdk-date"]
    assert headers["x-sdk-content-sha256"] == "UNSIGNED-PAYLOAD"
    assert headers["accept"] == "text/event-stream"
    session_id = headers["x-hw-agentarts-session-id"]
    assert len(session_id) == 32
    int(session_id, 16)  # 32 位十六进制会话 ID


def test_request_body_is_the_canonical_query(standalone_config: None) -> None:
    calls: list[httpx.Request] = []
    _run_invoke([], transport=_transport([_finished_frame("合成叙述")], calls=calls))

    body = json.loads(calls[0].content.decode())
    expected = json.dumps(
        {"inputs": {"query": canonical_query(NARRATIVE_INPUT)}}, ensure_ascii=False
    ).encode()
    # 请求体字节级等于规范序列化的包装：重发即同一字节串
    assert calls[0].content == expected
    assert body["inputs"]["query"] == canonical_query(NARRATIVE_INPUT)


def test_fresh_session_and_resign_per_call(standalone_config: None) -> None:
    calls: list[httpx.Request] = []
    transport = _transport(
        [_finished_frame("第一条"), _finished_frame("第二条")], calls=calls, per_call=True
    )
    assert _run_invoke([], transport=transport) == "第一条"
    assert _run_invoke([], transport=transport) == "第二条"

    sessions = [
        {key.lower(): value for key, value in request.headers.items()}["x-hw-agentarts-session-id"]
        for request in calls
    ]
    assert sessions[0] != sessions[1]
    authorizations = [
        {key.lower(): value for key, value in request.headers.items()}["authorization"]
        for request in calls
    ]
    # 每次调用重新签名：会话头进了签名面，两次 Authorization 不同
    assert authorizations[0] != authorizations[1]


def test_security_token_header_only_when_configured(
    standalone_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "agentarts_narrative_security_token", "SYNTHETIC-TOKEN")
    calls: list[httpx.Request] = []
    _run_invoke([], transport=_transport([_finished_frame("合成叙述")], calls=calls))
    headers = {key.lower(): value for key, value in calls[0].headers.items()}
    assert headers["x-security-token"] == "SYNTHETIC-TOKEN"

    # 临时凭证留空时不得带安全令牌头
    monkeypatch.setattr(settings, "agentarts_narrative_security_token", "")
    calls.clear()
    _run_invoke([], transport=_transport([_finished_frame("合成叙述")], calls=calls))
    headers = {key.lower(): value for key, value in calls[0].headers.items()}
    assert "x-security-token" not in headers


def test_misconfigured_runtime_url_is_rejected(standalone_config: None) -> None:
    """地址把关：主分诊（Bearer）运行时地址或错误区域不得混进叙述位。"""
    settings = get_settings()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            settings,
            "agentarts_narrative_url",
            NARRATIVE_URL.replace("cn-southwest-2", "cn-north-4"),
        )
        with pytest.raises(BizException) as excinfo:
            _run_invoke([])
        assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE

        patch.setattr(settings, "agentarts_narrative_url", "https://narrative.test/invocations")
        with pytest.raises(BizException):
            _run_invoke([])


# ---- SSE 终态判定：HTTP 200 不等于成功 ----


def test_success_terminal_returns_text_directly(standalone_config: None) -> None:
    """responseContent 直接是中文叙述文本，不再包一层 JSON。"""
    frames = [
        json.dumps({"event": "workflow_started"}),
        json.dumps({"event": "message", "data": {"content": "模型中间正文，忽略"}}),
        _finished_frame("建议先自我观察，注意休息。"),
        json.dumps({"event": "end"}),
    ]
    assert _run_invoke([], transport=_transport(frames)) == "建议先自我观察，注意休息。"


def test_response_content_alias_is_accepted(standalone_config: None) -> None:
    frame = _finished_frame("别名也认", response_key="response_content")
    assert _run_invoke([], transport=_transport([frame])) == "别名也认"


def test_platform_error_event_maps_unavailable(standalone_config: None) -> None:
    frames = [json.dumps({"event": "workflow_started"}), json.dumps({"event": "error", "data": {}})]
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport(frames))
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_terminal_status_not_success_maps_unavailable(standalone_config: None) -> None:
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport([_finished_frame("文本", code=2)]))
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_stream_without_success_terminal_maps_unavailable(standalone_config: None) -> None:
    frames = [json.dumps({"event": "workflow_started"}), json.dumps({"event": "end"})]
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport(frames))
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_empty_narrative_text_maps_unavailable(standalone_config: None) -> None:
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport([_finished_frame("  ")]))
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_http_error_status_mapping(standalone_config: None) -> None:
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport([], status=429))
    assert excinfo.value.code == ErrorCode.AGENTARTS_THROTTLED

    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport([], status=500))
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_wrong_content_type_maps_unavailable(standalone_config: None) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/json"}, content=b"{}")

    async def run() -> None:
        await invoke_standalone_narrative(NARRATIVE_INPUT, transport=httpx.MockTransport(handler))

    with pytest.raises(BizException) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == ErrorCode.AGENTARTS_UNAVAILABLE


def test_timeout_maps_to_agentarts_timeout(
    standalone_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """慢重试必须按时长切断：超时折 4002，由调用方落成叙述缺席。"""
    monkeypatch.setattr(narrative_client, "TIMEOUT_SECONDS", 0.05)
    with pytest.raises(BizException) as excinfo:
        _run_invoke([], transport=_transport([], delay=0.5))
    assert excinfo.value.code == ErrorCode.AGENTARTS_TIMEOUT
