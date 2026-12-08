"""提醒域的请求与响应模型，字段照 docs/api.md 第 10、2.13 节。"""

from pydantic import BaseModel, ConfigDict, Field


class ReminderItem(BaseModel):
    id: int
    kind: str
    due_at: str
    status: str
    title: str
    body: str | None
    snooze_count: int
    # 来源问诊主诉摘要；用药提醒没有来源，整个字段省略而不是给 null
    source_excerpt: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # 来源问诊 ID；前端据此直接打开原问诊。用药提醒同样省略。
    source_episode_id: int | None = Field(default=None, exclude_if=lambda value: value is None)


class ReminderGroups(BaseModel):
    medication: list[ReminderItem]
    followup: list[ReminderItem]
    recheck: list[ReminderItem]


class ReminderListData(BaseModel):
    groups: ReminderGroups
    pending_count: int


class ReminderRespond(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    # 仅 recheck 的 planned 接受改期：yyyy-MM-dd，上海时区今天到一年后
    due_date: str | None = None
    answers: dict[str, str] | None = None
    note: str | None = Field(default=None, max_length=200)


class FollowupAdvice(BaseModel):
    level: str
    text: str
    # 随访叙述：模型生成、N3 校验后返回；缺席为 null，不改变 level/text
    narrative: str | None = None


class SupplementOut(BaseModel):
    watch_for: list[str]
    prepare_idx: list[int]
    next_question: str


class ReminderBrief(BaseModel):
    id: int
    kind: str
    due_at: str
    title: str


class ReminderRespondData(BaseModel):
    status: str
    advice: FollowupAdvice | None = None
    supplement: SupplementOut | None = None
    # 随访回答建出的下一条提醒（clinic→复查、self_observe→复评）；其余为 null
    reminder: ReminderBrief | None = None
    due_at: str | None = None
