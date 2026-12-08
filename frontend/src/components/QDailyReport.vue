<template>
  <view class="live-page live-ui">
    <view class="live-heading">
      <view>
        <text class="live-eyebrow">每天留一点时间，回看自己</text>
        <text class="live-title" role="heading" aria-level="1">{{ heading }}</text>
        <view class="daily-date-switch" role="group" aria-label="选择小结日期">
          <button role="button" tabindex="0" @keydown="activateButton" :class="{ 'daily-date-active': selectedDate === today }" :aria-pressed="selectedDate === today" @click="selectDate(today)">今天</button>
          <button role="button" tabindex="0" @keydown="activateButton" :class="{ 'daily-date-active': selectedDate === yesterday }" :aria-pressed="selectedDate === yesterday" @click="selectDate(yesterday)">昨天</button>
        </view>
      </view>
      <button role="button" tabindex="0" @keydown="activateButton" class="live-secondary" :disabled="loading || generating" @click="load">{{ loading ? '正在读取…' : '重新读取' }}</button>
    </view>

    <view v-if="!auth.isLoggedIn" class="live-card live-blank">
      <QIcon name="clock" />
      <text class="daily-empty-title">登录后查看每日小结</text>
      <button role="button" tabindex="0" @keydown="activateButton" class="live-primary" @click="workspace.accountOpen = true">登录账户</button>
    </view>
    <template v-else>
      <text v-if="error" class="live-error" role="alert" aria-live="assertive">{{ error }}</text>
      <text v-if="loading" class="live-muted" role="status" aria-live="polite">正在读取{{ selectedDateLabel }}的小结…</text>

      <view v-if="state === 'ready' && report?.summary" class="live-card">
        <text class="live-muted daily-meta">{{ meta }}</text>
        <text v-if="greeting" class="daily-greeting">{{ greeting }}</text>
        <view v-for="block in blocks" :key="block.key" class="daily-block" role="region" :aria-label="block.title">
          <text class="live-subtitle" role="heading" aria-level="2">{{ block.title }}</text>
          <view v-for="(item, index) in block.items" :key="`${block.key}-${index}`" class="daily-item">
            <text class="daily-bullet" aria-hidden="true">·</text>
            <view class="daily-item-body">
              <text v-if="item.label" class="daily-item-label">{{ item.label }}</text>
              <text class="daily-item-text">{{ item.text }}</text>
            </view>
          </view>
        </view>
        <text v-if="closing" class="daily-closing">{{ closing }}</text>
      </view>

      <view v-else-if="emptyState" class="live-card live-blank">
        <QIcon :name="emptyState.icon" />
        <text class="daily-empty-title">{{ emptyState.title }}</text>
        <text v-if="emptyState.detail" class="live-muted">{{ emptyState.detail }}</text>
        <button v-if="emptyState.action" role="button" tabindex="0" @keydown="activateButton" class="live-primary" :disabled="loading || generating" @click="handleAction">{{ actionLabel }}</button>
      </view>
    </template>
  </view>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch, type Ref } from 'vue'
import { activateButton } from '@/components/buttonKeyboard'
import QIcon from '@/components/QIcon.vue'
import { useLiveWorkspaceStore } from '@/stores/liveWorkspace'
import { generateDailyReport, getDailyReport, type DailyReport } from '@/api/daily'
import { ApiError } from '@/request'

const workspace = useLiveWorkspaceStore(), auth = workspace.auth
// 当天按 Asia/Shanghai 取，和报告日期口径一致（docs/api.md 1.3）
function reportDate(offset = 0) {
  return new Date(Date.now() + 8 * 3600000 + offset * 86400000).toISOString().slice(0, 10)
}
const today = reportDate()
const yesterday = reportDate(-1)
const EMPTY_HEADING = '每日小结'
const BLOCKS = [
  { key: 'highlights', title: '今天的主要发现' },
  { key: 'health_connections', title: '和你照护目标的联系' },
  { key: 'gentle_reminders', title: '温和提醒' },
  { key: 'tomorrow_actions', title: '明天可以做的小事' },
] as const
// 业务码到本地文案的唯一映射：5002/5003 没有正文，5004 重试无意义，都不照抄 message。
// 空态只说缺什么、能点什么；detail 只留给真实失败与不可重试的情形，不解释内部原因。
const EMPTY_STATES = {
  missing: { icon: 'clock', title: '今天还没有小结', detail: '', action: { kind: 'generate', label: '生成今日小结' } },
  insufficient: { icon: 'info', title: '今天记录不足，先不生成小结', detail: '', action: null },
  review: { icon: 'info', title: '今天的小结需要人工核实', detail: '', action: null },
  invalid: { icon: 'info', title: '这次生成没有通过输入校验', detail: '', action: null },
  error: { icon: 'info', title: '没能读到今天的小结', detail: '网络或服务暂时不可用，稍后可以点右上角重新读取。', action: null },
} as const

type DailyState = 'idle' | keyof typeof EMPTY_STATES | 'ready'
const state = ref<DailyState>('idle')
const report = ref<DailyReport | null>(null)
const selectedDate = ref(today)
const loading = ref(false)
const generating = ref(false)
const error = ref('')
let loadVersion = 0

const summary = computed(() => report.value?.summary ?? null)
const selectedDateLabel = computed(() => selectedDate.value === yesterday ? '昨天' : '今天')
const heading = computed(() => {
  const text = asText(summary.value?.title) || EMPTY_HEADING
  // 查看昨天时只把标题里的「今天」换成「昨天」；greeting/closing 等正文照后端原文
  return selectedDate.value === yesterday ? text.replaceAll('今天', '昨天') : text
})
const greeting = computed(() => asText(summary.value?.greeting))
const closing = computed(() => asText(summary.value?.closing))
const meta = computed(() => {
  // 产品决定不在页面重复 mock 标记；接口仍保留 data_source 供追溯。
  const value = report.value
  if (!value) return ''
  return [
    value.report_date,
    value.degraded ? '部分内容未通过校验' : '',
    value.updated_at ? `更新于 ${value.updated_at}` : '',
  ].filter(Boolean).join(' · ')
})
const blocks = computed(() => {
  const value = summary.value
  if (!value || state.value !== 'ready') return []
  return BLOCKS
    // 板块标题和 heading 一样按所选日期替换「今天」；条目正文照后端原文
    .map((block) => ({ key: block.key, title: block.title.replaceAll('今天', selectedDateLabel.value), items: listOf(value[block.key]) }))
    .filter((block) => block.items.length > 0)
})
const emptyState = computed(() => {
  const current = state.value
  if (current === 'ready' || current === 'idle') return null
  const base = EMPTY_STATES[current]
  const label = selectedDateLabel.value
  return {
    ...base,
    title: base.title.replaceAll('今天', label),
    detail: base.detail.replaceAll('今天', label),
    // 后端支持任何不晚于今天的日期（只拒未来日），生成文案按所选日期走
    action: current === 'missing' && selectedDate.value <= today ? { kind: 'generate', label: `生成${label === '今天' ? '今日' : '昨日'}小结` } : null,
  }
})
const actionLabel = computed(() => {
  const action = emptyState.value?.action
  if (!action) return ''
  return action.kind === 'generate' && generating.value ? '正在生成…' : action.label
})

function asText(value: unknown) {
  return typeof value === 'string' ? value.trim() : ''
}
function contentText(value: unknown) {
  const text = asText(value)
  if (text) return text
  if (value && typeof value === 'object' && 'text' in value) {
    return asText((value as { text?: unknown }).text)
  }
  return ''
}
// 条目是对象数组（{id,label,text,source_refs}）：label 是平台给这篇报告的唯一分类
// 标签（「今天的活动」「昨晚的休息」），早先只取 text 会把这些分类整体丢掉
function itemOf(value: unknown) {
  const text = contentText(value)
  if (!text) return null
  const label = value && typeof value === 'object' && 'label' in value ? asText((value as { label?: unknown }).label) : ''
  return { label, text }
}
function listOf(value: unknown) {
  return Array.isArray(value) ? value.map(itemOf).filter((item): item is { label: string; text: string } => item !== null) : []
}
function applyReport(value: DailyReport) {
  report.value = value
  // 没有正文就没有可展示的小结：按待人工核实的文案处理，不显示活动与明日安排
  state.value = value.status === 'review_required' || !value.summary ? 'review' : 'ready'
}
function applyError(cause: unknown) {
  report.value = null
  const code = cause instanceof ApiError ? cause.code : 0
  if (code === 5001) state.value = 'missing'
  else if (code === 5002) state.value = 'insufficient'
  else if (code === 5003) state.value = 'review'
  else if (code === 5004) state.value = 'invalid'
  else {
    state.value = 'error'
    error.value = cause instanceof Error ? cause.message : '读取失败，请重试。'
  }
}
async function run(action: () => Promise<DailyReport>, busy: Ref<boolean>) {
  if (!auth.isLoggedIn || busy.value) return
  const owner = auth.user?.id, version = ++loadVersion
  busy.value = true
  error.value = ''
  try {
    const value = await action()
    if (owner !== auth.user?.id || version !== loadVersion) return
    applyReport(value)
  } catch (cause) {
    if (owner !== auth.user?.id || version !== loadVersion) return
    applyError(cause)
  } finally {
    if (version === loadVersion) busy.value = false
  }
}
function load() { return run(() => getDailyReport(selectedDate.value), loading) }
function generate() {
  if (selectedDate.value > today) return Promise.resolve()
  return run(() => generateDailyReport(selectedDate.value), generating)
}
function selectDate(date: string) {
  if (selectedDate.value === date) return
  selectedDate.value = date
  report.value = null
  state.value = 'idle'
  error.value = ''
  loadVersion += 1
  loading.value = false
  generating.value = false
  void load()
}
function handleAction() {
  const action = emptyState.value?.action
  if (!action) return
  void (action.kind === 'generate' ? generate() : load())
}

// 每次激活 daily 都会经 QWorkspace 的 redirectTo 重挂载（pages/daily/index 的 onLoad 先行
// 设好 activeTab），所以只在挂载时读一次；再加 activeTab 的 watch 会在离场页的隐藏面板上
// 多发一次请求
onMounted(() => { if (workspace.activeTab === 'daily') void load() })
watch(() => auth.user?.id, () => {
  report.value = null
  selectedDate.value = today
  state.value = 'idle'
  error.value = ''
  loadVersion += 1
  loading.value = false
  generating.value = false
  void load()
})
</script>

<style scoped>
.daily-date-switch { display: flex; width: fit-content; margin-top: 12px; padding: 3px; border: 1px solid #deded7; border-radius: 24px; background: #f5f5f0; }
.daily-date-switch button { min-width: 58px; min-height: 44px; margin: 0; padding: 8px 14px; border-radius: 20px; background: transparent; color: #70706a; font-size: 12px; line-height: 1.4; }
.daily-date-switch .daily-date-active { background: #fff; color: #2463eb; box-shadow: 0 1px 3px #1b1b1812; }
.daily-meta { margin-bottom: 16px; }
.daily-greeting { display: block; font-size: 15px; line-height: 1.9; }
.daily-block { margin-top: 22px; }
.daily-block .live-subtitle { margin-bottom: 8px; }
.daily-item { display: flex; gap: 8px; padding: 3px 0; }
.daily-bullet { flex-shrink: 0; color: #2463eb; }
.daily-item-body { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.daily-item-label { color: #6b6b62; font-size: 12px; line-height: 1.6; }
.daily-item-text { flex: 1; min-width: 0; color: #454540; font-size: 14px; line-height: 1.9; }
.daily-closing { display: block; margin-top: 22px; color: #454540; font-size: 14px; line-height: 1.9; }
.daily-empty-title { font-size: 16px; font-weight: 500; line-height: 1.6; }
@media (max-width: 760px) {
  .daily-date-switch { margin-top: 10px; }
  .daily-block { margin-top: 18px; }
  .daily-item-text { font-size: 13px; }
}
</style>
