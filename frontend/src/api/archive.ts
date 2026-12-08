import { request } from '@/request'
import type { Profile } from '@/api/profile'

export interface BloodPressure {
  measured_at: string
  systolic: number
  diastolic: number
  pulse?: number | null
}

export interface ArchiveOverview {
  profile: Profile | null
  vitals: {
    latest_height_cm: number | null
    latest_weight_kg: number | null
    bmi: number | null
    latest_bp: BloodPressure | null
  }
  trend_summary: {
    episodes_90d: number
    latest_triage: string | null
  }
  pending: {
    total: number
    medication: number
    followup: number
    recheck: number
  }
}

export interface ArchiveTrend {
  triage_points: Array<{ at: string; triage: string }>
  weight_points: Array<{ at: string; weight_kg: number }>
  bp_points: Array<{ at: string; systolic: number; diastolic: number }>
  symptom_keywords: Array<{ term: string; count: number }>
}

export interface ReminderItem {
  id: number
  kind: 'medication' | 'followup' | 'recheck'
  due_at: string
  status: 'pending' | 'done' | 'skipped' | 'missed' | 'expired'
  title: string
  body: string | null
  snooze_count: number
  /** 来源问诊主诉摘要；用药提醒没有来源，字段整个缺席。 */
  source_excerpt?: string
  /** 来源问诊 ID；前端据此直接打开原问诊。 */
  source_episode_id?: number
}

export interface ReminderResponse {
  groups: {
    medication: ReminderItem[]
    followup: ReminderItem[]
    recheck: ReminderItem[]
  }
  pending_count: number
}

export interface ReminderResponseResult {
  status: 'pending' | 'done'
  due_at?: string
  advice?: { level: string; text: string; narrative: string | null }
  /** 随访结论推出的下一条提醒；急诊与结案不建，字段为 null 或整个缺席。 */
  reminder?: { id: number; kind: string; due_at: string; title: string } | null
  supplement?: { watch_for: string[]; prepare_idx: number[]; next_question: string } | null
}

export interface VitalRecord {
  id: number
  kind: 'bp' | 'height' | 'weight' | 'temp' | 'spo2'
  measured_at: string
  systolic: number | null
  diastolic: number | null
  pulse: number | null
  height_cm: number | null
  weight_kg: number | null
  temperature_c: number | null
  spo2: number | null
}

export function getArchiveOverview(): Promise<ArchiveOverview> {
  return request('/archive/overview', { auth: true })
}

export function getArchiveTrend(days = 90, limit = 10): Promise<ArchiveTrend> {
  return request(`/archive/trend?days=${days}&limit=${limit}`, { auth: true })
}

export function getReminders(date?: string): Promise<ReminderResponse> {
  return request(`/reminders${date ? `?date=${encodeURIComponent(date)}` : ''}`, { auth: true })
}

export function respondReminder(
  id: number,
  payload: Record<string, unknown>,
): Promise<ReminderResponseResult> {
  return request(`/reminders/${id}/respond`, {
    method: 'POST',
    data: payload,
    auth: true,
  })
}

export interface CaseInput {
  visit_date: string | null
  institution: string | null
  department: string | null
  chief_complaint: string | null
  medical_history: string | null
  examinations: string | null
  original_diagnosis: string | null
  original_management: string | null
}

export interface CaseRecord extends CaseInput {
  id: number
  created_at: string
  updated_at: string
}

interface CasePage {
  records: CaseRecord[]
  total: number
  page: number
  size: number
}

export function listCases(page = 1): Promise<CasePage> {
  return request(`/archive/cases?page=${page}`, { auth: true })
}

export function saveCase(payload: CaseInput, id?: number): Promise<CaseRecord> {
  return request(id === undefined ? '/archive/cases' : `/archive/cases/${id}`, {
    method: id === undefined ? 'POST' : 'PUT', data: payload, auth: true,
  })
}

export function deleteCase(id: number): Promise<null> {
  return request(`/archive/cases/${id}`, { method: 'DELETE', auth: true })
}

export interface CasePrefillField {
  value: string | null
  quotes: string[]
}

// 八项与 docs/api.md 18.1 的 fields 一一对应，键用项目字段名（不是平台的
// medical_institution / original_treatment）。
export interface CasePrefillFields {
  visit_date: CasePrefillField
  institution: CasePrefillField
  department: CasePrefillField
  chief_complaint: CasePrefillField
  medical_history: CasePrefillField
  examinations: CasePrefillField
  original_diagnosis: CasePrefillField
  original_management: CasePrefillField
}

export interface CasePrefillResult {
  schema_version: string
  workflow_version: string
  status: 'prefill_ready'
  fields: CasePrefillFields
  dropped_fields: string[]
  backend_validation_required: boolean
  persisted: boolean
}

export function generateCasePrefill(recordText: string): Promise<CasePrefillResult> {
  // 平台单次调用总预算 60 秒（docs/api.md 18.3），全局 15 秒会先把慢调用判死。
  return request('/record-prefill/generate', {
    method: 'POST', data: { record_text: recordText }, auth: true, timeout: 60000,
  })
}
