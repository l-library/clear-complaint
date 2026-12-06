"""病例结构化预填的请求与响应模型（issue #108 平台交接 2026-12-06）。

平台字段名只在平台层出现：对外一律用项目字段名（`medical_institution` 变
`institution`，`original_treatment` 变 `original_management`）。响应只回传
quote 字面量，不回传 start/end —— 下标基于 Unicode 码点，前端按 UTF-16 切分会错位。
"""

from typing import Literal
from unicodedata import category

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 版本闸门只放行这两对 (schema_version, workflow_version)，不按前缀或号段放开：v2 允许
# value 被改写/纠错/归一化，v1 的 value 必须能在原文里切出来，证据规则不同，必须分流
SCHEMA_VERSION_V1 = "clear-complaint.record-prefill.workflow.v1"
WORKFLOW_VERSION_V1 = "2026-12-06.record-prefill.4"
SCHEMA_VERSION_V2 = "clear-complaint.record-prefill.workflow.v2"
WORKFLOW_VERSION_V2 = "2026-12-06.record-prefill.5"
PREFILL_WORKFLOWS: dict[str, str] = {
    SCHEMA_VERSION_V1: WORKFLOW_VERSION_V1,
    SCHEMA_VERSION_V2: WORKFLOW_VERSION_V2,
}
MAX_RECORD_TEXT = 5000
MAX_EVIDENCE = 8

# 平台字段名 → 对外字段名，顺序即平台契约里的八字段顺序（也是 dropped_fields 的顺序）
FIELD_NAMES: dict[str, str] = {
    "visit_date": "visit_date",
    "medical_institution": "institution",
    "department": "department",
    "chief_complaint": "chief_complaint",
    "medical_history": "medical_history",
    "examinations": "examinations",
    "original_diagnosis": "original_diagnosis",
    "original_treatment": "original_management",
}


def _has_substance(text: str) -> bool:
    """正文是否含实质性字符：空白与 Unicode `Cf`（U+200B、U+FEFF 等零宽字符）都不算。

    与档案域 `app/archive/service.py` 的 `_case_values` 同一口径（那边同样只把
    非空白、非 `Cf` 的字符算作病例内容）；就地实现，不为一个表达式新增共享模块。
    """
    return any(not char.isspace() and category(char) != "Cf" for char in text)


class RecordPrefillRequest(BaseModel):
    """正文直传：1–5000 个 Unicode 码点，允许开头一个 BOM 并由后端剥离。

    BOM 必须在发给平台之前剥掉：平台回报的 start/end 基于它收到的串，
    留着 BOM 会让所有切片整体错位一位。
    """

    model_config = ConfigDict(extra="forbid")

    record_text: str = Field(strict=True)

    @field_validator("record_text")
    @classmethod
    def normalize_record_text(cls, value: str) -> str:
        text = value.removeprefix("\ufeff")
        if not _has_substance(text):
            raise ValueError("正文不能全为空白或零宽字符")
        if "\x00" in text:
            raise ValueError("正文含有非法字符")
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("正文含有非法字符") from None
        if len(text) > MAX_RECORD_TEXT:
            raise ValueError("正文超长")
        return text


class PrefillFieldOut(BaseModel):
    """一个字段的对外形状。`quotes` 是原文片段，前端按字面展示、不做切片。"""

    value: str | None
    quotes: list[str]


class PrefillFieldsOut(BaseModel):
    visit_date: PrefillFieldOut
    institution: PrefillFieldOut
    department: PrefillFieldOut
    chief_complaint: PrefillFieldOut
    medical_history: PrefillFieldOut
    examinations: PrefillFieldOut
    original_diagnosis: PrefillFieldOut
    original_management: PrefillFieldOut


class RecordPrefillOut(BaseModel):
    """预填结果：字段可空，`dropped_fields` 区分「没提取到」与「校验拦截」。"""

    schema_version: str
    workflow_version: str
    status: Literal["prefill_ready"]
    fields: PrefillFieldsOut
    dropped_fields: list[str]
    backend_validation_required: bool
    persisted: bool
