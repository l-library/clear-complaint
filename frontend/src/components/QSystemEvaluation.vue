<template>
  <view class="system-evaluation live-ui">
    <button
      id="system-evaluation-toggle"
      role="button"
      tabindex="0"
      class="evaluation-toggle"
      :aria-expanded="expanded"
      aria-controls="system-evaluation-panel"
      @click="toggle"
    >
      <view class="evaluation-toggle-copy">
        <QIcon name="shield" />
        <view>
          <text class="evaluation-title">系统评估</text>
          <text class="evaluation-subtitle">离线实验指标，不代表单次问诊准确率</text>
        </view>
      </view>
      <text class="evaluation-action">{{ expanded ? '收起' : '展开' }}</text>
    </button>

    <view v-if="expanded" id="system-evaluation-panel" class="evaluation-panel">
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
  </view>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import QIcon from '@/components/QIcon.vue'
import evaluation from '@/data/system-evaluation.json'

const expanded = ref(false)

function toggle() {
  expanded.value = !expanded.value
}

function formatPercent(value: number | null) {
  return typeof value === 'number' && Number.isFinite(value)
    ? `${(value * 100).toFixed(1)}%`
    : '—'
}
</script>

<style scoped>
.system-evaluation { margin-top: 18px; }
.evaluation-toggle { display: flex; width: 100%; min-height: 58px; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 16px; border: 1px solid var(--glass-stroke, #e4e4df); border-radius: 16px; background: rgba(255, 255, 255, .62); color: var(--ink, #1b1b18); text-align: left; }
.evaluation-toggle:hover { background: rgba(255, 255, 255, .9); }
.evaluation-toggle-copy { display: flex; min-width: 0; align-items: center; gap: 10px; }
.evaluation-toggle-copy .q-icon { width: 22px; height: 22px; flex: 0 0 22px; }
.evaluation-title, .evaluation-subtitle { display: block; }
.evaluation-title { font-size: 14px; font-weight: 600; line-height: 1.4; }
.evaluation-subtitle { margin-top: 3px; color: var(--muted, #767674); font-size: 10px; line-height: 1.45; }
.evaluation-action { flex: 0 0 auto; color: #2463eb; font-size: 12px; }
.evaluation-panel { margin-top: 10px; padding: 18px; border: 1px solid var(--glass-stroke, #e4e4df); border-radius: 16px; background: rgba(255, 255, 255, .7); }
.evaluation-meta { display: flex; justify-content: space-between; gap: 10px; color: #70706a; font-size: 10px; }
.evaluation-sample { display: block; margin-top: 5px; color: #70706a; font-size: 10px; }
.evaluation-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 14px; }
.evaluation-metric { min-width: 0; padding: 10px 8px; border: 1px solid #dce3dc; border-radius: 10px; background: rgba(255, 255, 255, .55); }
.evaluation-metric-label { display: block; min-height: 28px; font-size: 10px; line-height: 1.45; }
.evaluation-metric-value { display: block; margin-top: 5px; color: #2463eb; font-size: 17px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.evaluation-disclaimer { display: block; margin-top: 17px; padding-top: 13px; border-top: 1px dashed #dce3dc; color: #70706a; font-size: 10px; line-height: 1.7; }
@media (max-width: 760px) {
  .evaluation-toggle { min-height: 64px; }
  .evaluation-panel { padding: 16px; }
}
</style>
