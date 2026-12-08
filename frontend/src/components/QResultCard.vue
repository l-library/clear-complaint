<template>
  <view class="result-slot">
    <!-- 每一版结论连同它那次的叙述留在对话流里：旧版不删，新版接在下面 -->
    <view class="assistant-identity"><image src="/static/brand.svg" /><text>清诉</text></view>
    <view v-if="narrative" class="live-card narrative-card">
      <text class="reply-heading">清诉的回复</text>
      <text class="narrative">{{ narrative }}</text>
    </view>
    <view v-if="result" class="live-card result-card">
      <view class="live-row"><text class="live-subtitle">建议摘要</text><text class="triage-badge" :class="{ emergency: result.triage === 'emergency', observe: isSelfObserve }">{{ result.triage_label }}</text></view>
      <text v-if="!current" class="live-muted version-note">第 {{ revision }} 版 · 已被后来补充的信息更新</text>
      <text v-if="result.urgency_note" class="urgency">{{ result.urgency_note }}</text>
      <view v-if="!isSelfObserve && result.department_primary" class="department-row"><text class="live-label">建议科室</text><text>{{ result.department_primary }}<text v-if="result.department_secondary"> / {{ result.department_secondary }}</text></text></view>
      <view v-if="result.prep.go_now.length" class="result-section safety-section"><text class="live-label">出现这些情况，请及时就医</text><text v-for="(item, index) in result.prep.go_now" :key="index" class="prep-item">{{ item }}</text></view>
      <template v-if="result.conditions.length || prepSections.length">
        <button role="button" tabindex="0" @keydown="activateButton" class="result-toggle" :aria-expanded="detailsOpen" :aria-controls="`version-details-${revision}`" @click="detailsOpen = !detailsOpen"><text>{{ detailsOpen ? '收起详情' : prepSections.length ? '查看相关情况、依据与就医准备' : '查看相关情况与依据' }}</text><text aria-hidden="true">{{ detailsOpen ? '−' : '＋' }}</text></button>
        <view v-if="detailsOpen" :id="`version-details-${revision}`">
          <view v-if="result.conditions.length" class="result-section"><text class="live-label">可能相关情况与依据</text><view v-for="condition in result.conditions" :key="condition.name" class="condition"><text>{{ condition.name }}</text><view v-for="(evidence, index) in condition.evidence" :key="index" class="evidence"><text class="live-preserve">{{ evidence.quote }}</text><text class="live-muted">{{ evidence.doc_title }}</text></view></view></view>
          <view v-for="section in prepSections" :key="section.key" class="result-section"><text class="live-label">{{ section.title }}</text><text v-for="(item, index) in result.prep[section.key]" :key="index" class="prep-item">{{ item }}</text></view>
        </view>
      </template>
    </view>
  </view>
</template>

<script setup lang="ts">
import { activateButton } from '@/components/buttonKeyboard'
import { computed, ref, watch } from 'vue'
import type { EpisodeResult } from '@/api/episodes'

const props = defineProps<{
  result: EpisodeResult | null
  revision: number
  current: boolean
}>()

const detailsOpen = ref(false)
watch(() => props.result, () => { detailsOpen.value = false })
const isSelfObserve = computed(() => props.result?.triage === 'self_observe')
const prepSections = computed(() => isSelfObserve.value ? [] : ([
  { key: 'bring', title: '就医携带' }, { key: 'describe', title: '向医生描述' },
] as const).filter((section) => props.result?.prep[section.key].length))
const narrative = computed(() => props.result?.narrative || null)
</script>

<style scoped>
.result-slot { margin: 18px 0 0 max(0px, calc(46 * var(--u))); }
.assistant-identity { display: flex; align-items: center; gap: 6px; margin-bottom: 8px; color: #70706a; font-size: 12px; }
.assistant-identity image { width: 16px; height: 16px; }
.live-card { padding: 22px; border-radius: 18px; border: 1px solid #e4e4df; background: #fff; box-shadow: 0 4px 20px #1b1b1803; }
.narrative-card { padding: 28px; border-color: #dce6f5; background: #f8faff; }
.reply-heading { display: block; margin-bottom: 16px; color: #526a8c; font-size: 13px; }
.narrative { display: block; font-size: 18px; line-height: 2; white-space: pre-wrap; overflow-wrap: anywhere; }
.result-card { margin-top: 8px; }
.triage-badge { padding: 4px 12px; border-radius: 18px; background: #f0f5ff; color: #2463eb; font-size: 12px; }
.triage-badge.emergency { background: #fff0ed; color: #aa3d31; }
.triage-badge.observe { background: #edf5ef; color: #38654a; }
.version-note { display: block; margin-top: 10px; }
.urgency { display: block; margin-top: 12px; font-size: 15px; line-height: 1.9; }
.department-row { display: flex; flex-wrap: wrap; gap: 8px 18px; margin-top: 14px; font-size: 14px; }
.department-row .live-label { margin: 0; color: #70706a; }
.result-toggle { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; min-height: 44px; margin-top: 20px; padding: 12px 0 0; border: 0; border-top: 1px solid #e4e4df; border-radius: 0; background: transparent; color: #526078; font-size: 13px; text-align: left; }
.result-toggle:focus-visible { outline: 2px solid #2463eb; outline-offset: 3px; }
.result-section { margin: 24px 0; padding-left: 12px; border-left: 2px solid #e4e4df; }
.safety-section { margin-bottom: 0; border-left-color: #c78a52; }
.condition { margin-top: 13px; }
.evidence { margin: 10px 0; padding: 12px 14px; border-left: 2px solid #d9e5ff; background: #fafbff; font-size: 13px; line-height: 1.9; }
.evidence .live-muted { margin-top: 7px; }
.prep-item { display: block; margin-top: 7px; font-size: 14px; }
@media (max-width: 600px) { .result-slot { margin-left: 0; } .live-card { padding: 18px 16px; } .narrative { font-size: 17px; } }
</style>
