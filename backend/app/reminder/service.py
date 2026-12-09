"""提醒业务：创建（问诊保存触发）、按日列表与响应（随访 / 复查 / 用药）。

随访两层（api.md 10.2）：第一层是固定八条优先级规则表给档位与文案，
安全优先——红旗命中（含 note 文本）恒为急诊；第二层 supplement 只在
clinic 档生成，超时或校验不过整层为 null，响应仍是成功。叙述是额外的
第一层沟通层，由独立叙述子流生成、过 N3 后随响应返回；它缺席时前两层
一字不改，急诊与结案档根本不生成。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import narrative, narrative_client, redflag
from app.agent.normalize import COLLOQUIAL_MAP
from app.common.clock import SHANGHAI, format_shanghai, now_shanghai
from app.common.codes import ErrorCode
from app.common.errors import BizException
from app.episode import compose
from app.episode.models import Episode
from app.reminder import models as m
from app.reminder import platform

logger = logging.getLogger(__name__)

RECHECK_EARLIEST_DAYS = 3
RECHECK_LATEST_DAYS = 14
RECHECK_HOUR = time(9, 0)
FOLLOWUP_AFTER = timedelta(hours=48)
# 八条规则键 → 16.5.1 的 reason 枚举（平台只认这四个 clinic 语义）
PLATFORM_REASON: dict[str, str] = {
    "worse": "worsened",
    "new_symptom_not_visited": "new_symptom",
    "new_symptom_visited": "worsened_after_visit",
    "not_relieved_not_visited": "not_relieved",
    "not_relieved_visited": "worsened_after_visit",
}

SNOOZE_STEP = timedelta(hours=1)
SNOOZE_LIMIT = 2
FOLLOWUP_CALL_TIMEOUT = 8.0
# 叙述子流冷启动实测 10.1 秒，热态约 4 秒；与第二层并发，取两者的上界
FOLLOWUP_NARRATIVE_TIMEOUT = 15.0

# 随访提醒文案按时态生成（读取时按 due_at 判定，库存 body 只是创建时的快照）：
# 已到期与未到期是两种口径，创建时无法预知读取时点，所以读取时重算。
FOLLOWUP_BODY_DUE = "到时间了，请复评这次不适；症状加重或出现新情况，立即前往急诊。"
FOLLOWUP_BODY_UPCOMING = (
    "将于 {due_date} 到期，到时请复评这次不适；症状加重或出现新情况，立即前往急诊。"
)
FOLLOWUP_TITLE_PREFIX = "复评提醒："
FOLLOWUP_TITLE_FALLBACK = "复评提醒"


def _followup_title(complaint: str | None) -> str:
    """随访标题与档案列表同一口径：主诉摘要，超长按 compose.excerpt 截断。"""
    if not complaint:
        return FOLLOWUP_TITLE_FALLBACK
    return f"{FOLLOWUP_TITLE_PREFIX}{compose.excerpt(complaint)}"


# 随访第一层：固定八条优先级规则，自上而下首条命中即用。
# 安全优先：红旗恒急诊；闭合类规则放最后。
FOLLOWUP_RULES: tuple[tuple[str, str, str], ...] = (
    ("red_flag", "emergency", "出现需要立即处理的征象，请立即就医"),
    ("worse", "clinic", "症状较上次加重，建议尽快就诊"),
    ("new_symptom_not_visited", "clinic", "出现新的不适，建议就诊评估"),
    ("new_symptom_visited", "clinic", "已就诊但仍有新的不适，建议复诊"),
    ("not_relieved_not_visited", "clinic", "症状未缓解，建议尽快就诊"),
    ("not_relieved_visited", "clinic", "已就诊但症状未缓解，建议复诊"),
    ("relieved", "closed", "症状已好转，本次随访结束"),
    ("visited", "closed", "已就诊，本次随访结束"),
)

RECHECK_EARLIEST_DAYS = 3
RECHECK_LATEST_DAYS = 14
RECHECK_HOUR = time(9, 0)
# planned 改期的上界：一年内回诊
RESCHEDULE_DAYS = 365
FOLLOWUP_AFTER = timedelta(hours=48)


def _recheck_due(created_at: datetime, recheck_date: str | None) -> datetime:
    """recheck_date（yyyy-MM-dd）须落在创建日（上海日）+ 3..14 天，缺省 +3 天。"""
    # created_at 是 TIMESTAMPTZ，asyncpg 读出来是 UTC；日期口径必须按项目时区切，
    # 否则 UTC 16:00 之后创建（上海次日凌晨）的提醒会早一天，与按日列表的上海切日不一致。
    created_day = created_at.astimezone(SHANGHAI).date()
    earliest = created_day + timedelta(days=RECHECK_EARLIEST_DAYS)
    latest = created_day + timedelta(days=RECHECK_LATEST_DAYS)
    if recheck_date is None or recheck_date == "":
        due_date = earliest
    else:
        try:
            due_date = date.fromisoformat(recheck_date)
        except ValueError:
            raise BizException(ErrorCode.INVALID_PARAM, "recheck_date 须为 yyyy-MM-dd") from None
    if not earliest <= due_date <= latest:
        raise BizException(
            ErrorCode.INVALID_PARAM,
            f"recheck_date 须在 {earliest.isoformat()} 到 {latest.isoformat()} 之间",
        )
    return datetime.combine(due_date, RECHECK_HOUR, tzinfo=SHANGHAI)


def _reschedule_due(raw: object) -> datetime | None:
    """planned 的可选改期：yyyy-MM-dd，今天到一年后，落当日 09:00（与 _recheck_due 同口径）。

    只有字段缺席（None）表示不改期；空串是客户端 bug，静默忽略会让用户误以为改期成功。
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise BizException(ErrorCode.INVALID_PARAM, "due_date 须为 yyyy-MM-dd")
    try:
        target = date.fromisoformat(raw)
    except ValueError:
        raise BizException(ErrorCode.INVALID_PARAM, "due_date 须为 yyyy-MM-dd") from None
    today = now_shanghai().date()
    latest = today + timedelta(days=RESCHEDULE_DAYS)
    if not today <= target <= latest:
        raise BizException(
            ErrorCode.INVALID_PARAM,
            f"due_date 须在 {today.isoformat()} 到 {latest.isoformat()} 之间",
        )
    return datetime.combine(target, RECHECK_HOUR, tzinfo=now_shanghai().tzinfo)


def create_episode_reminder(
    *,
    user_id: int,
    episode_id: int,
    created_at: datetime,
    triage: str,
    recheck_date: str | None,
    complaint: str | None = None,
) -> m.Reminder | None:
    """按档位创建提醒，只构造不落库（调用方统一提交，保证原子性）。

    emergency 与未知档位返回 None：api.md 5.7 的"忽略该字段"，不猜提醒。
    """
    if triage == "emergency":
        return None
    if triage == "self_observe":
        return m.Reminder(
            user_id=user_id,
            episode_id=episode_id,
            kind=m.KIND_FOLLOWUP,
            status=m.STATUS_PENDING,
            due_at=created_at + FOLLOWUP_AFTER,
            title=_followup_title(complaint),
            # 创建时的快照；读取时按 due_at 重算时态文案，见 _followup_body
            body=FOLLOWUP_BODY_DUE,
        )
    if triage == "clinic":
        return m.Reminder(
            user_id=user_id,
            episode_id=episode_id,
            kind=m.KIND_RECHECK,
            status=m.STATUS_PENDING,
            due_at=_recheck_due(created_at, recheck_date),
            title="门诊就诊提醒",
            body="按问诊建议尽快就诊，带上问诊记录与正在服用的药物清单。",
        )
    return None


async def pending_counts(session: AsyncSession, user_id: int) -> dict[str, int]:
    """按 kind 数待处理提醒（档案聚合用）。未处理不等于未到期，口径就是 status=pending。"""
    rows = (
        await session.execute(
            select(m.Reminder.kind, func.count())
            .where(m.Reminder.user_id == user_id, m.Reminder.status == m.STATUS_PENDING)
            .group_by(m.Reminder.kind)
        )
    ).all()
    counts = {kind: int(count) for kind, count in rows}
    return {
        "total": sum(counts.values()),
        "medication": counts.get(m.KIND_MEDICATION, 0),
        "followup": counts.get(m.KIND_FOLLOWUP, 0),
        "recheck": counts.get(m.KIND_RECHECK, 0),
    }


# ---- 按日列表（api.md 10.1） ----


def _followup_body(due_at: datetime) -> str:
    """随访文案按时态生成：due_at 不晚于当前时刻即视为已到期（含同一时刻）。"""
    if due_at <= now_shanghai():
        return FOLLOWUP_BODY_DUE
    due_date = due_at.astimezone(SHANGHAI).strftime("%Y-%m-%d")
    return FOLLOWUP_BODY_UPCOMING.format(due_date=due_date)


def _reminder_out(row: m.Reminder, source_excerpt: str | None = None) -> dict[str, object]:
    body: str | None = row.body
    title = row.title
    if row.kind == m.KIND_FOLLOWUP:
        body = _followup_body(row.due_at)
        # 历史行存的是旧固定标题；有来源主诉时按同一口径现算，旧提醒也能辨识。
        if source_excerpt:
            title = _followup_title(source_excerpt)
    source_episode_id = row.episode_id if row.kind in {m.KIND_FOLLOWUP, m.KIND_RECHECK} else None
    return {
        "id": row.id,
        "kind": row.kind,
        "due_at": format_shanghai(row.due_at),
        "status": row.status,
        "title": title,
        "body": body,
        "snooze_count": row.snooze_count,
        "source_excerpt": source_excerpt,
        "source_episode_id": source_episode_id,
    }


async def list_reminders(
    session: AsyncSession, user_id: int, day: str, kind: str | None
) -> dict[str, object]:
    """按日返回三组提醒，不给分页。文案已由后端模板拼装。"""
    try:
        target = date.fromisoformat(day)
    except ValueError:
        raise BizException(ErrorCode.INVALID_PARAM, "date 须为 yyyy-MM-dd") from None
    start = datetime.combine(target, time(0, 0), tzinfo=now_shanghai().tzinfo)
    end = start + timedelta(days=1)

    query = select(m.Reminder).where(
        m.Reminder.user_id == user_id,
        m.Reminder.due_at >= start,
        m.Reminder.due_at < end,
    )
    if kind is not None:
        query = query.where(m.Reminder.kind == kind)
    rows = (await session.execute(query.order_by(m.Reminder.due_at.asc()))).scalars().all()

    # 来源摘要按本页 episode_id 一次查完，不逐条回表。同日合并的复查只挂首个问诊，
    # 摘要也就只代表那一问诊，不假装聚合（api.md 10.1）。
    episode_ids = {row.episode_id for row in rows if row.episode_id is not None}
    excerpts: dict[int, str] = {}
    if episode_ids:
        pairs = await session.execute(
            select(Episode.id, Episode.complaint_text).where(
                Episode.user_id == user_id, Episode.id.in_(episode_ids)
            )
        )
        excerpts = {episode_id: compose.excerpt(complaint) for episode_id, complaint in pairs}

    groups: dict[str, list[dict[str, object]]] = {
        "medication": [],
        "followup": [],
        "recheck": [],
    }
    pending = 0
    for row in rows:
        if row.status == m.STATUS_PENDING:
            pending += 1
        source = excerpts.get(row.episode_id) if row.episode_id is not None else None
        groups.setdefault(row.kind, []).append(_reminder_out(row, source))
    return {"groups": groups, "pending_count": pending}


# ---- 响应（api.md 10.2） ----


async def _load_owned(session: AsyncSession, user_id: int, reminder_id: int) -> m.Reminder:
    row = await session.get(m.Reminder, reminder_id)
    if row is None or row.user_id != user_id:
        raise BizException(ErrorCode.REMINDER_NOT_FOUND_OR_DONE, "提醒不存在")
    return row


async def respond(
    session: AsyncSession, user_id: int, reminder_id: int, payload: Mapping[str, object]
) -> dict[str, object]:
    row = await _load_owned(session, user_id, reminder_id)
    if row.status != m.STATUS_PENDING:
        raise BizException(ErrorCode.REMINDER_NOT_FOUND_OR_DONE, "提醒已处理", http_status=409)
    action = str(payload.get("action", ""))

    if row.kind == m.KIND_FOLLOWUP:
        return await _respond_followup(session, user_id, row, payload, action)
    if row.kind == m.KIND_RECHECK:
        data = _respond_recheck(row, action, payload.get("due_date"))
    elif row.kind == m.KIND_MEDICATION:
        data = _respond_medication(row, action)
    else:
        raise BizException(ErrorCode.REMINDER_NOT_FOUND_OR_DONE, "提醒不存在")
    # recheck 与 medication 路径在此统一提交（followup 在自己的流程里已提交）
    await session.commit()
    return data


def _respond_recheck(row: m.Reminder, action: str, due_date: object = None) -> dict[str, object]:
    if action not in ("visited", "planned", "improved"):
        raise BizException(ErrorCode.INVALID_PARAM, "recheck 动作须为 visited/planned/improved")
    if action != "planned" and due_date is not None:
        raise BizException(ErrorCode.INVALID_PARAM, "只有 planned 可以改期")
    if action != "planned":
        row.status = m.STATUS_DONE
        return {"status": row.status}
    row.status = m.STATUS_PENDING  # 还没去但要安排：保留待办
    moved = _reschedule_due(due_date)
    if moved is not None:
        row.due_at = moved
    return {"status": row.status}


def _respond_medication(row: m.Reminder, action: str) -> dict[str, object]:
    if action == "taken" or action == "skipped":
        row.status = m.STATUS_DONE
        return {"status": row.status}
    if action == "snooze":
        if row.snooze_count >= SNOOZE_LIMIT:
            raise BizException(ErrorCode.REMINDER_NOT_FOUND_OR_DONE, "提醒已处理", http_status=409)
        row.snooze_count += 1
        row.due_at = now_shanghai() + SNOOZE_STEP
        row.status = m.STATUS_PENDING
        return {"status": row.status, "due_at": format_shanghai(row.due_at)}
    raise BizException(ErrorCode.INVALID_PARAM, "medication 动作须为 taken/skipped/snooze")


def _check_followup_answers(payload: Mapping[str, object]) -> tuple[dict[str, str], str]:
    if str(payload.get("action", "")) != "answer":
        raise BizException(ErrorCode.INVALID_PARAM, "followup 动作须为 answer")
    raw = payload.get("answers")
    answers_raw = raw if isinstance(raw, dict) else {}
    answers: dict[str, str] = {}
    for key, allowed in (
        ("relieved", ("yes", "no", "worse")),
        ("visited", ("yes", "no")),
        ("new_symptom", ("yes", "no")),
    ):
        value = str(answers_raw.get(key, ""))
        if value not in allowed:
            raise BizException(ErrorCode.INVALID_PARAM, f"answers.{key} 取值不合法")
        answers[key] = value
    note_raw = payload.get("note")
    note = str(note_raw) if note_raw is not None else ""
    if len(note) > 200:
        raise BizException(ErrorCode.INVALID_PARAM, "note 不能超过 200 字")
    return answers, note


def _apply_followup_rules(answers: Mapping[str, str], note: str) -> tuple[str, str, str]:
    """八条规则表按序判定。红旗先于一切：note 里冒出红旗词直接急诊。"""
    if redflag.detect(note):
        level, text = "emergency", "出现需要立即处理的征象，请立即就医"
        return level, text, "red_flag"
    markers = {
        "worse": answers.get("relieved") == "worse",
        "new_symptom_not_visited": answers.get("new_symptom") == "yes"
        and answers.get("visited") == "no",
        "new_symptom_visited": answers.get("new_symptom") == "yes"
        and answers.get("visited") == "yes",
        "not_relieved_not_visited": answers.get("relieved") == "no"
        and answers.get("visited") == "no",
        "not_relieved_visited": answers.get("relieved") == "no" and answers.get("visited") == "yes",
        "relieved": answers.get("relieved") == "yes",
        "visited": answers.get("visited") == "yes",
    }
    for reason, level, text in FOLLOWUP_RULES:
        if reason == "red_flag":
            continue
        if markers.get(reason):
            return level, text, reason
    # answers 全部合法时不可能走到这里；保守给观察档
    return "self_observe", "继续观察，症状加重再就诊", "fallback"


def _followup_catalogs(symptom_text: str) -> dict[str, object]:
    """第二层的受控目录。观察项来自归一化映射表的临床词面 + 两条通用项。"""
    surfaces = sorted(
        {clinical for _, clinical in COLLOQUIAL_MAP if len(clinical) >= 2},
        key=len,
        reverse=True,
    )
    watch_for = [
        {"id": f"obs-{index}", "text": f"{surface}是否仍存在或加重"}
        for index, surface in enumerate(surface for surface in surfaces if surface in symptom_text)
    ]
    watch_for.append({"id": f"obs-{len(watch_for)}", "text": "日常活动是否受影响"})
    questions = [{"id": "q-0", "text": "这次不适对日常活动有什么影响？"}]
    return {
        "version": "clear-complaint.followup.catalog.v1",
        "watch_for": watch_for,
        "questions": questions,
    }


def _flattened_prep(result: Mapping[str, object]) -> list[str]:
    """prepare_idx 的全局下标口径：bring 全部 → describe 全部 → go_now 全部（16.5.3）。"""
    prep = result.get("prep")
    items: list[str] = []
    if not isinstance(prep, dict):
        return items
    for group in ("bring", "describe", "go_now"):
        entries = prep.get(group)
        if isinstance(entries, list):
            items.extend(str(entry) for entry in entries if isinstance(entry, str))
    return items


async def _build_supplement_request(
    episode: Episode,
    answers: Mapping[str, str],
    note: str,
    level: str,
    reason: str,
    text: str,
    followup_id: int,
) -> dict[str, object]:
    normalized = episode.normalized or {}
    symptom_raw = normalized.get("symptom")
    symptom = " ".join(str(item) for item in (symptom_raw if isinstance(symptom_raw, list) else []))
    return {
        "schema_version": "clear-complaint.followup-supplement.request.v1",
        "episode_id": str(episode.id),
        "followup_id": str(followup_id),
        "request_id": f"fu{followup_id}-{reason}",
        "first_layer": {
            "level": level,
            "reason": PLATFORM_REASON.get(reason, reason),
            "text": text,
        },
        "answers": dict(answers),
        "note": note,
        "normalized_snapshot": {"symptom": symptom, "duration": normalized.get("duration_text")},
        "original_result": {
            "triage": (episode.result or {}).get("triage"),
            "department_primary": (episode.result or {}).get("department_primary"),
            "prep": (episode.result or {}).get("prep", {}),
        },
        "catalogs": _followup_catalogs(symptom),
    }


def _validate_supplement(
    raw: object, catalog: Mapping[str, object], prep_items: list[str]
) -> dict[str, object] | None:
    """第二层校验：watch_for 只能来自本轮目录，prepare_idx 须落在展开表内。"""
    if not isinstance(raw, dict):
        return None
    catalog_watch = catalog.get("watch_for")
    allowed_texts = {
        str(entry.get("text", ""))
        for entry in (catalog_watch if isinstance(catalog_watch, list) else [])
        if isinstance(entry, dict)
    }
    watch_for = raw.get("watch_for")
    kept_watch = [
        str(item)
        for item in (watch_for if isinstance(watch_for, list) else [])
        if str(item) in allowed_texts
    ]
    prepare_idx_raw = raw.get("prepare_idx")
    seen_idx: set[int] = set()
    kept_idx: list[int] = []
    for item in prepare_idx_raw if isinstance(prepare_idx_raw, list) else []:
        if isinstance(item, bool) or not isinstance(item, (int, str)):
            continue
        index = int(item)
        if 0 <= index < len(prep_items) and index not in seen_idx:
            seen_idx.add(index)
            kept_idx.append(index)
    question = raw.get("next_question")
    if not isinstance(question, str) or not question.strip():
        return None
    if not kept_watch:
        return None
    return {"watch_for": kept_watch, "prepare_idx": kept_idx, "next_question": question.strip()}


async def _respond_followup(
    session: AsyncSession,
    user_id: int,
    row: m.Reminder,
    payload: Mapping[str, object],
    action: str,
) -> dict[str, object]:
    answers, note = _check_followup_answers(payload)
    level, text, reason = _apply_followup_rules(answers, note)
    row.status = m.STATUS_DONE

    record = m.FollowupRecord(
        user_id=user_id,
        reminder_id=row.id,
        episode_id=row.episode_id,
        answers=dict(answers),
        note=note or None,
        advice_level=level,
        advice_text=text,
    )
    session.add(record)

    episode = await session.get(Episode, row.episode_id) if row.episode_id is not None else None
    # 16.5.1 适用条件：只有自我观察档的问诊才有随访补充；
    # clinic 走复查提醒、emergency 不建随访
    observe_followup = (
        level == "clinic"
        and episode is not None
        and (episode.result or {}).get("triage") == "self_observe"
    )
    # 叙述是增益：急诊与结案档不生成，模型绝不碰急诊文案
    wants_narrative = (
        level in ("clinic", "self_observe")
        and episode is not None
        and narrative_client.standalone_configured()
    )
    supplement_task: asyncio.Task[dict[str, object] | None] | None = None
    narrative_task: asyncio.Task[str | None] | None = None
    if episode is not None and (observe_followup or wants_narrative):
        # 先拿记录主键：两层请求都要带 followup_id
        await session.flush()
        if observe_followup:
            supplement_task = asyncio.create_task(
                _generate_supplement(episode, answers, note, level, reason, text, record.id)
            )
        if wants_narrative:
            narrative_task = asyncio.create_task(
                _generate_followup_narrative(episode, answers, note, level, text, record.id)
            )

    supplement = await supplement_task if supplement_task is not None else None
    narrative_text = await narrative_task if narrative_task is not None else None
    if level == "clinic" and supplement is None:
        record.degraded = True
    record.supplement = supplement
    record.narrative = narrative_text

    next_reminder = (
        _next_reminder(
            user_id=user_id,
            episode_id=row.episode_id,
            level=level,
            answered_at=now_shanghai(),
            complaint=episode.complaint_text if episode is not None else None,
        )
        if row.episode_id is not None
        else None
    )
    if next_reminder is not None:
        session.add(next_reminder)
    await session.commit()

    data: dict[str, object] = {
        "status": row.status,
        "advice": {"level": level, "text": text, "narrative": narrative_text},
        "supplement": supplement,
        "reminder": _reminder_brief(next_reminder),
    }
    return data


def _reminder_brief(row: m.Reminder | None) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "kind": row.kind,
        "due_at": format_shanghai(row.due_at),
        "title": row.title,
    }


async def _generate_supplement(
    episode: Episode,
    answers: Mapping[str, str],
    note: str,
    level: str,
    reason: str,
    text: str,
    followup_id: int,
) -> dict[str, object] | None:
    """第二层：超时或校验不过整层为 null，主流程不能因此失败（16.2.4）。"""
    request = await _build_supplement_request(
        episode, answers, note, level, reason, text, followup_id
    )
    catalogs = request["catalogs"]
    if not isinstance(catalogs, dict):
        return None
    prep_items = _flattened_prep(episode.result or {})
    try:
        result = await asyncio.wait_for(
            platform.call_followup(request, platform.fresh_session_id()),
            timeout=FOLLOWUP_CALL_TIMEOUT,
        )
    except Exception:  # noqa: BLE001 - 第二层失败不影响第一层结论
        logger.warning("随访第二层调用失败 episode_id=%s", episode.id)
        return None
    if str(result.get("status", "")) != "supplement_ready":
        return None
    return _validate_supplement(result.get("supplement"), catalogs, prep_items)


_RELIEVED_COPY = {"yes": "比上次好一些", "no": "没有缓解", "worse": "比上次更严重"}
_VISITED_COPY = {"yes": "已经就诊", "no": "还没就诊"}
_NEW_SYMPTOM_COPY = {"yes": "出现了新的不舒服", "no": "没有新的不舒服"}


def _followup_turn(answers: Mapping[str, str], note: str, followup_id: int) -> dict[str, object]:
    """把结构化随访回答还原成一句原文，叙述子流只读原文台账。"""
    parts = [
        _RELIEVED_COPY[answers["relieved"]],
        _VISITED_COPY[answers["visited"]],
        _NEW_SYMPTOM_COPY[answers["new_symptom"]],
    ]
    text = "这次随访：" + "，".join(parts) + "。"
    if note:
        text += f"补充：{note}"
    return {"answer_id": f"fu{followup_id}", "question_id": None, "action": "answer", "text": text}


def _next_reminder(
    *,
    user_id: int,
    episode_id: int,
    level: str,
    answered_at: datetime,
    complaint: str | None,
) -> m.Reminder | None:
    """随访结论推出下一条提醒：clinic 复查（+3 天 09:00）、自我观察再复评（+48 小时）。

    急诊与结案不建：结论已经要求就医或已经结束，再堆一条待办只会分散注意力。
    文案与问诊保存时同一套模板，列表页的来源摘要仍按 episode_id 现算。
    """
    if level == "clinic":
        return m.Reminder(
            user_id=user_id,
            episode_id=episode_id,
            kind=m.KIND_RECHECK,
            status=m.STATUS_PENDING,
            due_at=_recheck_due(answered_at, None),
            title="门诊就诊提醒",
            body="按随访建议尽快就诊，带上问诊记录与正在服用的药物清单。",
        )
    if level == "self_observe":
        due_at = answered_at + FOLLOWUP_AFTER
        return m.Reminder(
            user_id=user_id,
            episode_id=episode_id,
            kind=m.KIND_FOLLOWUP,
            status=m.STATUS_PENDING,
            due_at=due_at,
            title=_followup_title(complaint),
            body=_followup_body(due_at),
        )
    return None


def _watch_for_copy(episode: Episode) -> list[str]:
    normalized = episode.normalized or {}
    symptom_raw = normalized.get("symptom")
    symptom = " ".join(str(item) for item in (symptom_raw if isinstance(symptom_raw, list) else []))
    watch = _followup_catalogs(symptom)["watch_for"]
    if not isinstance(watch, list):
        return []
    return [str(entry.get("text", "")) for entry in watch if isinstance(entry, dict)]


async def _generate_followup_narrative(
    episode: Episode,
    answers: Mapping[str, str],
    note: str,
    level: str,
    text: str,
    followup_id: int,
) -> str | None:
    """随访叙述：与问诊同一条独立叙述子流，失败或 N3 不过则缺席。

    draft 里多带的 advice 不是平台契约字段，叙述子流实测照收；它让模型
    讲的是本轮第一层结论，而不是重新判断。校验口径与问诊一致：条件名限
    已留存候选、科室限原结果、档位用本轮 level。
    """
    result = episode.result or {}
    raw_conditions = result.get("conditions")
    conditions = [
        row
        for row in (raw_conditions if isinstance(raw_conditions, list) else [])
        if isinstance(row, dict)
    ]
    departments = {
        str(value)
        for value in (result.get("department_primary"), result.get("department_secondary"))
        if value
    }
    narrative_input: dict[str, object] = {
        "complaint_text": episode.complaint_text,
        "answers": [
            *list(episode.raw_answers or []),
            _followup_turn(answers, note, followup_id),
        ],
        "draft": {
            "triage": level,
            "department_primary": str(result.get("department_primary", "") or ""),
            "department_secondary": result.get("department_secondary"),
            "conditions": conditions[:5],
            "advice": {"level": level, "text": text, "watch_for": _watch_for_copy(episode)},
        },
        # 随访叙述只讲这一问诊，不复用历史上下文
        "history_context": {"consultations": [], "medications": []},
        "profile_snapshot": dict(episode.profile_snapshot or {}),
    }
    try:
        value = await narrative_client.invoke_standalone_narrative(
            narrative_input, timeout_seconds=FOLLOWUP_NARRATIVE_TIMEOUT
        )
    except BizException as exc:
        logger.warning(
            "随访叙述调用失败，叙述缺席 episode_id=%s code=%s", episode.id, int(exc.code)
        )
        return None
    return narrative.validate(
        value,
        kept_names={str(row.get("name", "")) for row in conditions},
        department_names=departments,
        triage=level,
    )
