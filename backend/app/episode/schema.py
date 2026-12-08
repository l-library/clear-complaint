"""问诊域的请求与响应模型，字段与命名照 docs/api.md 第 2、5 节。"""

from typing import Literal

from pydantic import BaseModel, field_validator


class CreateEpisodeRequest(BaseModel):
    complaint: str
    city_code: str | None = None
    # 显式带上的病例（docs/api.md 5.1）：1~5 个、正整数、不可重复。
    # 省略或 null 表示按近 12 个月自动选材，空列表表示这次明确一份都不带
    case_ids: list[int] | None = None

    @field_validator("case_ids")
    @classmethod
    def _check_case_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if len(value) > 5:
            raise ValueError("case_ids 最多 5 个病例 id")
        if any(case_id <= 0 for case_id in value):
            raise ValueError("case_ids 须为正整数")
        if len(set(value)) != len(value):
            raise ValueError("case_ids 不能重复")
        return value


class AnswerRequest(BaseModel):
    """一条回答原文（issue #23 契约第 3 节）：question_id 为 null 表示结果后主动补充。"""

    question_id: str | None = None
    action: str
    text: str = ""


class EpisodeSummary(BaseModel):
    id: int
    status: str
    created_at: str
    saved_at: str | None
    complaint_excerpt: str
    triage: str | None
    triage_label: str | None
    department_primary: str | None
    degraded: bool


class EpisodeOut(BaseModel):
    id: int
    status: str
    created_at: str
    saved_at: str | None
    expires_at: str
    complaint_text: str
    revision: int = 0


class EpisodeTurn(BaseModel):
    """对话流一条（审计问题 7）：追问回答或结果后补充。

    `question` 是当时的追问原文，结果后补充为 `null`；`revision` 是这条
    补充推出的结果版本（问诊追问不产生结果，恒为 `null`），对话流据此把
    气泡和对应的结果版本对齐。
    """

    kind: Literal["clarify", "supplement"]
    question: str | None
    action: Literal["answer", "unknown", "skip"]
    text: str
    revision: int | None = None


class EpisodeDetail(BaseModel):
    episode: EpisodeOut
    normalized: dict[str, object]
    self_attribution: str | None
    env: dict[str, object] | None
    clarify: dict[str, object] | None
    result: dict[str, object] | None
    gate: dict[str, object] | None
    # 对话流（审计问题 7）：回答台账还原的追问/补充记录，按时间正序
    turns: list[EpisodeTurn] = []
    profile_snapshot: dict[str, object]
    # 结果修订历史（issue #23）：保留最近十版供回看
    result_history: list[dict[str, object]] = []
    disclaimer: str
    # 删空通知文案（N1b）：仅 gate.no_conclusion 时非空，前端不再镜像后端文案
    no_conclusion_notice: str | None = None
    # 没听懂终态通知文案（PR-C）：仅 gate.not_understood 时非空，供历史重开补回通知卡
    not_understood_notice: str | None = None
    # 补充失败通知文案：仅 gate.supplement_failed 时非空，当前结果仍是上一次
    # 已核验版本
    supplement_failed_notice: str | None = None
    # 归档时是否已建提醒（api.md 5.7）：保存行只在它为 true 时提提醒
    reminder_created: bool = False
    # 平台审计值：平台回显的 request_id 与 workflow_version，仅供排查与复核，
    # 前端不渲染；没有调过平台的问诊与老数据为 null
    audit: dict[str, str] | None = None


class PageData(BaseModel):
    records: list[EpisodeSummary]
    total: int
    page: int
    size: int
