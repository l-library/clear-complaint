from pydantic import BaseModel, ConfigDict, Field, field_validator


class RecordSummaryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_text: str = Field(strict=True, min_length=1, max_length=5000)

    @field_validator("record_text")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("正文不能全为空白")
        return value


class RecordSummaryOut(BaseModel):
    summary: str = Field(description="待人工核对的文书草稿，不作为诊断、分诊、处方或医疗建议")
