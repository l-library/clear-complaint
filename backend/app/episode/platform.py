"""平台调用的薄适配层：隔离可替换点，测试在这里打桩。"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import uuid4

from app.agent.client import invoke_workflow
from app.agent.narrative_client import invoke_standalone_narrative


async def call_triage(
    business_request: Mapping[str, object], platform_session_id: str
) -> dict[str, object]:
    """每次调用用新会话 ID：实测复用同一会话跨不同问诊会得到 INVALID_REQUEST。"""
    return await invoke_workflow("triage", business_request, platform_session_id)


async def call_narrative(narrative_input: Mapping[str, object]) -> str:
    """独立叙述子流：N3 拒绝主响应叙述后的一次受控重发调用。

    会话 ID 在客户端内部按调用新建；query 的字节稳定序列化也在客户端。
    未配置（URL/AK/SK 留空）时这里不会被调用方触达。
    """
    return await invoke_standalone_narrative(narrative_input)


def fresh_session_id() -> str:
    return uuid4().hex
