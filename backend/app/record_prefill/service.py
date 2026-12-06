"""病例结构化预填的业务层：开关、平台业务失败的错误码映射、逐字段证据校验。

平台返回的每个字段都视为不可信：每段 evidence 必须能在**同一份正文**里按码点下标
切出同一段文字。任一字段的任一段不成立就只把该字段置空并记进 `dropped_fields`，
不清空其它字段 —— 「没提取到」和「校验拦截」对前端是两回事，全清空会把前者
也报成后者。全字段被丢时仍是 `prefill_ready`，原文有没有内容由调用方判断。
"""

from typing import TypeGuard

from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.core.config import get_settings
from app.record_prefill import platform, schema

# 平台业务失败的 error_code → 可区分的业务码；不认识的码按协议不合规处理
_FAILURE_CODES: dict[str, ErrorCode] = {
    "INVALID_RECORD_TEXT": ErrorCode.RECORD_PREFILL_TEXT_REJECTED,
    "INVALID_MODEL_OUTPUT": ErrorCode.RECORD_PREFILL_OUTPUT_INVALID,
    "MODEL_UNAVAILABLE": ErrorCode.RECORD_PREFILL_MODEL_UNAVAILABLE,
}


def _index(value: object) -> TypeGuard[int]:
    # bool 是 int 的子类：True/False 当下标必须当类型错误拒掉
    return isinstance(value, int) and not isinstance(value, bool)


def _encodable(text: str) -> bool:
    # 孤立代理会让统一响应体序列化失败，落成 500
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _quote(item: object, body: str) -> str | None:
    if not isinstance(item, dict):
        return None
    quote, start, end = item.get("quote"), item.get("start"), item.get("end")
    if not isinstance(quote, str) or not quote:
        return None
    if not _index(start) or not _index(end):
        return None
    if not 0 <= start < end <= len(body) or body[start:end] != quote:
        return None
    return quote


def _field(raw: object, body: str) -> schema.PrefillFieldOut | None:
    """返回 None 表示该字段被丢弃。"""
    if not isinstance(raw, dict) or "value" not in raw:
        return None
    value = raw["value"]
    if value is None:
        return schema.PrefillFieldOut(value=None, quotes=[])
    if not isinstance(value, str) or not value.strip() or not _encodable(value):
        return None
    evidence = raw.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= schema.MAX_EVIDENCE:
        return None
    quotes: list[str] = []
    for item in evidence:
        quote = _quote(item, body)
        if quote is None:
            return None
        quotes.append(quote)
    return schema.PrefillFieldOut(value=value, quotes=quotes)


def _fields(raw: dict[str, object], body: str) -> tuple[schema.PrefillFieldsOut, list[str]]:
    parsed: dict[str, schema.PrefillFieldOut] = {}
    dropped: list[str] = []
    for wire_name, api_name in schema.FIELD_NAMES.items():
        field = _field(raw.get(wire_name), body)
        if field is None:
            dropped.append(api_name)
        parsed[api_name] = field or schema.PrefillFieldOut(value=None, quotes=[])
    return schema.PrefillFieldsOut.model_validate(parsed), dropped


async def generate_prefill(record_text: str) -> schema.RecordPrefillOut:
    """开关关闭时抛 6001 且不发任何平台请求。"""
    if not get_settings().agentarts_record_prefill_enabled:
        raise BizException(ErrorCode.RECORD_PREFILL_DISABLED)
    wire = await platform.generate_record_prefill(record_text)
    if wire.status == "failed":
        raise BizException(
            _FAILURE_CODES.get(wire.error_code or "", ErrorCode.AGENTARTS_DRAFT_INVALID)
        )
    fields, dropped = _fields(wire.fields, record_text)
    return schema.RecordPrefillOut(
        schema_version=schema.SCHEMA_VERSION,
        workflow_version=schema.WORKFLOW_VERSION,
        status="prefill_ready",
        fields=fields,
        dropped_fields=dropped,
        # 本接口只做预填：字段一律待人工核对，且从落库（原文与结果都不入库）
        backend_validation_required=True,
        persisted=False,
    )
