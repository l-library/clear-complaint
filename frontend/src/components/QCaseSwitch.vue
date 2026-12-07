<template>
  <!-- 带病例的开关必须看得见、能改：开=由后端自动选取近期病例，关=明确不带 -->
  <!-- 后端没开启携带能力（或披露没到手）时整块不渲染：不摆一个开着却什么都不带的开关 -->
  <view v-if="store.carryCasesAvailable" class="case-switch">
    <view class="case-switch-copy">
      <text id="case-carry-label" class="case-switch-label">携带我的病例数据</text>
      <text class="case-switch-hint">最近 12 个月、最多 5 份</text>
    </view>
    <button
      role="switch"
      tabindex="0"
      class="case-switch-track"
      :class="{ 'case-switch-on': store.carryCases }"
      :aria-checked="store.carryCases ? 'true' : 'false'"
      aria-label="携带我的病例数据"
      aria-labelledby="case-carry-label"
      @keydown="activateButton"
      @click="store.toggleCarryCases"
    ><view class="case-switch-knob" /></button>
  </view>
</template>

<script setup lang="ts">
import { activateButton } from '@/components/buttonKeyboard'
import { useLiveWorkspaceStore } from '@/stores/liveWorkspace'

const store = useLiveWorkspaceStore()
</script>

<style scoped>
.case-switch { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 0 10px; padding: 8px 14px; border: 1px solid var(--line); border-radius: 14px; background: var(--surface-soft); }
.case-switch-copy { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.case-switch-label { color: var(--ink); font-size: clamp(11px, calc(16 * var(--u)), 18px); line-height: 1.4; }
.case-switch-hint { color: var(--muted); font-size: clamp(10px, calc(14 * var(--u)), 16px); line-height: 1.4; }
.case-switch-track { position: relative; flex-shrink: 0; width: 44px; height: 26px; margin: 0; padding: 0; border: 0; border-radius: 13px; background: #d5d8d2; transition: background .2s ease; }
.case-switch-on { background: var(--accent); }
.case-switch-knob { position: absolute; top: 3px; left: 3px; width: 20px; height: 20px; border-radius: 50%; background: #fff; transition: transform .2s ease; }
.case-switch-on .case-switch-knob { transform: translateX(18px); }
</style>
