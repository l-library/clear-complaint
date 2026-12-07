from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用配置。所有字段都能被同名大写环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "清诉 ClearComplaint API"
    # 本地默认指向 docker-compose 里的 Postgres；生产由环境变量注入
    database_url: str = (
        "postgresql+asyncpg://clear_complaint:clear_complaint@localhost:5432/clear_complaint"
    )

    # 认证。jwt_secret 生产必须注入，本地与 CI 用开发默认值跑测试
    jwt_secret: str = "dev-only-jwt-secret-0123456789abcdef"
    access_token_seconds: int = 2 * 60 * 60
    refresh_token_days: int = 30

    # AgentArts Bearer Key 工作流。Key 只经环境变量注入，永不入库
    agentarts_profile_intake_url: str = ""
    agentarts_followup_supplement_url: str = ""
    agentarts_triage_url: str = ""
    agentarts_daily_companion_url: str = ""
    agentarts_profile_intake_api_key: str = ""
    agentarts_followup_supplement_api_key: str = ""
    agentarts_triage_api_key: str = ""
    # issue #96：体征与近 7 天设备聚合进 Triage 请求（request.v2 的 observations）。
    # 默认开启：平台已放行该字段并确认数值可影响档位与科室（docs/vitals-evidence.md
    # 是模型层证据）。置 false 是应急开关，关闭时请求与接入前逐字节相同；
    # 平台数值规则仍由后端本地执行（app/agent/vitals.py），不受此开关影响
    agentarts_triage_observations: bool = True
    # issue #108：把当前账号已确认病例（近 12 个月、最多 5 条）作为 Triage 请求
    # 顶层 clinical_records 发送。默认开启：平台交接 2026-12-06.mainflow-io.6.issue108.1
    # 已签收该字段（真实探针 3/3 被接受：HTTP 200、draft_ready、三表
    # controlled_hashes 零漂移）。接受不等于已证明工作流会使用这些记录。置 false
    # 是应急开关：关闭或无合格病例时整个键不出现，请求与接入前逐字节相同
    agentarts_triage_clinical_records: bool = True
    agentarts_daily_companion_api_key: str = ""
    agentarts_invoke_mode: str = "published"
    agentarts_record_summary_url: str = ""
    agentarts_record_summary_api_key: str = ""
    # 病例结构化预填（issue #108 平台交接）：与上面的病历正文整理是两条独立工作流，
    # URL 与 Key 各自独立。默认关闭：关闭时不发任何平台请求，端点直接回 6001。
    # 开关只认环境变量，代码里不提供自动开启的判断
    agentarts_record_prefill_enabled: bool = False
    agentarts_record_prefill_url: str = ""
    agentarts_record_prefill_api_key: str = ""

    # 独立叙述子流（issue56 交接）：IAM AK/SK 签名，与上面 Bearer Key 工作流
    # 分开配置。AK/SK 或 URL 任一留空即视为未启用：不调用、不报错，本地与 CI
    # 行为与未接入前完全一致；Key 只经环境变量注入，永不入库
    agentarts_narrative_url: str = ""
    agentarts_narrative_ak: str = ""
    agentarts_narrative_sk: str = ""
    agentarts_narrative_security_token: str = ""

    # 进程内定时任务（用药提醒生成、超时、过期、未保存清理）。
    # 默认关闭：测试与 CI 不受后台写库影响；生产与本地演示经 .env 打开
    scheduler_enabled: bool = False

    # 导出包落盘目录。CI/测试不设；生产由环境变量注入
    export_dir: str = ""

    # 隐私政策版本与链接：GET /api/meta/privacy 返回，注册时校验 consent_version。
    # 默认使用已交付的前端站内说明页；部署可经环境变量覆盖或显式留空
    privacy_version: str = "2026-11-01"
    privacy_policy_url: str = "/#/pages/privacy/index?section=privacy"
    sensitive_policy_url: str = "/#/pages/privacy/index?section=sensitive"


@lru_cache
def get_settings() -> Settings:
    return Settings()
