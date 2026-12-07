<template>
  <view class="episode-review live-ui">
    <view class="review-heading"><QIcon name="shield" /><text class="live-subtitle">描述与核验</text></view>
    <template v-if="detail">
      <view class="review-section"><text class="live-label">你的原话</text><text class="original-words">{{ detail.episode.complaint_text }}</text></view>
      <view class="review-section">
        <text class="live-label">整理信息</text>
        <view v-if="fields.length" class="normalized-fields"><view v-for="field in fields" :key="field.key" class="normalized-field"><text class="live-muted">{{ field.label }}</text><text class="live-preserve">{{ field.value }}</text></view></view>
        <text v-else class="live-muted">暂无已整理的信息。</text>
      </view>
      <view class="review-section"><text class="live-label">你对原因的推测</text><text class="live-preserve">{{ detail.self_attribution || '未记录原因推测' }}</text></view>
      <view v-if="observations" class="review-section">
        <text class="live-label">本次参考</text>
        <text class="live-muted">问诊请求带入以下记录，供模型辅助判断。</text>
        <view class="observation-list">
          <view v-if="observations.vitals" class="observation-item">
            <text class="live-muted">近 30 天体征</text>
            <text>{{ observations.vitals }} 条</text>
          </view>
          <view v-if="observations.deviceDays" class="observation-item">
            <text class="live-muted">近 7 天设备</text>
            <text>{{ observations.deviceDays }} 天</text>
          </view>
        </view>
        <text v-if="observations.deviceDays" class="observation-note">设备记录只作辅助参考，不能单独判断病情变化。</text>
      </view>
      <view class="review-section">
        <text class="live-label">校验记录</text>
        <template v-if="hasGate">
          <view v-if="gate?.red_flags?.length" class="red-flag-list"><text class="live-muted">需要尽快就医的警示信号</text><text v-for="flag in gate?.red_flags" :key="flag.rule_id" class="red-flag">{{ flag.name }}</text></view>
        </template>
        <text v-else class="live-muted">暂无校验记录。</text>
      </view>
    </template>
    <text v-else class="live-muted">{{ pending ? '正在等待本次问诊的整理结果…' : '问诊整理信息将在这里显示。' }}</text>
  </view>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import QIcon from '@/components/QIcon.vue'
import type { EpisodeDetail } from '@/api/episodes'

const props = defineProps<{ detail: EpisodeDetail | null; pending: boolean }>()
const labels: Record<string, string> = { symptom: '症状描述', onset_at: '开始时间', duration_text: '持续时间', site: '部位', nature: '感受与性质', associated: '伴随表现', medications_text: '用药情况' }
const fields = computed(() => Object.entries(labels).flatMap(([key, label]) => {
  const raw = props.detail?.normalized?.[key]
  const value = Array.isArray(raw) ? raw.filter((item) => typeof item === 'string').join('；') : raw
  if (typeof value !== 'string' || !value.trim()) return []
  // 平台曾把开始时间原样填进持续时间，导致两行重复：显示端兑底跳过重复行（根治在平台）
  if (key === 'duration_text') {
    const onset = props.detail?.normalized?.onset_at
    const onsetText = typeof onset === 'string' ? onset : Array.isArray(onset) ? onset.filter((item) => typeof item === 'string').join('；') : undefined
    if (onsetText === value || value.endsWith('开始')) return []
  }
  return [{ key, label, value: value === 'unknown' ? '本人暂不确定' : value }]
}))
const gate = computed(() => props.detail?.gate)
const hasGate = computed(() => Boolean(gate.value && Object.keys(gate.value).length))
const observations = computed(() => {
  const source = gate.value?.observations
  if (!source) return null
  const vitals = typeof source.vitals === 'number' && source.vitals > 0 ? source.vitals : 0
  const deviceDays = typeof source.device_days === 'number' && source.device_days > 0 ? source.device_days : 0
  return vitals || deviceDays ? { vitals, deviceDays } : null
})
</script>

<style scoped>
.episode-review { padding: clamp(22px, 1.3vw, 36px); }
.review-heading { display: flex; align-items: center; gap: 10px; }
.review-heading .q-icon { width: 22px; height: 22px; }
.review-section { margin-top: 26px; }
.original-words { display: block; padding-left: 15px; border-left: 2px solid var(--glass-rule, #deded7); white-space: pre-wrap; overflow-wrap: anywhere; }
.normalized-fields { padding: 17px; border: 1px solid rgba(255,255,255,.9); border-radius: 18px; background: rgba(255,255,255,.48); }
.normalized-field + .normalized-field { margin-top: 14px; }
.red-flag-list { margin-top: 15px; }
.red-flag { display: block; margin-top: 8px; color: #a14136; }
.observation-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 12px; }
.observation-item { display: grid; gap: 5px; padding: 12px; border: 1px solid rgba(255,255,255,.9); border-radius: 12px; background: rgba(255,255,255,.48); }
.observation-item text:last-child { font-variant-numeric: tabular-nums; font-weight: 600; }
.observation-note { display: block; margin-top: 10px; color: var(--muted); font-size: 11px; line-height: 1.65; }
@media (max-width: 420px) {
  .observation-list { grid-template-columns: 1fr; }
}
</style>
