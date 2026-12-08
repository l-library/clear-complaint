import { request } from '@/request'
import { createIdempotencyKey } from '@/request/idempotency'
import { streamSse, type SseEvent } from '@/request/sse'

export interface Evidence {
  doc_title: string
  section: string | null
  quote: string
}

export interface Condition {
  name: string
  evidence: Evidence[]
}

export interface EpisodeResult {
  triage: 'emergency' | 'clinic' | 'self_observe'
  triage_label: string
  urgency_note: string
  department_primary: string
  department_secondary: string | null
  conditions: Condition[]
  prep: {
    bring: string[]
    describe: string[]
    go_now: string[]
  }
  disclaimer?: string
  degraded?: boolean
  /** N4（docs/narrative-layer.md）：平台生成的沟通叙述，已过后端断言后校验；未生成或校验不过时整个键不出现，缺席即不渲染 */
  narrative?: string | null
  /** 覆盖范围版（issue #23 三出口之二）：conditions 整节空，科室档位仅作参考 */
  out_of_coverage?: boolean
}

/** 单问协议（io.6 / request.v2）：一次一问，question_id 由后端赋号 */
export interface PendingQuestion {
  question_id: string
  purpose: string
  text: string
  can_skip: boolean
  not_understood?: boolean
}

export type AnswerAction = 'answer' | 'unknown' | 'skip'

/** 详情带回来的问诊轮次，用于重开历史时按顺序重放对话（无 turns 的老数据照旧只显示首句描述） */
export interface EpisodeTurn {
  kind: 'clarify' | 'supplement'
  question: string | null
  action: AnswerAction
  text: string
  /** 这条补充推出的结果版本；问诊追问不产生结果，恒为 null */
  revision: number | null
}

/** 危机处置载荷：固定文案与求助渠道，无分诊段落（issue #23 第 6 节） */
export interface SafetyPayload {
  kind: 'crisis'
  rule_ids: string[]
  version: number
  copy: string[]
}

export interface EpisodeDetail {
  disclaimer: string
  normalized?: Record<string, string | string[] | null>
  self_attribution?: string | null
  episode: {
    id: number
    status: string
    created_at: string
    saved_at: string | null
    expires_at: string
    complaint_text: string
    revision?: number
  }
  result: EpisodeResult | null
  /** 问诊轮次：后端按时间顺序下发，前端据此重放历史对话 */
  turns?: EpisodeTurn[]
  clarify: {
    asked_count: number
    limit: number
    skipped: boolean
    pending: PendingQuestion | null
  } | null
  /** 结果修订历史：保留最近三版供回看（issue #23） */
  result_history?: Array<{ revision: number; result: EpisodeResult; gate: Record<string, unknown> | null }>
  gate?: {
    red_flags?: Array<{ rule_id: string; name: string }>
    citations_verified?: number
    citations_dropped?: number
    degraded?: boolean
    fallback?: boolean
    out_of_coverage?: boolean
    not_understood?: boolean
    /** 补充失败（修订失败）：本轮补充未出新结论，result 保留上一版（api.md 修订流） */
    supplement_failed?: boolean
    crisis?: SafetyPayload | null
    /** 删空不出档（约束四）：无档位无科室，前端据此渲染对应卡片 */
    no_conclusion?: boolean
    /** 本次问诊带上病例的回执（issue #108）：count 为实际带上份数，skipped 按 id 列出未带上的与原因；开关关着为 null */
    clinical_records?: {
      count: number
      case_ids: number[]
      skipped: Array<{ id: number; reason: string }>
      digest: string
    } | null
    /** 本次请求带了多少近期体征和设备日；只记录数量，不含具体数值 */
    observations?: { vitals: number; device_days: number } | null
  } | null
  /** 删空通知文案：后端 compose 下发的单一事实源，仅 gate.no_conclusion 时非空 */
  no_conclusion_notice?: string | null
  /** 没听懂终态通知文案：仅 gate.not_understood 时非空，历史重开时补回通知卡 */
  not_understood_notice?: string | null
  /** 补充失败通知文案：仅 gate.supplement_failed 时非空，历史重开时补回通知卡（result 仍保留） */
  supplement_failed_notice?: string | null
  /** 归档时是否已建提醒（api.md 5.7）：保存行只在它为 true 时提提醒 */
  reminder_created?: boolean
}

export interface EpisodeSummary {
  id: number
  status: string
  created_at: string
  saved_at: string | null
  complaint_excerpt: string
  triage: string | null
  triage_label: string | null
  department_primary: string | null
  degraded: boolean
}

export interface PageResult<T> {
  records: T[]
  total: number
  page: number
  size: number
}

export function listEpisodes(status?: string, page = 1, triage?: string): Promise<PageResult<EpisodeSummary>> {
  const query = `?page=${page}&size=20${status ? `&status=${encodeURIComponent(status)}` : ''}${triage ? `&triage=${encodeURIComponent(triage)}` : ''}`
  return request(`/episodes${query}`, { auth: true })
}

export interface EpisodeStreamEvent {
  event: 'stage' | 'question' | 'citation' | 'result_section' | 'done' | 'error' | 'heartbeat' | 'safety' | 'notice'
  data: Record<string, unknown>
}

function streamEpisode(
  path: string,
  data: Record<string, unknown> | undefined,
  onEvent: (event: EpisodeStreamEvent) => void,
  key = createIdempotencyKey(),
) {
  return streamSse(
    {
      path,
      data,
      header: { 'Idempotency-Key': key },
    },
    (event: SseEvent) => {
      onEvent(event as EpisodeStreamEvent)
    },
  )
}

export function createEpisodeStream(
  complaint: string,
  onEvent: (event: EpisodeStreamEvent) => void,
  cityCode?: string,
  key?: string,
  caseIds?: number[],
) {
  // 不指定（undefined）就不发 case_ids，空数组则是「明确不带」，两者指纹不同
  return streamEpisode(
    '/episodes',
    { complaint, ...(cityCode ? { city_code: cityCode } : {}), ...(caseIds ? { case_ids: caseIds } : {}) },
    onEvent,
    key,
  )
}

export function clarifyEpisodeStream(
  episodeId: number,
  answer: { question_id: string | null; action: AnswerAction; text: string },
  onEvent: (event: EpisodeStreamEvent) => void,
) {
  return streamEpisode(`/episodes/${episodeId}/clarify`, answer, onEvent)
}

export function skipClarifyStream(
  episodeId: number,
  onEvent: (event: EpisodeStreamEvent) => void,
) {
  return streamEpisode(`/episodes/${episodeId}/skip-clarify`, undefined, onEvent)
}

export function retryEpisodeStream(
  episodeId: number,
  onEvent: (event: EpisodeStreamEvent) => void,
) {
  return streamEpisode(`/episodes/${episodeId}/retry`, undefined, onEvent)
}

export function getEpisode(id: number): Promise<EpisodeDetail> {
  return request(`/episodes/${id}`, { auth: true })
}

export function deleteEpisode(id: number): Promise<null> {
  return request(`/episodes/${id}`, { method: 'DELETE', auth: true })
}
