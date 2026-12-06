"""档案域的请求与响应模型，字段照 docs/api.md 第 2.4–2.6、7–9 节。"""

from pydantic import BaseModel, ConfigDict, Field


class VitalOut(BaseModel):
    id: int
    kind: str
    measured_at: str
    height_cm: float | None
    weight_kg: float | None
    systolic: int | None
    diastolic: int | None
    pulse: int | None
    temperature_c: float | None
    spo2: int | None
    created_at: str


class VitalRequest(BaseModel):
    # kind 与字段的搭配由服务层按 kind 校验；这里先拒掉表外的键
    model_config = ConfigDict(extra="forbid")

    kind: str
    measured_at: str
    height_cm: float | None = None
    weight_kg: float | None = None
    systolic: int | None = None
    diastolic: int | None = None
    pulse: int | None = None
    temperature_c: float | None = None
    spo2: int | None = None


class VitalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    measured_at: str | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    systolic: int | None = None
    diastolic: int | None = None
    pulse: int | None = None
    temperature_c: float | None = None
    spo2: int | None = None


class VitalPage(BaseModel):
    records: list[VitalOut]
    total: int
    page: int
    size: int


class MedicationOut(BaseModel):
    id: int
    name: str
    dosage_text: str | None
    frequency_text: str | None
    kind: str
    started_on: str
    ended_on: str | None
    status: str
    created_at: str


class MedicationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    dosage_text: str | None = Field(default=None, max_length=40)
    frequency_text: str | None = Field(default=None, max_length=40)
    kind: str
    started_on: str
    ended_on: str | None = None


class MedicationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    dosage_text: str | None = Field(default=None, max_length=40)
    frequency_text: str | None = Field(default=None, max_length=40)
    ended_on: str | None = None
    status: str | None = None


class MedicationList(BaseModel):
    records: list[MedicationOut]


class MedicationPlanOut(BaseModel):
    id: int
    medication_id: int
    times: list[str]
    started_on: str
    ended_on: str | None
    status: str
    note: str | None
    created_at: str


class MedicationPlanRequest(BaseModel):
    medication_id: int
    times: list[str] = Field(min_length=1, max_length=4)
    started_on: str
    ended_on: str | None = None
    note: str | None = Field(default=None, max_length=200)


class MedicationPlanUpdate(BaseModel):
    times: list[str] | None = Field(default=None, min_length=1, max_length=4)
    started_on: str | None = None
    ended_on: str | None = None
    note: str | None = Field(default=None, max_length=200)
    status: str | None = None


class MedicationPlanList(BaseModel):
    records: list[MedicationPlanOut]


class ArchiveOverview(BaseModel):
    profile: dict[str, object] | None
    vitals: dict[str, object]
    trend_summary: dict[str, object]
    pending: dict[str, object]


class ArchiveTrend(BaseModel):
    triage_points: list[dict[str, object]]
    weight_points: list[dict[str, object]]
    bp_points: list[dict[str, object]]
    temperature_points: list[dict[str, object]]
    spo2_points: list[dict[str, object]]
    symptom_keywords: list[dict[str, object]]


class CaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visit_date: str | None = None
    institution: str | None = None
    department: str | None = None
    chief_complaint: str | None = None
    medical_history: str | None = None
    examinations: str | None = None
    original_diagnosis: str | None = None
    original_management: str | None = None


class CaseOut(CaseRequest):
    id: int
    created_at: str
    updated_at: str


class CasePage(BaseModel):
    records: list[CaseOut]
    total: int
    page: int
    size: int
