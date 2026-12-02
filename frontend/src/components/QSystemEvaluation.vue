<template>
  <view
    v-if="open"
    id="system-evaluation-panel"
    class="evaluation-panel"
    role="region"
    tabindex="-1"
    aria-labelledby="system-evaluation-title"
  >
    <view class="evaluation-panel-head">
      <text id="system-evaluation-title" class="evaluation-panel-title">系统评估</text>
      <button role="button" tabindex="0" class="evaluation-close" @click="$emit('close')">收起</button>
    </view>
    <view class="evaluation-meta">
      <text>数据源 {{ evaluation.dataset }}</text>
      <text>数据日期 {{ evaluation.evaluated_at }}</text>
    </view>
    <text class="evaluation-sample">A-narr 实验臂 · {{ evaluation.sample_size }} 次运行</text>
    <view class="evaluation-metrics">
      <view v-for="metric in evaluation.metrics" :key="metric.key" class="evaluation-metric">
        <view class="evaluation-metric-head">
          <text class="evaluation-metric-label">{{ metric.label }}</text>
          <text class="evaluation-metric-value">{{ formatPercent(metric.value) }}</text>
        </view>
        <text class="evaluation-metric-denominator">{{ metric.denominator_label }}</text>
        <text class="evaluation-metric-description">{{ metric.description }}</text>
      </view>
    </view>
    <text class="evaluation-disclaimer">{{ evaluation.disclaimer }}</text>
  </view>
</template>

<script setup lang="ts">
import evaluation from '@/data/system-evaluation.json'
import { nextTick, onBeforeUnmount, watch } from 'vue'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()

// #ifdef H5
function panelElement() {
  return document.getElementById('system-evaluation-panel')
}

function handleWindowKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') { emit('close'); event.preventDefault() }
}

function handleOutsidePointer(event: MouseEvent) {
  const target = event.target
  if (!(target instanceof Node)) return
  const element = target instanceof Element ? target : target.parentElement
  if (panelElement()?.contains(target) || element?.closest('[aria-controls="system-evaluation-panel"]')) return
  emit('close')
}

function detachWindowListeners() {
  window.removeEventListener('keydown', handleWindowKeydown)
  window.removeEventListener('mousedown', handleOutsidePointer)
}

function attachWindowListeners() {
  window.addEventListener('keydown', handleWindowKeydown)
  window.addEventListener('mousedown', handleOutsidePointer)
}
// #endif

watch(() => props.open, async (open) => {
  // #ifdef H5
  detachWindowListeners()
  if (open) {
    attachWindowListeners()
    await nextTick()
    panelElement()?.focus()
  }
  // #endif
})

onBeforeUnmount(() => {
  // #ifdef H5
  detachWindowListeners()
  // #endif
})

function formatPercent(value: number | null) {
  return typeof value === 'number' && Number.isFinite(value)
    ? `${(value * 100).toFixed(1)}%`
    : '—'
}
</script>

<style scoped>
.evaluation-panel { position: fixed; z-index: 80; top: 92px; right: 24px; width: min(360px, calc(100vw - 32px)); max-height: calc(100vh - 120px); overflow-y: auto; padding: 18px; border: 1px solid var(--glass-stroke, #e4e4df); border-radius: 18px; background: #fbfdfb; box-shadow: 0 18px 48px rgba(47, 72, 61, .16); }
.evaluation-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.evaluation-panel-title { font-size: 15px; font-weight: 600; }
.evaluation-close { min-height: 34px; margin: 0; padding: 0 8px; border-radius: 8px; background: transparent; color: #2463eb; font-size: 12px; }
.evaluation-meta { display: flex; justify-content: space-between; gap: 10px; color: #70706a; font-size: 10px; }
.evaluation-sample { display: block; margin-top: 5px; color: #70706a; font-size: 10px; }
.evaluation-metrics { display: flex; flex-direction: column; gap: 8px; margin-top: 14px; }
.evaluation-metric { min-width: 0; padding: 10px 12px; border: 1px solid #dce3dc; border-radius: 10px; background: rgba(255, 255, 255, .55); }
.evaluation-metric-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
.evaluation-metric-label { font-size: 11px; line-height: 1.45; }
.evaluation-metric-value { color: #2463eb; font-size: 17px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.evaluation-metric-denominator { display: block; margin-top: 2px; color: #70706a; font-size: 10px; }
.evaluation-metric-description { display: block; margin-top: 3px; color: #9a9a92; font-size: 10px; line-height: 1.5; }
.evaluation-disclaimer { display: block; margin-top: 17px; padding-top: 13px; border-top: 1px dashed #dce3dc; color: #70706a; font-size: 10px; line-height: 1.7; }
@media (max-width: 760px) {
  .evaluation-panel { top: 76px; right: 16px; left: 16px; width: auto; max-height: calc(100dvh - 168px); padding: 16px; }
}
</style>
