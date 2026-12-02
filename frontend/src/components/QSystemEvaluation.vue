<template>
  <view
    v-if="open"
      id="system-evaluation-panel"
      class="evaluation-panel"
      role="region"
      aria-labelledby="system-evaluation-title"
    >
      <view class="evaluation-panel-head">
        <text id="system-evaluation-title" class="evaluation-panel-title">系统评估</text>
        <button role="button" tabindex="0" class="evaluation-close" @click="$emit('close')">收起</button>
      </view>
      <view class="evaluation-meta">
        <text>{{ evaluation.dataset }}</text>
        <text>{{ evaluation.evaluated_at }}</text>
      </view>
      <text class="evaluation-sample">A-narr 实验臂 · {{ evaluation.sample_size }} 次运行</text>
      <view class="evaluation-metrics">
        <view v-for="metric in evaluation.metrics" :key="metric.key" class="evaluation-metric">
          <text class="evaluation-metric-label">{{ metric.label }}</text>
          <text class="evaluation-metric-value">{{ formatPercent(metric.value) }}</text>
        </view>
      </view>
      <text class="evaluation-disclaimer">{{ evaluation.disclaimer }}</text>
    </view>
</template>

<script setup lang="ts">
import evaluation from '@/data/system-evaluation.json'

defineProps<{ open: boolean }>()
defineEmits<{ close: [] }>()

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
.evaluation-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 14px; }
.evaluation-metric { min-width: 0; padding: 10px 8px; border: 1px solid #dce3dc; border-radius: 10px; background: rgba(255, 255, 255, .55); }
.evaluation-metric-label { display: block; min-height: 28px; font-size: 10px; line-height: 1.45; }
.evaluation-metric-value { display: block; margin-top: 5px; color: #2463eb; font-size: 17px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.evaluation-disclaimer { display: block; margin-top: 17px; padding-top: 13px; border-top: 1px dashed #dce3dc; color: #70706a; font-size: 10px; line-height: 1.7; }
@media (max-width: 760px) {
  .evaluation-panel { top: 76px; right: 16px; left: 16px; width: auto; max-height: calc(100dvh - 168px); padding: 16px; }
}
</style>
