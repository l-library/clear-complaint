"""问诊业务：创建、追问、生成、保存与事件流。

顺序照 docs/api.md 5.1：落记录 → 归一化 → 红旗判定 → 快照 → 澄清或生成。
红旗命中即短路急诊，不调模型；平台类错误（4001–4004）走兜底模板，
流仍以 done（degraded=true）结束；流式生成器内部消化异常，永不静默断流。
"""

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.account.models import Profile
from app.agent import (
    crisis,
    doc_titles,
    frozen,
    narrative,
    narrative_client,
    observations,
    population,
    redflag,
    vitals,
)
from app.agent.citation import Condition as CitationCondition
from app.agent.citation import verify as verify_citations
from app.agent.vocab import resolve as vocab_resolve
from app.archive import service as archive_service
from app.archive.models import Vital
from app.common.clock import SHANGHAI, format_shanghai, now_shanghai
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.core.config import get_settings
from app.daily import mock_watch
from app.db.session import get_session
from app.episode import compose, platform, v2
from app.episode.models import (
    STATUS_CLARIFYING,
    STATUS_FAILED,
    STATUS_GENERATING,
    STATUS_READY,
    STATUS_SAVED,
    Episode,
    IdempotencyKey,
)
from app.reminder import models as reminder_models
from app.reminder.service import create_episode_reminder

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 15
REPLAY_WAIT_SECONDS = 60
IDEMPOTENCY_WINDOW = timedelta(minutes=30)
# 断流遗留的 generating 多久算死掉：正常生成实测 15–30 秒，10 分钟留足余量。
# 客户端断开时由 fail_interrupted 当场收尾，这个阈值只兜进程重启这类收尾也丢的情况。
GENERATING_STALE_SECONDS = 600
# 收尾任务持引用：create_task 的返回值没人接会被 GC 掉，任务集合在完成时自清
_INTERRUPTED_TASKS: set[asyncio.Task[bool]] = set()
# PR-C：平台判 not_understood 且不发问时，后端兑底追问最多两轮，额度照记
NOT_UNDERSTOOD_FALLBACK_ROUNDS = 2
# 未听懂终态不算一次完成的问诊（PR-C 裁决）：不进近 90 天统计与档案列表。
# 口径按 gate.not_understood 标记；no_conclusion 是有价值的合法出口，不排除
NOT_UNDERSTOOD_TERMINAL = (
    func.coalesce(func.jsonb_extract_path_text(Episode.gate, "not_understood"), "false") != "true"
)
# 平台类错误：流内放行兜底结果而不是 error 事件（docs/api.md 12 节）
PLATFORM_ERROR_CODES = {
    int(ErrorCode.AGENTARTS_UNAVAILABLE),
    int(ErrorCode.AGENTARTS_TIMEOUT),
    int(ErrorCode.AGENTARTS_THROTTLED),
    int(ErrorCode.AGENTARTS_DRAFT_INVALID),
}

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def parse_idempotency_key(raw: str | None) -> str:
    """Idempotency-Key：UUID v4、长度 36（docs/api.md 1.6）。"""
    if raw is None:
        raise BizException(ErrorCode.INVALID_PARAM, "缺少 Idempotency-Key 请求头")
    try:
        key = UUID(raw)
    except ValueError:
        raise BizException(ErrorCode.INVALID_PARAM, "Idempotency-Key 须为 UUID v4") from None
    if key.version != 4:
        raise BizException(ErrorCode.INVALID_PARAM, "Idempotency-Key 须为 UUID v4")
    return str(key)


def _fingerprint(body: dict[str, object]) -> str:
    payload = json.dumps(body, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


async def _load_owned(session: AsyncSession, user_id: int, episode_id: int) -> Episode:
    """2004 不区分"不存在 / 已过期 / 不是本人的"：不泄露存在性。"""
    episode = await session.get(Episode, episode_id)
    if episode is None or episode.user_id != user_id:
        raise BizException(ErrorCode.EPISODE_NOT_FOUND)
    if episode.expires_at < now_shanghai():
        raise BizException(ErrorCode.EPISODE_NOT_FOUND)
    return episode


# ---- 幂等 ----


async def _resolve_idempotency(
    session: AsyncSession, user_id: int, key: str, fingerprint: str
) -> Episode | None:
    """同键同体在窗口内 → 已有问诊（重放）；同键不同体 → 2006；窗口外作废。"""
    row = await session.scalar(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
    )
    if row is None:
        return None
    if row.fingerprint != fingerprint:
        raise BizException(ErrorCode.IDEMPOTENCY_KEY_CONFLICT)
    if row.created_at < now_shanghai() - IDEMPOTENCY_WINDOW or row.episode_id is None:
        await session.delete(row)
        await session.commit()
        return None
    return await session.get(Episode, row.episode_id)


async def _register_idempotency(
    session: AsyncSession, user_id: int, key: str, fingerprint: str, episode_id: int
) -> None:
    session.add(
        IdempotencyKey(user_id=user_id, key=key, episode_id=episode_id, fingerprint=fingerprint)
    )
    try:
        await session.commit()
    except IntegrityError:
        # 并发同键：对端已注册，本请求按重放处理
        await session.rollback()


# ---- 创建 / 追问 / 跳过 / 重试 ----


def _check_complaint(complaint: str) -> str:
    text = complaint.strip()
    if not text:
        raise BizException(ErrorCode.COMPLAINT_EMPTY)
    if len(text) > 500:
        raise BizException(ErrorCode.COMPLAINT_TOO_LONG)
    return text


def _check_city_code(city_code: str | None) -> str | None:
    if city_code is None:
        return None
    if len(city_code) != 6 or not city_code.isdigit():
        raise BizException(ErrorCode.INVALID_PARAM, "city_code 须为 6 位行政区划码")
    return city_code


async def _require_profile(session: AsyncSession, user_id: int) -> Profile:
    profile = await session.scalar(select(Profile).where(Profile.user_id == user_id))
    if profile is None or profile.birth_date is None or profile.sex is None:
        raise BizException(ErrorCode.PROFILE_REQUIRED_MISSING)
    return profile


def _build_env(profile: Profile, city_code: str | None) -> dict[str, object] | None:
    """环境快照：M4 只有城市可用，天气接入后再补（不进本版生成模型）。"""
    code = city_code or profile.city_code
    if code is None:
        return None
    name = profile.city_name if code == profile.city_code else None
    return {
        "city_code": code,
        "city_name": name,
        "weather": None,
        "fetched_at": format_shanghai(now_shanghai()),
    }


async def _vital_hits(session: AsyncSession, user_id: int) -> list[vitals.VitalHit]:
    """最近 30 天的体征读数交给本地数值规则。

    查询本身也按窗口收窄，避免每类体征把整本档案拉回来；窗口的判定权仍在
    vitals.evaluate，这里只是同口径的取数。
    """
    now = now_shanghai()
    rows = (
        (
            await session.execute(
                select(Vital).where(
                    Vital.user_id == user_id,
                    Vital.measured_at >= now - vitals.WINDOW,
                )
            )
        )
        .scalars()
        .all()
    )
    readings = [
        vitals.Reading(
            kind=row.kind,
            measured_at=row.measured_at,
            systolic=row.systolic,
            diastolic=row.diastolic,
            pulse=row.pulse,
            temperature_c=(float(row.temperature_c) if row.temperature_c is not None else None),
            spo2=row.spo2,
        )
        for row in rows
    ]
    return vitals.evaluate(readings, now)


async def _triage_observations(
    session: AsyncSession, user_id: int, now: datetime
) -> dict[str, object] | None:
    """issue #96：最近 30 天体征 + 近 7 天设备日，交给 observations.build。

    设备日沿用每日小结的 mock_watch 合成序列（种子取用户 ID 与日期），同一
    用户同一天两条链路数字逐字节一致。取窗口内原始体征行而不是 _vital_hits
    的读数：BMI 还要用身高体重行。
    """
    rows = (
        (
            await session.execute(
                select(Vital).where(
                    Vital.user_id == user_id,
                    Vital.measured_at >= now - observations.VITALS_WINDOW,
                )
            )
        )
        .scalars()
        .all()
    )
    readings = [
        observations.Reading(
            kind=row.kind,
            measured_at=row.measured_at,
            height_cm=float(row.height_cm) if row.height_cm is not None else None,
            weight_kg=float(row.weight_kg) if row.weight_kg is not None else None,
            systolic=row.systolic,
            diastolic=row.diastolic,
            pulse=row.pulse,
            temperature_c=float(row.temperature_c) if row.temperature_c is not None else None,
            spo2=row.spo2,
        )
        for row in rows
    ]
    # 设备日按上海切日：当前唯一调用方传的是 now_shanghai()，这里把口径钉在代码上
    today = now.astimezone(SHANGHAI).date()
    device_days = [
        mock_watch.build_watch_data(user_id, today - timedelta(days=offset))
        for offset in range(observations.DEVICE_WINDOW_DAYS)
    ]
    return observations.build(readings, device_days, now)


def _vital_alert(hit: vitals.VitalHit) -> dict[str, object]:
    """gate 里的可审计记录：规则 id、测量时间与触发值（导出原样带出）。"""
    return {
        "rule_id": hit.rule_id,
        "name": hit.name,
        "kind": hit.kind,
        "measured_at": format_shanghai(hit.measured_at),
        "values": hit.values,
    }


def _is_supplement_round(episode: Episode) -> bool:
    """本轮是不是结果后的主动补充：契约里只有补充不带问题号（第 1 节）。"""
    ledger = episode.raw_answers
    if not isinstance(ledger, list) or not ledger:
        return False
    last = ledger[-1]
    return isinstance(last, dict) and last.get("question_id") is None


def _user_text(episode: Episode) -> str:
    """落库的用户原文：主诉加全部回答。出站前的本地安全检查重查这一份。"""
    return (
        episode.complaint_text
        + "，"
        + "；".join(str(row.get("text") or "") for row in (episode.raw_answers or []))
    )


def _vital_emergency(episode: Episode) -> bool:
    """已有数值体征定死的急诊结论：续轮的危机补充不得清空它。"""
    gate = episode.gate or {}
    return (
        isinstance(episode.result, dict)
        and episode.result.get("triage") == "emergency"
        and bool(gate.get("vital_alerts"))
    )


def _initial_gate(hits: list[redflag.Hit], vital_hits: list[vitals.VitalHit]) -> dict[str, object]:
    return {
        "red_flags": [{"rule_id": hit.rule_id, "name": hit.name} for hit in hits],
        "vital_alerts": [_vital_alert(hit) for hit in vital_hits],
        "citations_verified": 0,
        "citations_dropped": 0,
        "clarify_rounds": 0,
        "degraded": False,
        "fallback": False,
    }


def _platform_error(result: dict[str, object]) -> dict[str, object] | None:
    """提取平台业务体的错误标识（workflow.v2 的 error_code / error）。

    仅诊断用：成功响应 error_code 为空串、error 为 null，返回 None。
    """
    error_code = result.get("error_code")
    error = result.get("error")
    if not (isinstance(error_code, str) and error_code) and not isinstance(error, dict):
        return None
    platform_error: dict[str, object] = {}
    if isinstance(error_code, str) and error_code:
        platform_error["error_code"] = error_code
    if isinstance(error, dict):
        platform_error["code"] = error.get("code")
        platform_error["message"] = error.get("message")
        platform_error["retryable"] = bool(error.get("retryable"))
    return platform_error


async def create_episode(
    session: AsyncSession,
    user_id: int,
    complaint: str,
    city_code: str | None,
    case_ids: list[int] | None,
    key: str,
) -> tuple[Episode, bool]:
    """落记录并完成红旗判定。返回 (episode, fresh)。

    fresh=False 表示幂等命中，调用方走重放流。红旗命中在这里就把结论定死：
    status=ready，不调模型，事件流只负责播报。

    case_ids 是创建时显式选择带进本次问诊的病例：落库后重试、澄清轮与
    结果后补充都沿用这一批，不从请求参数重新取。None 表示没选，出站时自动
    选材；空列表表示这次明确一份都不带，出站不发也不查档案。病例不属于当前
    账号时按不存在返回 404，不泄露存在性。
    """
    text = _check_complaint(complaint)
    city = _check_city_code(city_code)
    # 排序后规范化：同一批病例的不同顺序不产生不同的幂等指纹。None（省略）
    # 与 []（明确不带）落进指纹是 null 与 [] 两种值，指纹不同：关掉开关后
    # 重试才会是一次新问诊，不会重放开启时问诊
    cases = sorted(case_ids) if case_ids is not None else None
    fingerprint = _fingerprint({"complaint": text, "city_code": city, "case_ids": cases})

    existing = await _resolve_idempotency(session, user_id, key, fingerprint)
    if existing is not None:
        return existing, False

    if cases:
        await archive_service.require_owned_cases(session, user_id, cases)

    profile = await _require_profile(session, user_id)
    hits = redflag.detect(text)
    vital_hits = await _vital_hits(session, user_id)
    crisis_hits = crisis.detect(text)

    episode = Episode(
        user_id=user_id,
        status=STATUS_GENERATING,
        complaint_text=text,
        city_code=city,
        clinical_case_ids=cases,
        # v2 不预填 normalized：理解归工作流，这里由响应输出回填（api-agentarts 16.3-v2）
        normalized=None,
        env=_build_env(profile, city),
        profile_snapshot=compose.map_profile_snapshot(profile),
        raw_answers=[],
        understanding=None,
        clarify_state={"asked_count": 0, "skipped": False, "questions": {}},
        gate=_initial_gate(hits, vital_hits),
        expires_at=now_shanghai() + timedelta(days=compose.EPISODE_RETENTION_DAYS),
    )
    if hits or vital_hits:
        # 数值体征与词面红旗同一个出口：结论当场定死，不调模型
        episode.status = STATUS_READY
        episode.result = compose.red_flag_result()
        if crisis_hits:
            # 双命中：急诊结论优先，危机提示额外并置，两者都留档
            _record_crisis(episode, crisis_hits)
    elif crisis_hits:
        _apply_crisis(episode, crisis_hits)
    session.add(episode)
    await session.commit()
    if hits or vital_hits or crisis_hits:
        await _archive_with_reminder(session, episode)
        await session.commit()
    await _register_idempotency(session, user_id, key, fingerprint, episode.id)
    return episode, True


async def submit_answer(
    session: AsyncSession,
    user_id: int,
    episode_id: int,
    payload: dict[str, object],
    key: str,
) -> tuple[Episode, bool]:
    """提交一条回答原文（issue #23 契约第 1、3 节）。

    三种动作：answer / unknown / skip；结果后的主动补充用 question_id=None。
    幂等指纹含本次原话；答案视为主诉原文的延伸，红旗与危机规则重查，
    命中即短路，安全优先于追问。
    """
    episode = await _load_owned(session, user_id, episode_id)
    state = episode.clarify_state or {}
    question_id = payload.get("question_id")
    question_id = str(question_id) if isinstance(question_id, str) else None
    action = str(payload.get("action", ""))
    text = str(payload.get("text", "") or "").strip()

    if action not in v2.ANSWER_ACTIONS:
        raise BizException(ErrorCode.INVALID_PARAM, "answer.action 取值不合法")
    if action == "answer" and not text:
        raise BizException(ErrorCode.INVALID_PARAM, "回答原文不能为空")
    if len(text) > v2.ANSWER_TEXT_MAX_CHARS:
        raise BizException(ErrorCode.INVALID_PARAM, "回答原文超长")

    if episode.status == STATUS_CLARIFYING:
        pending = state.get("pending_question_id")
        if not isinstance(pending, str) or question_id != pending:
            raise BizException(ErrorCode.CLARIFY_FIELD_INVALID)
    elif episode.status == STATUS_SAVED and episode.result is not None:
        # 结果后主动补充：不带问题号，也不覆盖初始主诉（契约第 1 节）
        if question_id is not None or action != "answer":
            raise BizException(ErrorCode.EPISODE_STATE_NOT_ALLOWED)
    else:
        raise BizException(ErrorCode.EPISODE_STATE_NOT_ALLOWED)

    fingerprint = _fingerprint({"question_id": question_id, "action": action, "text": text})
    existing = await _resolve_idempotency(session, user_id, key, fingerprint)
    if existing is not None:
        return existing, False

    v2.append_answer(episode, question_id, action, text)
    combined = _user_text(episode)
    hits = redflag.detect(combined)
    crisis_hits = crisis.detect(combined)
    if hits:
        # 词面红旗优先定死急诊；同轮的危机命中只额外并置，不清掉急诊结论
        _apply_red_flag(episode, hits)
        if crisis_hits:
            _record_crisis(episode, crisis_hits)
    elif crisis_hits and _vital_emergency(episode):
        _record_crisis(episode, crisis_hits)
    elif crisis_hits:
        _apply_crisis(episode, crisis_hits)
    else:
        episode.status = STATUS_GENERATING
    await session.commit()
    if crisis_hits or hits:
        await _archive_with_reminder(session, episode)
        await session.commit()
    await _register_idempotency(session, user_id, key, fingerprint, episode.id)
    return episode, True


async def skip_clarify(
    session: AsyncSession, user_id: int, episode_id: int, key: str
) -> tuple[Episode, bool]:
    episode = await _load_owned(session, user_id, episode_id)
    if episode.status != STATUS_CLARIFYING:
        raise BizException(ErrorCode.EPISODE_STATE_NOT_ALLOWED)

    fingerprint = _fingerprint({"skip": True})
    existing = await _resolve_idempotency(session, user_id, key, fingerprint)
    if existing is not None:
        return existing, False

    state = dict(episode.clarify_state or {})
    state["skipped"] = True
    episode.clarify_state = state
    episode.status = STATUS_GENERATING
    await session.commit()
    await _register_idempotency(session, user_id, key, fingerprint, episode.id)
    return episode, True


async def retry_episode(
    session: AsyncSession, user_id: int, episode_id: int, key: str
) -> tuple[Episode, bool]:
    episode = await _load_owned(session, user_id, episode_id)
    # 断流遗留的 generating 按失败处理：用户重开时看到的是一条死流，不该等到
    # 清扫作业才给出重试出口。未超时的 generating 是另一条请求在跑，仍拒绝。
    if episode.status != STATUS_FAILED and not _stale_generating(episode):
        raise BizException(ErrorCode.EPISODE_STATE_NOT_ALLOWED)

    fingerprint = _fingerprint({"retry": True})
    existing = await _resolve_idempotency(session, user_id, key, fingerprint)
    if existing is not None:
        return existing, False

    episode.status = STATUS_GENERATING
    await session.commit()
    await _register_idempotency(session, user_id, key, fingerprint, episode.id)
    return episode, True


async def _archive_with_reminder(session: AsyncSession, episode: Episode) -> None:
    """生成完成即归档并按档位建提醒（issue #24）。

    引用闸门在落库前已逐字核验，让用户再「核对」是免责仪式；复查提醒挂在
    手动归档上，没点弹窗的人就静默失去闭环。归档与提醒都改为完成时自动；
    已有待处理提醒时默认保持原样（幂等重放不翻倍），只有原 pending 门诊
    提醒在档位修订为 self_observe 时复用原行改为 followup。门诊就诊提醒
    同日合并（同一用户同日只需去一次门诊）；复评提醒每张对应一次独立随访
    记录，不合并。no_conclusion 出口不发任何档位（约束四），但复用自我观察
    的随访规则建一条复评提醒，随访在这个状态才可达。
    """
    triage = str((episode.result or {}).get("triage", ""))
    gate = dict(episode.gate or {})
    if episode.result is None and gate.get("no_conclusion"):
        triage = "self_observe"
    existing = await session.scalar(
        select(reminder_models.Reminder).where(
            reminder_models.Reminder.episode_id == episode.id,
            reminder_models.Reminder.status == reminder_models.STATUS_PENDING,
        )
    )
    # 修订为自我观察后需要的是随访，不是旧的门诊任务；复用原 pending 行，
    # 反复应用同一结果也不会多出提醒（issue #126）。
    if (
        existing is not None
        and triage == "self_observe"
        and existing.kind == reminder_models.KIND_RECHECK
    ):
        replacement = create_episode_reminder(
            user_id=episode.user_id,
            episode_id=episode.id,
            created_at=episode.created_at,
            triage=triage,
            recheck_date=None,
        )
        if replacement is not None:
            existing.kind = replacement.kind
            existing.due_at = replacement.due_at
            existing.title = replacement.title
            existing.body = replacement.body
    created = existing is not None
    if existing is None:
        reminder = create_episode_reminder(
            user_id=episode.user_id,
            episode_id=episode.id,
            created_at=episode.created_at,
            triage=triage,
            recheck_date=None,
        )
        # 查重两道：同 episode 已有待处理提醒跳过（幂等重放不翻倍）；否则
        # 同用户同日已有待处理门诊提醒（上海时区日界）也跳过——再去一次
        # 门诊不需要两张同日提醒，合并为已有那张。复评提醒不在此列：每张
        # 对应一次独立随访记录。两查都是先 SELECT 后 INSERT，跨进程并发
        # 同刻落库仍有竞态窗口；单进程内事件流串行足够，残留竞态接受
        # （与既有 episode 查重同窗口）。
        if reminder is not None and reminder.kind == reminder_models.KIND_RECHECK:
            day_start = reminder.due_at.astimezone(SHANGHAI).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            merged = await session.scalar(
                select(reminder_models.Reminder.id).where(
                    reminder_models.Reminder.user_id == episode.user_id,
                    reminder_models.Reminder.kind == reminder_models.KIND_RECHECK,
                    reminder_models.Reminder.status == reminder_models.STATUS_PENDING,
                    reminder_models.Reminder.due_at >= day_start,
                    reminder_models.Reminder.due_at < day_start + timedelta(days=1),
                )
            )
            if merged is not None:
                reminder = None
        if reminder is not None:
            session.add(reminder)
            created = True
    gate["reminder_created"] = created
    episode.gate = gate
    if episode.status != STATUS_SAVED:
        episode.status = STATUS_SAVED
        episode.saved_at = now_shanghai()


def _apply_red_flag(episode: Episode, hits: list[redflag.Hit]) -> None:
    """答案里冒出红旗：结论立刻定死，之后任何模型输出都进不来。"""
    episode.status = STATUS_READY
    episode.result = compose.red_flag_result()
    gate = dict(episode.gate or {})
    gate["red_flags"] = [{"rule_id": hit.rule_id, "name": hit.name} for hit in hits]
    # 红旗定死结论即取代任何被保留的旧结果：补充失败痕迹一并清除
    gate["supplement_failed"] = False
    episode.gate = gate


def _record_crisis(episode: Episode, hits: list[crisis.CrisisHit]) -> None:
    """只落危机处置载荷：与红旗/体征双命中时并置，不动已定死的结论。"""
    gate = dict(episode.gate or {})
    gate["crisis"] = crisis.disposition(hits)
    # 固定应对取代任何被保留的补充失败痕迹
    gate["supplement_failed"] = False
    episode.gate = gate


def _apply_crisis(episode: Episode, hits: list[crisis.CrisisHit]) -> None:
    """纯危机命中：固定应对，不进分诊、不调工作流（issue #23 第 6 节）。

    result 保持空：这不是一次分诊完成，播报走 safety 事件而非 result_section。
    """
    _record_crisis(episode, hits)
    episode.status = STATUS_READY
    episode.result = None


def _normalized_public(payload: object) -> dict[str, object]:
    """把理解输出的 normalized（平台字段名）折成公开展示字段名。

    只做展示回填，不参与任何生成决策；symptom 平台侧是字符串，公开侧是列表。
    """
    if not isinstance(payload, dict):
        return {}
    values: dict[str, object] = {}
    for platform_name, public_name in v2.PLATFORM_TO_PUBLIC.items():
        value = payload.get(platform_name)
        if platform_name == "symptom":
            values["symptom"] = [value] if isinstance(value, str) and value else []
        elif isinstance(value, str) and value:
            values[public_name] = value
        else:
            values[public_name] = None
    return values


# ---- 事件流 ----


def _stage(
    episode: Episode, stage: str, progress: int, text: str | None = None
) -> tuple[str, dict[str, object]]:
    return (
        "stage",
        {
            "episode_id": episode.id,
            "stage": stage,
            "text": text or compose.STAGE_TEXTS[stage],
            "progress": progress,
        },
    )


async def episode_events(
    session: AsyncSession, episode: Episode, fresh: bool
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """一次流式响应的事件源。fresh=True 跑生成管线，False 重放落库状态。

    平台类错误折成兜底结果；其余异常折成 error 事件收尾，不静默断流。
    finally 里把悬空的 generating 落成 failed，幂等重放才不会等一个死流。
    """
    try:
        if fresh:
            async for event in _pipeline(session, episode):
                yield event
        else:
            async for event in _replay(session, episode):
                yield event
    except BizException as exc:
        if int(exc.code) in PLATFORM_ERROR_CODES:
            yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
            async for event in _finalize_fallback(session, episode):
                yield event
        else:
            yield await _fail(session, episode, int(exc.code), exc.message, retryable=True)
    except Exception:  # noqa: BLE001 - SSE 生成器不向客户端漏栈
        # 客户端只看 error 事件；栈留在服务端日志里，别把可观测性也吞了
        logger.exception("问诊生成失败 episode_id=%s", episode.id)
        yield await _fail(
            session, episode, int(ErrorCode.INTERNAL_ERROR), "服务异常", retryable=True
        )
    finally:
        if session.bind is not None:
            task = asyncio.create_task(fail_interrupted(session.bind, episode.id))
            _INTERRUPTED_TASKS.add(task)
            task.add_done_callback(_INTERRUPTED_TASKS.discard)
            # shield：取消继续向上传播，落库在后台任务里跑完
            await asyncio.shield(task)


async def fail_interrupted(bind: AsyncEngine | AsyncConnection, episode_id: int) -> bool:
    """把悬空的 generating 落成 failed，返回是否真的改了状态。

    客户端断开时 Starlette 取消整个任务组，`finally` 里的任何 await 都直接
    抛 CancelledError——调用方会话的 commit 拿不到执行机会，行就永久卡在
    generating（重开只有旧结果，提交/重试/恢复全 409）。所以收尾另开一个
    会话，由后台任务跑完，取消照旧向上传播。

    以库里状态为准：正常完成的问诊已落 saved，这里什么都不做。
    """
    maker = async_sessionmaker(bind, expire_on_commit=False)
    async with maker() as session:
        episode = await session.get(Episode, episode_id)
        if episode is None or episode.status != STATUS_GENERATING:
            return False
        episode.status = STATUS_FAILED
        gate = dict(episode.gate or {})
        gate["error"] = interrupted_error()
        episode.gate = gate
        await session.commit()
        return True


def _stale_generating(episode: Episode) -> bool:
    """这条 generating 是否已是死流（断流收尾也丢了、只等清扫）。"""
    return episode.status == STATUS_GENERATING and episode.updated_at < (
        now_shanghai() - timedelta(seconds=GENERATING_STALE_SECONDS)
    )


def interrupted_error() -> dict[str, object]:
    """断流收尾记在 gate 上的错误体（与 _fail 同构，恢复时给前端可重试出口）。"""
    return {
        "code": int(ErrorCode.AGENTARTS_TIMEOUT),
        "message": "生成中断，请重试",
        "retryable": True,
    }


async def _fail(
    session: AsyncSession, episode: Episode, code: int, message: str, *, retryable: bool
) -> tuple[str, dict[str, object]]:
    episode.status = STATUS_FAILED
    gate = dict(episode.gate or {})
    gate["error"] = {"code": code, "message": message, "retryable": retryable}
    episode.gate = gate
    await session.commit()
    return (
        "error",
        {
            "episode_id": episode.id,
            "code": code,
            "message": message,
            "retryable": retryable,
        },
    )


async def _replay(
    session: AsyncSession, episode: Episode
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    if episode.status == STATUS_GENERATING:
        # 同键并发：等首发生成收尾再整包回放
        deadline = now_shanghai().timestamp() + REPLAY_WAIT_SECONDS
        while episode.status == STATUS_GENERATING and now_shanghai().timestamp() < deadline:
            await asyncio.sleep(1)
            await session.refresh(episode)
        if episode.status == STATUS_GENERATING:
            yield await _fail(
                session, episode, int(ErrorCode.AGENTARTS_TIMEOUT), "平台超时", retryable=True
            )
            return

    if episode.status == STATUS_CLARIFYING:
        state = episode.clarify_state or {}
        pending = state.get("pending")
        if not isinstance(pending, dict):
            # 脏状态兜底：没有在等待回答的问题就当作生成中断处理
            yield await _fail(
                session,
                episode,
                int(ErrorCode.EPISODE_STATE_NOT_ALLOWED),
                "问诊状态异常",
                retryable=True,
            )
            return
        yield _stage(episode, "normalize", 10)
        yield _stage(episode, "clarify", 40)
        yield (
            "question",
            {
                "episode_id": episode.id,
                "question_id": pending.get("question_id"),
                "purpose": pending.get("purpose"),
                "text": pending.get("text"),
                "can_skip": bool(pending.get("can_skip", True)),
                "not_understood": bool(pending.get("not_understood", False)),
            },
        )
        return

    if episode.status == STATUS_FAILED:
        gate = episode.gate or {}
        error = gate.get("error")
        error_map = error if isinstance(error, dict) else {}
        yield _stage(episode, "normalize", 10)
        yield (
            "error",
            {
                "episode_id": episode.id,
                "code": error_map.get("code", int(ErrorCode.INTERNAL_ERROR)),
                "message": error_map.get("message", "服务异常"),
                "retryable": True,
            },
        )
        return

    # ready / saved：整包重放
    async for event in _broadcast(episode):
        yield event


async def _pipeline(
    session: AsyncSession, episode: Episode
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """v2 首发生成与续答：原文进、理解出（api-agentarts 16.3-v2）。

    每次调用带累计 answers 台账与上次 understanding；理解、选题、检索关键词
    全在工作流侧。后端只管四件事：上下文组装、台账与计数、修订与迟到拒收、
    输出复核（档位科室受控表、引用逐字核验、覆盖出口叙述断言校验）。
    """
    if episode.status in (STATUS_READY, STATUS_SAVED):
        async for event in _broadcast(episode):
            yield event
        return

    text = _user_text(episode)
    hits = redflag.detect(text)
    crisis_hits = crisis.detect(text)
    if hits or crisis_hits:
        # 出站前的同一本地检查：整体停止补问（skip-clarify）与 bodyless retry 也
        # 走到这里，旧记录里已存的用户原文不能因为当时词表为空就漏过去
        if hits:
            _apply_red_flag(episode, hits)
            if crisis_hits:
                _record_crisis(episode, crisis_hits)
        elif _vital_emergency(episode):
            _record_crisis(episode, crisis_hits)
        else:
            _apply_crisis(episode, crisis_hits)
        await _archive_with_reminder(session, episode)
        await session.commit()
        async for event in _broadcast(episode):
            yield event
        return

    yield _stage(episode, "normalize", 10)
    yield _stage(episode, "retrieve", 30)

    state = episode.clarify_state or {}
    asked = v2.asked_count(episode)
    limit = v2.ask_limit_for(episode)
    skipped = bool(state.get("skipped")) or asked >= limit
    if asked >= limit and not state.get("skipped"):
        # 到达周期上限：整体停止补问，让工作流按现有信息收尾，不硬停（契约第 5 节）
        state = dict(episode.clarify_state or {})
        state["skipped"] = True
        episode.clarify_state = state
        await session.commit()

    history = await v2.build_history_context(
        session, episode.user_id, now_shanghai(), exclude_episode_id=episode.id
    )
    # issue #96：默认开启；关掉开关是应急手段，此时 observations 为 None、请求不多任何键
    observations_block = (
        await _triage_observations(session, episode.user_id, now_shanghai())
        if get_settings().agentarts_triage_observations
        else None
    )
    # 审计键每次请求覆盖；用副本赋值而不是原地改，上一版 result_history 里
    # 的快照 gate 不能被本次请求的回执改写。previous_gate 就是那一版的副本：
    # 审计键写上之后 episode.gate 已是本次的，回看历史要的快照得提前留
    previous_gate = dict(episode.gate or {})
    gate = dict(episode.gate or {})
    if observations_block is not None:
        # 审计：只记条数，不记数值。没有这条，「这次请求到底带没带体征」只能靠
        # 平台侧查运行记录；数值本身属于健康数据，不进 gate
        days = observations_block.get("device")
        gate["observations"] = {
            "vitals": len(_mapping_list(observations_block.get("vitals"))),
            "device_days": len(_mapping_list(days.get("days"))) if isinstance(days, dict) else 0,
        }
        episode.gate = gate
    elif "observations" in gate:
        # 运维在一段问诊中途关掉开关：本次没带体征，上一版留下的回执不能冒充
        # 本次出站（公开 gate 会原样回放它），落库 gate 也不保留该键
        gate.pop("observations")
        episode.gate = gate
    # issue #108：每次真实出站前重查当前账号病例，不缓存；开关关闭或没有合格
    # 病例时请求不多任何键。创建时显式选择的 id 存在 episode 上，重试、澄清与
    # 结果后补充都沿用同一批；没选就按近 12 个月自动选材，空列表则是明确不带。
    # 回执记下实际出站的 id、未发原因与内容指纹：病例正文属于健康数据，不进
    # gate，而上一版留下的回执不能冒充本次出站的回执
    clinical_records: list[dict[str, object]] = []
    if get_settings().agentarts_triage_clinical_records:
        selection = await archive_service.select_clinical_records(
            session, episode.user_id, case_ids=episode.clinical_case_ids, now=now_shanghai()
        )
        clinical_records = selection.records
        # 上面的查询会 autoflush 并清掉已提交快照，之后原地改同一只 dict 再赋回去
        # 不算变更；reselect 后重新取副本，本次回执才会落库
        gate = dict(episode.gate or {})
        gate["clinical_records"] = {
            "count": len(selection.records),
            "case_ids": selection.case_ids,
            "skipped": selection.skipped,
            # 与 frozen.py 同一写法：紧凑 JSON 的 sha256，只证内容一致，不可重建正文
            "digest": hashlib.sha256(
                json.dumps(selection.records, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            ).hexdigest(),
        }
        episode.gate = gate
    elif "clinical_records" in gate:
        # 同上：开关关闭时公开回执为 null，不回放上一版的条数（docs/api.md §13.2）
        gate.pop("clinical_records")
        episode.gate = gate
    request = v2.build_v2_request(
        episode_id=episode.id,
        request_id=f"ep{episode.id}-{uuid.uuid4().hex[:12]}",
        complaint_text=episode.complaint_text,
        answers=list(episode.raw_answers or []),
        understanding=episode.understanding,
        history_context=history,
        profile_snapshot=dict(episode.profile_snapshot or {}),
        red_flag_ids=[
            str(row.get("rule_id"))
            for row in _mapping_list(gate.get("red_flags"))
            if isinstance(row.get("rule_id"), str)
        ],
        asked_count=asked,
        ask_limit=limit,
        skipped=skipped,
        base_revision=int(episode.revision or 0),
        observations=observations_block,
        clinical_records=clinical_records,
    )
    result: dict[str, object] = {}
    task = asyncio.create_task(platform.call_triage(request, platform.fresh_session_id()))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=HEARTBEAT_SECONDS)
            if done:
                result = task.result()
                break
            yield ("heartbeat", {"ts": format_shanghai(now_shanghai())})
    finally:
        if not task.done():
            task.cancel()

    async for event in _dispatch_v2(
        session, episode, result, history_context=history, previous_gate=previous_gate
    ):
        yield event


async def _dispatch_v2(
    session: AsyncSession,
    episode: Episode,
    result: dict[str, object],
    *,
    history_context: dict[str, object],
    previous_gate: dict[str, object],
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """按 workflow.v2 的状态分发。五状态映射见 docs/api.md 2.12。"""
    status = str(result.get("status", ""))
    echo_revision = result.get("base_revision")

    if status != "draft_ready":
        raw_narrative = result.get("narrative")
        if isinstance(raw_narrative, str) and raw_narrative.strip():
            # 契约只往草稿出口带叙述；非草稿出口出现即丢弃，不影响主流程
            logger.warning("非草稿出口带回叙述，丢弃 episode_id=%s status=%s", episode.id, status)

    if isinstance(echo_revision, int) and echo_revision != int(episode.revision or 0):
        # 迟到结果：基于旧修订的响应不得覆盖新版本（契约第 1 节）。
        # 丢弃本次响应，播当前已落库的结论。
        logger.warning(
            "平台回显修订不符，丢弃迟到结果 episode_id=%s echo=%s current=%s status=%s",
            episode.id,
            echo_revision,
            episode.revision,
            status,
        )
        async for event in _broadcast(episode):
            yield event
        return

    # 审计留痕：只记通过迟到守卫的这一版，被丢弃的迟到结果不覆盖它
    _record_platform_audit(episode, result)

    # 理解输出回填：understanding 原样存，normalized 折成公开字段名供展示
    understanding = result.get("understanding")
    v2.store_understanding(
        episode, understanding if isinstance(understanding, dict) else None, episode_id=episode.id
    )
    episode.normalized = _normalized_public(result.get("normalized"))
    attributions = result.get("self_attribution")
    if isinstance(attributions, list):
        joined = "；".join(str(item) for item in attributions[:5] if str(item).strip())
        episode.self_attribution = joined[:500] or None

    raw_question = result.get("question")
    question = raw_question if isinstance(raw_question, dict) else None
    at_stop = bool((episode.clarify_state or {}).get("skipped")) or (
        v2.asked_count(episode) >= v2.ask_limit_for(episode)
    )

    if status in ("needs_clarification", "not_understood") and question is not None:
        if _is_supplement_round(episode) and episode.result is not None:
            # 补充轮里平台又发问：已归档的问诊不能被挂回 clarifying（档案页会
            # 渲染追问输入框）。与 _not_understood 的补充失败分支同款处理：
            # 保留上一版结论，只叠加补充失败通知。
            logger.warning("平台在补充轮发问，保留已归档结论 episode_id=%s", episode.id)
            gate = dict(episode.gate or {})
            gate["supplement_failed"] = True
            episode.gate = gate
            await _archive_with_reminder(session, episode)
            await session.commit()
            async for event in _broadcast_tail(episode):
                yield event
            return
        if at_stop:
            # 停止补问后仍发问：按结构不合规兜底（io.5 同款语义）
            logger.warning("平台在停止补问后仍发问 episode_id=%s", episode.id)
            yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
            async for event in _finalize_fallback(session, episode):
                yield event
            return
        card: dict[str, object] = question
        purpose = str(card.get("purpose", "other"))
        text = str(card.get("text", ""))
        can_skip = bool(card.get("can_skip", True))
        if purpose not in v2.QUESTION_PURPOSES or not text.strip() or len(text) > 200:
            logger.warning("问题卡片不合规 episode_id=%s purpose=%s", episode.id, purpose)
            yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
            async for event in _finalize_fallback(session, episode):
                yield event
            return
        question_id = v2.new_question_id(episode)
        v2.register_question(episode, question_id, purpose, text, can_skip)
        state = dict(episode.clarify_state or {})
        state["pending_question_id"] = question_id
        state["pending"] = {
            "question_id": question_id,
            "purpose": purpose,
            "text": text,
            "can_skip": can_skip,
        }
        episode.clarify_state = state
        episode.status = STATUS_CLARIFYING
        await session.commit()
        yield _stage(episode, "clarify", 40)
        yield (
            "question",
            {
                "episode_id": episode.id,
                "question_id": question_id,
                "purpose": purpose,
                "text": text,
                "can_skip": can_skip,
                "not_understood": status == "not_understood",
            },
        )
        return

    if status == "not_understood":
        async for event in _not_understood(session, episode):
            yield event
        return

    if status == "draft_ready":
        yield _stage(episode, "draft", 60)
        async for event in _apply_draft(
            session, episode, result, history_context=history_context, previous_gate=previous_gate
        ):
            yield event
        return

    if status == "out_of_coverage":
        yield _stage(episode, "draft", 60)
        async for event in _apply_coverage(session, episode, result, previous_gate=previous_gate):
            yield event
        return

    # failed / insufficient_evidence / 其它：保守兜底，不重试不追问。
    # retrieval 诊断（平台 16.3.4.x）只供排查：兜底原因记进日志与 gate。
    # 平台业务体的 error_code/error（如 2005 INVALID_REQUEST）同样落进日志与
    # gate.platform_error，内部分析用，不下发用户文案。
    retrieval = result.get("retrieval") if isinstance(result.get("retrieval"), dict) else None
    platform_error = _platform_error(result)
    logger.warning(
        "平台未给出可用草稿 episode_id=%s status=%s retrieval=%s platform_error=%s",
        episode.id,
        status,
        json.dumps(retrieval, ensure_ascii=False) if retrieval else None,
        json.dumps(platform_error, ensure_ascii=False) if platform_error else None,
    )
    gate = dict(episode.gate or {})
    if retrieval:
        gate["retrieval"] = retrieval
    if platform_error:
        gate["platform_error"] = platform_error
    if platform_error is not None and platform_error.get("error_code") in {
        "INVALID_DRAFT",
        "INVALID_UNDERSTANDING",
    }:
        # 用户裁决（审计问题 2）：4004 INVALID_DRAFT 与 INVALID_UNDERSTANDING
        # 都是内容判定（输入不是医疗主诉），不是服务故障——按没听懂出口处理，
        # 不出门诊兜底建议；内容判定重试不变结果，本层只调平台这一次，不再
        # 重发。只认这两个码：EMPTY_MODEL_OUTPUT / INVALID_RETRIEVAL_OUTPUT
        # 等其它 4004 变体是生成故障；2005 INVALID_REQUEST 也会在真实请求
        # 错误场景出现（如出站版本声明错误先例），照旧兜底；传输层 4001–4003
        # 不经此分支，照旧兜底。
        gate["content_rejected"] = True
        episode.gate = gate
        logger.warning(
            "平台内容拒收 %s episode_id=%s 转没听懂出口",
            platform_error.get("error_code"),
            episode.id,
        )
        async for event in _not_understood(session, episode):
            yield event
        return
    episode.gate = gate
    yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
    async for event in _finalize_fallback(session, episode):
        yield event


async def _not_understood(
    session: AsyncSession, episode: Episode
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """没听懂出口（PR-C + 审计问题 2）：先兑底追问再温和结束。

    两条入口共用：平台判 not_understood 不发问，与 4004 INVALID_DRAFT
    内容拒收（非医疗输入）。已有旧结果（非兜底产物）时旧结果不丢：不置
    not_understood、不再追问——被拒收的补充不是「需要更多信息」，追问
    会把已归档的问诊挂回 clarifying；参照 PR#73 补充失败保留分支，保留
    旧结果只叠加 supplement_failed 通知。
    """
    gate = dict(episode.gate or {})
    if episode.result is not None and not bool(gate.get("fallback")):
        gate["supplement_failed"] = True
        episode.gate = gate
        await _archive_with_reminder(session, episode)
        await session.commit()
        async for event in _broadcast_tail(episode):
            yield event
        return
    # 没听懂且无问可发：先兑底追问再温和结束（PR-C）。固定一问最多两轮、
    # 诚实计入 ask 台账；两轮用尽、额度耗尽或用户已停止补问才落终态。
    state = dict(episode.clarify_state or {})
    raw_asks = state.get("not_understood_asks")
    fallback_rounds = (
        raw_asks if isinstance(raw_asks, int) and not isinstance(raw_asks, bool) else 0
    )
    if (
        fallback_rounds < NOT_UNDERSTOOD_FALLBACK_ROUNDS
        and v2.asked_count(episode) < v2.ask_limit_for(episode)
        and not state.get("skipped")
    ):
        question_id = v2.new_question_id(episode)
        v2.register_question(
            episode,
            question_id,
            "other",
            compose.NOT_UNDERSTOOD_FALLBACK_QUESTION,
            True,
        )
        state = dict(episode.clarify_state or {})
        state["pending_question_id"] = question_id
        state["pending"] = {
            "question_id": question_id,
            "purpose": "other",
            "text": compose.NOT_UNDERSTOOD_FALLBACK_QUESTION,
            "can_skip": True,
            "not_understood": True,
        }
        state["not_understood_asks"] = fallback_rounds + 1
        episode.clarify_state = state
        episode.status = STATUS_CLARIFYING
        await session.commit()
        yield _stage(episode, "clarify", 40)
        yield (
            "question",
            {
                "episode_id": episode.id,
                "question_id": question_id,
                "purpose": "other",
                "text": compose.NOT_UNDERSTOOD_FALLBACK_QUESTION,
                "can_skip": True,
                "not_understood": True,
            },
        )
        return
    # 兑底追问已用尽（或额度满/用户跳过）：温和结束，不吐分诊模板
    gate = dict(episode.gate or {})
    gate["not_understood"] = True
    episode.gate = gate
    await _archive_with_reminder(session, episode)
    await session.commit()
    async for event in _broadcast_tail(episode):
        yield event


async def _apply_coverage(
    session: AsyncSession,
    episode: Episode,
    result: dict[str, object],
    *,
    previous_gate: dict[str, object],
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """覆盖范围版（issue #23）：理解了、语料不含。

    档位与科室保留、conditions 整节空。引用覆盖与独立档位分开处理；
    不因缺少病因材料重复定档，不装作有依据，也不伪装成 degraded。
    """
    raw_draft = result.get("draft")
    draft: dict[str, object] = raw_draft if isinstance(raw_draft, dict) else {}
    composed = compose.coverage_result(
        triage=str(draft.get("triage", "")),
        department_primary=str(draft.get("department_primary", "") or ""),
        department_secondary=_optional_str(draft.get("department_secondary")),
    )
    # 覆盖出口仍有已核验的档位与科室；叙述必须和草稿出口一样先过 N3，
    # 通过才保存，否则整段缺席（issue #126）。
    department_names = {
        name
        for name in (
            composed.get("department_primary"),
            composed.get("department_secondary"),
        )
        if isinstance(name, str)
    }
    validated = narrative.validate(
        result.get("narrative"),
        kept_names=set(),
        department_names=department_names,
        triage=str(composed.get("triage", "")),
    )
    if validated is not None:
        composed["narrative"] = validated

    gate = dict(episode.gate or {})
    gate.update({"degraded": False, "fallback": False, "out_of_coverage": True})
    v2.supersede_result(episode, composed, gate, previous_gate=previous_gate)
    await _archive_with_reminder(session, episode)
    await session.commit()
    async for event in _broadcast_tail(episode):
        yield event


def _as_index(value: object) -> int:
    if isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return -1


# section 前缀剥离用的分隔符：换行、空白（含全角空格）、·:：
_SECTION_SEPARATORS = " \t\r\n\u3000\u00b7:\uff1a"

# 目录页残片（审计问题 8）：目录行以两段点号编号开头或成对出现，正文标题
# 不会长这样。例「2. 8 高血压患者的随访 2. 8. 3 随访的形式」。
_TOC_LEADING = re.compile(r"^\d{1,3}\s*\.\s*\d{1,3}")
_TOC_PAIR = re.compile(r"\d{1,3}\s*\.\s*\d{1,3}[\s\S]*\d{1,3}\s*\.\s*\d{1,3}")


def _toc_fragment(section: str) -> bool:
    return _TOC_LEADING.match(section) is not None or _TOC_PAIR.search(section) is not None


def _section_display(doc_title: str, raw_section: str) -> str | None:
    """引用栏目去重（审计问题 4）：平台 section 常以文档名整行开头，
    与 doc_title 并排渲染成文档名两遍。

    以 doc_title 原文或清洗后标题开头、且其后紧跟分隔符（换行/空白/
    ·:：）时剥掉前缀与残留分隔符；剥完为空返回 None——前端只显示
    doc_title。标题后紧跟正文（如「规范（2021年版）九、」）不算重复，
    不剥。目录页残片同样返回 None：串行目录进不了正文引用。干净栏目
    原样返回。
    """
    section = doc_titles.scrub(raw_section)
    if not section:
        return None
    for prefix in (doc_title, doc_titles.display_name(doc_title)):
        if prefix and section.startswith(prefix):
            rest = section[len(prefix) :]
            stripped = rest.lstrip(_SECTION_SEPARATORS)
            if not rest or stripped != rest:
                section = stripped
                break
    if not section or _toc_fragment(section):
        return None
    return section


_QUOTE_WHITESPACE = re.compile(r"\s+")
# PDF 折行噪声：CJK 字或数字之间的单空格。两侧都是数字时不合并（「10 2.」这种
# 页码 + 编号的组合要留给下面的行首页码剥离，合并会把两段数字粘成一个假数字）
_QUOTE_CJK_GAP = re.compile(
    r"(?<=[\u3400-\u9fff\uf900-\ufaff]) (?=[\u3400-\u9fff\uf900-\ufaff0-9])"
)
_QUOTE_DIGIT_CJK_GAP = re.compile(r"(?<=[0-9]) (?=[\u3400-\u9fff\uf900-\ufaff])")
# 行首裸页码：页码 + 空白 + 非数字（「3 潜伏期」），或页码 + 空白 + 点号编号
# （「10 2.肺炭疽」）。数字后跟量词时是内容不是页码（「12 月龄」），不剥。
_QUOTE_MEASURE_WORDS = "月岁天日周时秒分个次片克毫度升倍"
_QUOTE_PAGE_PREFIX = re.compile(
    rf"^\d{{1,3}}\s+(?=\d+\s*[.\uff0e\u3001]|[^\d{_QUOTE_MEASURE_WORDS}])"
)


def _quote_display(quote: str) -> str:
    """引文展示值清洗（审计问题 8）：只删零信息噪声，不改写、不补字、不调词序。

    引用核验用平台原文，落库的是这里的展示值；两者只差空白与行首页码。
    剥页码在折行合并之前：「3 潜伏期」得先去掉「3 」，否则并成「3潜伏期」。
    """
    text = _QUOTE_WHITESPACE.sub(" ", quote).strip()
    text = _QUOTE_PAGE_PREFIX.sub("", text)
    text = _QUOTE_DIGIT_CJK_GAP.sub("", text)
    return _QUOTE_CJK_GAP.sub("", text)


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _string_list(value: object) -> list[str]:
    return [str(item) for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _int_or(value: object, default: int) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else default


def _mapping_list(value: object) -> list[dict[str, object]]:
    rows = value if isinstance(value, list) else []
    return [dict(row) for row in rows if isinstance(row, dict)]


def _evidence_count(candidate: dict[str, object]) -> int:
    evidence = candidate.get("evidence")
    return len(evidence) if isinstance(evidence, list) else 0


def _platform_removed(result: dict[str, object], draft: dict[str, object]) -> int:
    """平台闸门删掉的候选数（Issue31Fix 实测回显字段）。

    removed_conditions 逐条记录被平台删的候选，随顶层回显或草稿出现，
    两处都看；gate_actions.citation_failed 是平台引用校验的失败计数。
    只用于区分「平台删空」与「平台从头没给候选」，后者照旧出档。
    """
    rows = result.get("removed_conditions")
    if not isinstance(rows, list):
        rows = draft.get("removed_conditions")
    removed = len(rows) if isinstance(rows, list) else 0
    actions = result.get("gate_actions")
    failed = _int_or(actions.get("citation_failed"), 0) if isinstance(actions, dict) else 0
    return max(removed, failed)


async def _retry_standalone_narrative(
    episode: Episode,
    kept: list[dict[str, object]],
    composed: dict[str, object],
    history_context: dict[str, object],
    *,
    kept_names: set[str],
    department_names: set[str],
    triage: str,
) -> str | None:
    """N3 拒绝主响应叙述后的受控重试（issue56 独立叙述 IAM 交接，仅一次）。

    用同一份五字段输入原样重发：已验证 draft（后端终验保留的候选）、主诉、
    累计回答、历史上下文、档案快照，一个字节不改；重发后照过同一套 N3。
    通过则存，未通过或传输失败则叙述缺席，结论表单照常。绝不重跑主工作流，
    不碰草稿/修订/闸门计数——重试对修订语义不可见（叙述本就不计闸门，
    supersede 之前完成，闸门字段照旧只写一次）。调用方已确认配置启用；
    未配置时这条路径不会被触达，零调用。
    """
    narrative_input: dict[str, object] = {
        "complaint_text": episode.complaint_text,
        "answers": list(episode.raw_answers or []),
        "draft": {
            "triage": triage,
            "department_primary": str(composed.get("department_primary", "") or ""),
            "department_secondary": _optional_str(composed.get("department_secondary")),
            "conditions": kept[:5],
        },
        "history_context": history_context,
        "profile_snapshot": dict(episode.profile_snapshot or {}),
    }
    fingerprint = hashlib.sha256(
        narrative_client.canonical_query(narrative_input).encode()
    ).hexdigest()
    logger.info(
        "主响应叙述校验未过，独立叙述重试 episode_id=%s query_sha256=%s",
        episode.id,
        fingerprint[:16],
    )
    try:
        text = await platform.call_narrative(narrative_input)
    except BizException as exc:
        # 传输失败按叙述缺席处理，绝不折进平台兜底：叙述是增益不是依赖
        logger.warning(
            "独立叙述重试传输失败，叙述缺席 episode_id=%s code=%s",
            episode.id,
            int(exc.code),
        )
        return None
    revalidated = narrative.validate(
        text, kept_names=kept_names, department_names=department_names, triage=triage
    )
    if revalidated is None:
        logger.info("独立叙述重试仍未过校验，叙述缺席 episode_id=%s", episode.id)
    return revalidated


async def _apply_draft(
    session: AsyncSession,
    episode: Episode,
    result: dict[str, object],
    *,
    history_context: dict[str, object],
    previous_gate: dict[str, object],
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """后端终验（16.3.2 backend_validation_required）：科室表、词表、引用逐字核。

    平台闸门已删过一轮，这里是不信任它的第二道：核不上的一律删，
    删空不装结论。全部核完才发 citation 与结果段。
    """
    # 冻结表核对（N3）：controlled_hashes 带上就对；对不上说明平台跑的词表/
    # 科室/红旗表与我们不再是同一张，按平台异常兜底，不出本版结论
    drifted = frozen.mismatch(result.get("controlled_hashes"))
    if drifted is not None:
        logger.warning("冻结表哈希不符，按平台异常兜底 episode_id=%s table=%s", episode.id, drifted)
        yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
        async for event in _finalize_fallback(session, episode):
            yield event
        return

    # output_list 原样落库，不过滤：引用下标必须对准平台的原始位置
    raw_pool = result.get("output_list")
    pool_rows = raw_pool if isinstance(raw_pool, list) else []
    episode.evidence_pool = pool_rows
    pool = [str(row.get("content", "")) if isinstance(row, dict) else "" for row in pool_rows]

    draft = result.get("draft")
    if not isinstance(draft, dict):
        logger.warning("草稿缺 draft 对象 episode_id=%s", episode.id)
        yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
        async for event in _finalize_fallback(session, episode):
            yield event
        return

    kept: list[dict[str, object]] = []
    verified = 0
    dropped = 0
    raw_conditions = draft.get("conditions")
    for raw in raw_conditions if isinstance(raw_conditions, list) else []:
        if not isinstance(raw, dict):
            dropped += 1
            continue
        term = vocab_resolve(str(raw.get("name", "")))
        if term is None:
            dropped += 1
            continue
        evidence = []
        items = raw.get("evidence")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                dropped += 1
                continue
            condition = CitationCondition(
                name=term.name,
                evidence_idx=[_as_index(item.get("evidence_idx"))],
                quote=str(item.get("quote", "")),
            )
            gate_result = verify_citations([condition], pool)
            if gate_result.kept:
                # 人群适配（审计问题 8）：成人档案下儿科剂量引文不进结论。
                # 只丢引文，不改写；候选全丢时该候选自然淘汰。
                snapshot = episode.profile_snapshot or {}
                if population.mismatched_population(condition.quote, snapshot):
                    dropped += 1
                    continue
                verified += 1
                section = _section_display(
                    str(item.get("doc_title", "")), str(item.get("section", ""))
                )
                # 分片边界是检索器切的，section 可能是别的段落的残片：成人档案下
                # 展示「6 月龄每次 50000IU…」和展示儿科引文同罪。引文本身核验过，
                # 只把这段前言留空，不丢整条证据。
                if section is not None and population.mismatched_population(section, snapshot):
                    section = None
                evidence.append(
                    {
                        "doc_title": doc_titles.display_name(str(item.get("doc_title", ""))),
                        "section": section,
                        # 核验用原文（上面 verify_citations 已逐字比对），落库存展示值
                        "quote": _quote_display(str(item.get("quote", ""))),
                    }
                )
            else:
                dropped += 1
        if evidence:
            kept.append({"name": term.name, "evidence": evidence})
        else:
            dropped += 1

    # 候选排序（审计问题 9）：平台不发病例常见度，本端唯一自有量是本轮可核
    # 证据条数。稳定排序保证同输入顺序一致。
    kept.sort(key=lambda candidate: (-_evidence_count(candidate), str(candidate["name"])))

    platform_removed = _platform_removed(result, draft)
    if not kept and (dropped or platform_removed):
        # 约束四（handoff/constraints.md）：删空不出档，删除不分方。后端引用
        # 核验删空（dropped）与平台闸门删空（removed_conditions / gate_actions
        # 记录删除而 draft.conditions 为空）同样没有可核依据，不发布结论段落；
        # 平台从头就没给候选（dropped=0 且无删除证据）不在此列，维持既有出
        # 档路径。与 out_of_coverage（保留档位）和平台不可用兜底（保留档位）
        # 互不相同。
        logger.warning(
            "引用闸门删空候选，不输出结论 episode_id=%s dropped=%s platform_removed=%s",
            episode.id,
            dropped,
            platform_removed,
        )
        gate = dict(episode.gate or {})
        gate.update(
            {
                "citations_verified": 0,
                "citations_dropped": dropped + platform_removed,
                "degraded": False,
                "fallback": False,
                "no_conclusion": True,
            }
        )
        episode.gate = gate
        yield _stage(episode, "gate", 80)
        await _archive_with_reminder(session, episode)
        await session.commit()
        async for event in _broadcast_tail(episode):
            yield event
        return

    composed = compose.compose_result(
        str(draft.get("triage", "")),
        str(draft.get("department_primary", "")),
        _optional_str(draft.get("department_secondary")),
        kept[:5],
    )
    if composed is None:
        logger.warning(
            "草稿档位或科室不在受控表 episode_id=%s triage=%s department=%s",
            episode.id,
            draft.get("triage"),
            draft.get("department_primary"),
        )
        yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
        async for event in _finalize_fallback(session, episode):
            yield event
        return

    # N3：叙述层断言后校验（docs/narrative-layer.md 第 5 节）。叙述存进 result
    # 随修订与回看历史走，不参与闸门计数；校验不过整段丢弃，结论表单照常。
    # 主响应确实带过叙述而校验丢弃时，才走独立子流的一次受控重试；平台
    # 没生成叙述（字段缺失/空白）不在重试范围，叙述缺席照旧。
    kept_names = {str(row["name"]) for row in kept}
    department_names = {
        name
        for name in (
            composed.get("department_primary"),
            composed.get("department_secondary"),
        )
        if isinstance(name, str)
    }
    triage = str(composed.get("triage", ""))
    raw_narrative = result.get("narrative")
    validated = narrative.validate(
        raw_narrative, kept_names=kept_names, department_names=department_names, triage=triage
    )
    if (
        validated is None
        and isinstance(raw_narrative, str)
        and raw_narrative.strip()
        and narrative_client.standalone_configured()
    ):
        validated = await _retry_standalone_narrative(
            episode,
            kept,
            composed,
            history_context,
            kept_names=kept_names,
            department_names=department_names,
            triage=triage,
        )
    if validated is not None:
        composed["narrative"] = validated

    yield _stage(episode, "gate", 80)
    gate = dict(episode.gate or {})
    gate.update(
        {
            "citations_verified": verified,
            "citations_dropped": dropped,
            "degraded": False,
            "fallback": False,
        }
    )
    # 修订机制：首版结果即 revision=1（由 v2.supersede_result 按平台口径递增），
    # 此后每接受一版 +1，旧版本进回看历史
    v2.supersede_result(episode, composed, gate, previous_gate=previous_gate)
    await _archive_with_reminder(session, episode)
    await session.commit()
    async for event in _broadcast_tail(episode):
        yield event


async def _finalize_fallback(
    session: AsyncSession, episode: Episode
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """兜底：有档位有科室，不装作有依据（docs/api.md 13 节）。

    已有非兜底的保存结果时（结果后补充/修订阶段失败），兜底模板不得覆盖
    旧结果：旧结论保留为当前展示，失败只落 gate 痕迹与前端通知；修订号与
    回看历史不动，下一次补充仍基于当前修订发起。
    """
    gate = dict(episode.gate or {})
    if episode.result is not None and not bool(gate.get("fallback")):
        # 一次平台失败不静默覆盖已核验结果：gate.fallback 不翻，旧结果免检
        gate["supplement_failed"] = True
        episode.gate = gate
        await _archive_with_reminder(session, episode)
        await session.commit()
        async for event in _broadcast_tail(episode):
            yield event
        return
    episode.result = compose.fallback_result()
    gate.update({"degraded": True, "fallback": True, "supplement_failed": False})
    episode.gate = gate
    await _archive_with_reminder(session, episode)
    await session.commit()
    async for event in _broadcast_tail(episode):
        yield event


async def _broadcast(
    episode: Episode,
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    """把已落库结论按流播出：红旗短路与幂等重放共用。"""
    gate = episode.gate or {}
    short_circuited = (
        bool(gate.get("red_flags")) or bool(gate.get("vital_alerts")) or bool(gate.get("crisis"))
    )
    yield _stage(episode, "normalize", 10)
    if not short_circuited:
        yield _stage(episode, "retrieve", 30)
        yield _stage(episode, "draft", 60)
    yield _stage(episode, "gate", 80)
    async for event in _broadcast_tail(episode):
        yield event


async def _broadcast_tail(
    episode: Episode,
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    gate = episode.gate or {}
    crisis_payload = gate.get("crisis")
    if isinstance(crisis_payload, dict):
        # 危机命中：固定应对走 safety 事件。纯危机没有分诊段落；与红旗/体征
        # 双命中时安全提示先说，已有急诊段落照播，done 仍只发一次
        yield ("safety", {"episode_id": episode.id, **crisis_payload})
        if episode.result is None:
            yield (
                "done",
                {
                    "episode_id": episode.id,
                    "triage": None,
                    "conditions_count": 0,
                    "gate": _gate_public(gate),
                    "degraded": False,
                    "reminder_created": _reminder_created(gate),
                    "revision": int(episode.revision or 0),
                },
            )
            return
    if episode.result is None and gate.get("not_understood"):
        yield (
            "notice",
            {
                "episode_id": episode.id,
                "kind": "not_understood",
                "text": compose.NOT_UNDERSTOOD_NOTICE,
            },
        )
        yield (
            "done",
            {
                "episode_id": episode.id,
                "triage": None,
                "conditions_count": 0,
                "gate": _gate_public(gate),
                "degraded": False,
                "reminder_created": _reminder_created(gate),
                "revision": int(episode.revision or 0),
            },
        )
        return
    if episode.result is None and gate.get("no_conclusion"):
        # 删空不出档（约束四）：notice 给下一步指引，不发任何分诊段落
        yield (
            "notice",
            {
                "episode_id": episode.id,
                "kind": "no_conclusion",
                "text": compose.NO_CONCLUSION_NOTICE,
            },
        )
        yield (
            "done",
            {
                "episode_id": episode.id,
                "triage": None,
                "conditions_count": 0,
                "gate": _gate_public(gate),
                "degraded": False,
                "reminder_created": _reminder_created(gate),
                "revision": int(episode.revision or 0),
            },
        )
        return
    result = episode.result or {}
    # 修订通知（审计问题 6）：revision>=2 说明这一版是结果后补充修订出来的。
    # 只在流里发，详情不带——否则每次重开历史都喊一次更新。补充失败与兜底
    # 路径不发（旧结果照旧，见下方 supplement_failed）。
    revision = int(episode.revision or 0)
    if revision >= 2 and not bool(gate.get("supplement_failed")):
        yield (
            "notice",
            {
                "episode_id": episode.id,
                "kind": "result_updated",
                "text": compose.RESULT_UPDATED_NOTICE,
                "revision": revision,
            },
        )
    if result.get("out_of_coverage"):
        yield (
            "notice",
            {
                "episode_id": episode.id,
                "kind": "out_of_coverage",
                "text": compose.COVERAGE_NOTE,
            },
        )
    if bool(gate.get("supplement_failed")):
        # 补充失败保结果：先说明本次补充未成功，旧结论照播
        yield (
            "notice",
            {
                "episode_id": episode.id,
                "kind": "supplement_failed",
                "text": compose.SUPPLEMENT_FAILED_NOTICE,
            },
        )
    items = _citation_items(episode)
    if items:
        yield ("citation", {"episode_id": episode.id, "items": items})
    degraded = bool(result.get("degraded"))
    if degraded:
        yield _stage(episode, "compose", 95, compose.STAGE_TEXTS["degraded"])
    else:
        yield _stage(episode, "compose", 95)
    narrative_text = result.get("narrative")
    if isinstance(narrative_text, str) and narrative_text:
        # N3：叙述随既有 result_section 通道下发（不新增事件类型）；叙述缺席
        # 时此段不发，表单照常。
        yield (
            "result_section",
            {"episode_id": episode.id, "section": "narrative", "payload": narrative_text},
        )
    yield (
        "result_section",
        {
            "episode_id": episode.id,
            "section": "triage",
            "payload": {
                "triage": result.get("triage"),
                "triage_label": result.get("triage_label"),
                "urgency_note": result.get("urgency_note"),
            },
        },
    )
    yield (
        "result_section",
        {
            "episode_id": episode.id,
            "section": "department",
            "payload": {
                "department_primary": result.get("department_primary"),
                "department_secondary": result.get("department_secondary"),
            },
        },
    )
    yield (
        "result_section",
        {
            "episode_id": episode.id,
            "section": "conditions",
            "payload": result.get("conditions", []),
        },
    )
    yield (
        "result_section",
        {"episode_id": episode.id, "section": "prep", "payload": result.get("prep", {})},
    )
    yield (
        "result_section",
        {"episode_id": episode.id, "section": "disclaimer", "payload": compose.DISCLAIMER},
    )
    yield (
        "done",
        {
            "episode_id": episode.id,
            "triage": result.get("triage"),
            "conditions_count": len(_mapping_list(result.get("conditions"))),
            "gate": _gate_public(episode.gate or {}),
            "degraded": degraded,
            "reminder_created": _reminder_created(episode.gate or {}),
            "revision": int(episode.revision or 0),
        },
    )


def _citation_items(episode: Episode) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    result = episode.result or {}
    conditions = result.get("conditions")
    for condition in conditions if isinstance(conditions, list) else []:
        if isinstance(condition, dict):
            evidence = condition.get("evidence")
            for entry in evidence if isinstance(evidence, list) else []:
                if isinstance(entry, dict):
                    items.append(dict(entry))
    return items


def _reminder_created(gate: dict[str, object]) -> bool:
    """归档时是否建了提醒：存 gate 供流重放与详情共用，不进公开 gate 面。"""
    return bool(gate.get("reminder_created", False))


def _platform_audit(result: Mapping[str, object]) -> dict[str, str] | None:
    """平台回显的运行标识：工作流版本，加上我们发出去、平台原样带回的 request_id。

    用途只有事后复核——按 request_id 定位平台侧运行记录，核对当时跑的是哪个
    工作流版本。不参与门控判定，也不进 _gate_public 的公开面（前端不渲染）。
    任一项缺失或不是非空字符串就不算一次可复核的调用，返回 None。
    """
    request_id = result.get("request_id")
    workflow_version = result.get("workflow_version")
    if not isinstance(request_id, str) or not request_id:
        return None
    if not isinstance(workflow_version, str) or not workflow_version:
        return None
    return {"platform_request_id": request_id, "workflow_version": workflow_version}


def _record_platform_audit(episode: Episode, result: Mapping[str, object]) -> None:
    """把本次调用的审计值落在 gate.platform。"""
    audit = _platform_audit(result)
    if audit is None:
        return
    gate = dict(episode.gate or {})
    gate["platform"] = audit
    # JSONB 原地改不会被 SQLAlchemy 侦测，必须整赋回去
    episode.gate = gate


def _audit_public(episode: Episode) -> dict[str, str] | None:
    """详情下发的审计值：不调平台的路径与加审计之前的记录都没有该键，为 null。"""
    stored = (episode.gate or {}).get("platform")
    if not isinstance(stored, dict):
        return None
    request_id = stored.get("platform_request_id")
    workflow_version = stored.get("workflow_version")
    if not isinstance(request_id, str) or not isinstance(workflow_version, str):
        return None
    return {"platform_request_id": request_id, "workflow_version": workflow_version}


def _gate_public(gate: dict[str, object]) -> dict[str, object]:
    return {
        "red_flags": gate.get("red_flags", []),
        # 数值体征命中：规则 id、测量时间与触发值，与 red_flags 并列可审计
        "vital_alerts": gate.get("vital_alerts", []),
        "citations_verified": gate.get("citations_verified", 0),
        "citations_dropped": gate.get("citations_dropped", 0),
        "clarify_rounds": gate.get("clarify_rounds", 0),
        "degraded": gate.get("degraded", False),
        "fallback": gate.get("fallback", False),
        # 平台 16.3.4.x 的检索诊断：只在兜底出现，值原样透传，供排查兜底原因
        "retrieval": gate.get("retrieval"),
        # 平台业务体错误码（如 2005 INVALID_REQUEST）：内部分析用，不下发用户文案
        "platform_error": gate.get("platform_error"),
        # 危机处置载荷与没听懂标记：前端据此渲染对应卡片
        "crisis": gate.get("crisis"),
        "not_understood": gate.get("not_understood", False),
        # 覆盖范围版标记（issue #23 三出口之二）
        "out_of_coverage": gate.get("out_of_coverage", False),
        # 删空不出档标记（约束四）：前端据此渲染对应卡片
        "no_conclusion": gate.get("no_conclusion", False),
        # 补充失败保结果标记：当前结果仍是上一次已核验版本，前端据此渲染
        # 补充失败说明（文案随 notice 事件与详情的 supplement_failed_notice）
        "supplement_failed": gate.get("supplement_failed", False),
        # 4004 内容拒收标记（审计问题 2）：非医疗输入按没听懂出口处理的
        # 排查痕迹；诊断语义，不携带任何用户文案
        "content_rejected": gate.get("content_rejected", False),
        # 本次请求是否带体征与设备数据（只有条数，没有数值）：用于回答
        # 「模型到底看没看到这条体温」，见 docs/vitals-evidence.md
        "observations": gate.get("observations"),
        # 病例上下文回执（issue #108）：实际出站的 id、没发出去的原因与内容
        # 指纹，前端据此如实解释「你选的这份为什么没发」。没有病例正文
        "clinical_records": gate.get("clinical_records"),
    }


# ---- 读写端点 ----


def _visible_episodes(query: Select[Episode], user_id: int) -> Select[Episode]:
    """档案可见口径：本人 + 非未听懂终态。

    列表与近 90 天计数共用同一条谓词，保证 overview 的 episodes_90d 与列表
    默认视图逐行一致（审计问题 11）。
    """
    return query.where(Episode.user_id == user_id).where(NOT_UNDERSTOOD_TERMINAL)


def _summary(episode: Episode) -> dict[str, object]:
    result = episode.result or {}
    triage = result.get("triage")
    return {
        "id": episode.id,
        "status": episode.status,
        "created_at": format_shanghai(episode.created_at),
        "saved_at": format_shanghai(episode.saved_at) if episode.saved_at else None,
        "complaint_excerpt": compose.excerpt(episode.complaint_text),
        "triage": triage,
        "triage_label": compose.TRIAGE_LABELS.get(str(triage)),
        "department_primary": result.get("department_primary"),
        "degraded": bool(result.get("degraded")),
    }


async def list_episodes(
    session: AsyncSession,
    user_id: int,
    page: int,
    size: int,
    statuses: list[str],
    triages: list[str],
) -> dict[str, object]:
    query = _visible_episodes(select(Episode), user_id)
    if statuses:
        query = query.where(Episode.status.in_(statuses))
    if triages:
        query = query.where(func.jsonb_extract_path_text(Episode.result, "triage").in_(triages))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = (
        (
            await session.execute(
                query.order_by(Episode.created_at.desc()).offset((page - 1) * size).limit(size)
            )
        )
        .scalars()
        .all()
    )
    return {
        "records": [_summary(row) for row in rows],
        "total": int(total or 0),
        "page": page,
        "size": size,
    }


def _turns(episode: Episode) -> list[dict[str, object]]:
    """对话流（审计问题 7）：把回答台账还原成追问与补充的往返记录。

    台账只存 question_id 与动作，问题原文在 clarify_state["questions"] 里；
    问题已不在台账里（老数据）时 question 为 null，不猜原文。缺字段的行
    跳过，不报错。
    """
    state = episode.clarify_state or {}
    stored = state.get("questions")
    questions = stored if isinstance(stored, dict) else {}
    raw_revisions = state.get("answer_revisions")
    revisions = raw_revisions if isinstance(raw_revisions, dict) else {}
    ledger = episode.raw_answers
    turns: list[dict[str, object]] = []
    for row in ledger if isinstance(ledger, list) else []:
        if not isinstance(row, dict):
            continue
        action = row.get("action")
        if not isinstance(action, str) or action not in v2.ANSWER_ACTIONS:
            continue
        question_id = row.get("question_id")
        question: str | None = None
        if isinstance(question_id, str):
            entry = questions.get(question_id)
            if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                question = str(entry["text"])
        text = row.get("text")
        answer_id = row.get("answer_id")
        revision = revisions.get(answer_id) if isinstance(answer_id, str) else None
        turns.append(
            {
                "kind": "supplement" if question_id is None else "clarify",
                "question": question,
                "action": action,
                "text": text if isinstance(text, str) else "",
                "revision": revision if isinstance(revision, int) else None,
            }
        )
    return turns


async def episode_detail(session: AsyncSession, user_id: int, episode_id: int) -> dict[str, object]:
    episode = await _load_owned(session, user_id, episode_id)
    state = episode.clarify_state or {}
    clarify = None
    if episode.status == STATUS_CLARIFYING:
        clarify = {
            "asked_count": state.get("asked_count", 0),
            "limit": v2.ask_limit_for(episode),
            "skipped": bool(state.get("skipped", False)),
            "pending": state.get("pending"),
        }
    return {
        "episode": {
            "id": episode.id,
            "status": episode.status,
            "created_at": format_shanghai(episode.created_at),
            "saved_at": format_shanghai(episode.saved_at) if episode.saved_at else None,
            "expires_at": format_shanghai(episode.expires_at),
            "complaint_text": episode.complaint_text,
            "revision": int(episode.revision or 0),
        },
        "normalized": episode.normalized or {},
        "self_attribution": episode.self_attribution,
        "env": episode.env,
        "clarify": clarify,
        "result": episode.result,
        "gate": _gate_public(episode.gate or {}),
        # 没听懂终态通知文案：历史重开没有 notice 事件，前端用详情补回通知卡
        # （机制对齐删空与补充失败通知）
        "not_understood_notice": compose.NOT_UNDERSTOOD_NOTICE
        if bool((episode.gate or {}).get("not_understood"))
        else None,
        # 删空通知文案随详情下发（N1b）：前端不再镜像 compose 的文案
        "no_conclusion_notice": compose.NO_CONCLUSION_NOTICE
        if bool((episode.gate or {}).get("no_conclusion"))
        else None,
        # 补充失败通知文案：仅 gate.supplement_failed 时非空，告知当前结果
        # 仍是上一次已核验版本
        "supplement_failed_notice": compose.SUPPLEMENT_FAILED_NOTICE
        if bool((episode.gate or {}).get("supplement_failed"))
        else None,
        "reminder_created": _reminder_created(episode.gate or {}),
        # 对话流（审计问题 7）：追问回答与结果后补充的往返，供历史重开回显
        "turns": _turns(episode),
        "profile_snapshot": episode.profile_snapshot or {},
        "result_history": episode.result_history or [],
        # 平台审计值：仅供排查与复核，前端不渲染
        "audit": _audit_public(episode),
        "disclaimer": compose.DISCLAIMER,
    }


async def delete_episode(session: AsyncSession, user_id: int, episode_id: int) -> None:
    episode = await _load_owned(session, user_id, episode_id)
    await session.delete(episode)
    await session.commit()


async def saved_triage_points(
    session: AsyncSession, user_id: int, since: datetime, limit: int
) -> list[dict[str, object]]:
    """已保存问诊的档位序列（档案聚合用），时间倒序取最近的 limit 条。未听懂
    终态不算完成的问诊，不进序列（PR-C）。"""
    rows = (
        (
            await session.execute(
                select(Episode)
                .where(Episode.user_id == user_id, Episode.status == STATUS_SAVED)
                .where(Episode.created_at >= since)
                .where(NOT_UNDERSTOOD_TERMINAL)
                .order_by(Episode.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "at": format_shanghai(row.created_at),
            "triage": (row.result or {}).get("triage"),
        }
        for row in rows
    ]


async def episode_count(session: AsyncSession, user_id: int, since: datetime) -> int:
    """近 90 天问诊数：与列表默认视图同一谓词，只多一个时间窗（审计问题 11）。

    `latest_triage` 仍只取已保存的问诊（saved），与计数口径不同。
    """
    query = _visible_episodes(select(Episode), user_id).where(Episode.created_at >= since)
    return int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)


async def latest_saved_triage(session: AsyncSession, user_id: int) -> str | None:
    row = await session.scalar(
        select(Episode)
        .where(Episode.user_id == user_id, Episode.status == STATUS_SAVED)
        .where(NOT_UNDERSTOOD_TERMINAL)
        .order_by(Episode.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    triage = (row.result or {}).get("triage")
    return str(triage) if triage else None


async def saved_symptom_texts(session: AsyncSession, user_id: int, since: datetime) -> list[str]:
    """已保存问诊的 symptom 折算文本（档案聚合的关键词统计用）。未听懂终态
    没有归一化结果，也不进关键词统计（PR-C）。"""
    rows = (
        (
            await session.execute(
                select(Episode.normalized)
                .where(Episode.user_id == user_id, Episode.status == STATUS_SAVED)
                .where(Episode.created_at >= since)
                .where(NOT_UNDERSTOOD_TERMINAL)
            )
        )
        .scalars()
        .all()
    )
    texts: list[str] = []
    for normalized in rows:
        if not isinstance(normalized, dict):
            continue
        symptom = normalized.get("symptom")
        if isinstance(symptom, list):
            texts.extend(str(item) for item in symptom if isinstance(item, str))
    return texts


__all__ = [
    "create_episode",
    "delete_episode",
    "episode_count",
    "episode_detail",
    "episode_events",
    "list_episodes",
    "latest_saved_triage",
    "parse_idempotency_key",
    "retry_episode",
    "saved_symptom_texts",
    "saved_triage_points",
    "skip_clarify",
    "submit_answer",
]
