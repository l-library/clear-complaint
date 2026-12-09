<template>
  <view class="case-archive">
    <view class="live-row">
      <text class="live-subtitle">病例</text>
      <view class="live-actions">
        <button role="button" tabindex="0" class="live-secondary" :disabled="loading || busy" @keydown="activateButton" @click="loadCases()">刷新记录</button>
        <button role="button" tabindex="0" class="live-primary" :disabled="Boolean(editor) || busy" @keydown="activateButton" @click="editCase()">手填病例</button>
      </view>
    </view>
    <view v-if="editor" class="live-card">
      <text class="live-subtitle">{{ editor.id === undefined ? '手填病例' : '编辑病例' }}</text>
      <!-- #ifdef H5 -->
      <QCasePrefill @filled="applyPrefill" />
      <!-- #endif -->
      <text v-if="prefillNotice" class="live-muted" role="status" aria-live="polite">{{ prefillNotice }}</text>
      <view ref="caseFields" class="live-grid">
        <view>
          <view class="live-row">
            <label id="case-visit-date-label" class="live-label" for="case-visit-date">就诊日期（选填）</label>
            <button v-if="prefillQuotes.visit_date" role="button" tabindex="0" class="live-link" :aria-expanded="quoteField === 'visit_date'" @keydown="activateButton" @click="toggleQuotes('visit_date')">来源</button>
          </view>
          <input id="case-visit-date" v-model="editor.values.visit_date" class="live-input" placeholder="yyyy-MM-dd" :maxlength="-1" :disabled="busy" />
          <text v-if="quoteField === 'visit_date'" class="live-muted live-preserve case-quote">{{ quotesText('visit_date') }}</text>
        </view>
        <view v-for="([key, label], index) in textFields" :key="key" :class="{ 'live-full': index >= 2 }">
          <view class="live-row">
            <label :id="`case-${key}-label`" class="live-label" :for="`case-${key}`">{{ label }}</label>
            <button v-if="prefillQuotes[key]" role="button" tabindex="0" class="live-link" :aria-expanded="quoteField === key" @keydown="activateButton" @click="toggleQuotes(key)">来源</button>
          </view>
          <input v-if="index < 2" :id="`case-${key}`" v-model="editor.values[key]" class="live-input" :maxlength="-1" :disabled="busy" />
          <textarea v-else :id="`case-${key}`" v-model="editor.values[key]" class="live-textarea" :maxlength="-1" :disabled="busy" />
          <text v-if="quoteField === key" class="live-muted live-preserve case-quote">{{ quotesText(key) }}</text>
        </view>
      </view>
      <text class="live-muted" :class="{ 'live-error': characterCount > 5000 }">{{ characterCount }} / 5000 字</text>
      <text v-if="actionError" class="live-error" role="alert" aria-live="assertive">{{ actionError }}</text>
      <view class="live-actions">
        <button role="button" tabindex="0" class="live-primary" :disabled="busy" @keydown="activateButton" @click="submitCase">保存病例</button>
        <button role="button" tabindex="0" class="live-secondary" @keydown="activateButton" @click="confirmLeave">取消</button>
      </view>
    </view>
    <view v-else class="live-card">
      <text v-if="actionError" class="live-error" role="alert" aria-live="assertive">{{ actionError }}</text>
      <text v-if="listError" class="live-error" role="alert" aria-live="assertive">{{ listError }}</text>
      <text v-if="loading" class="live-muted" role="status" aria-live="polite">正在读取病例…</text>
      <text v-else-if="!records.length && !listError" class="live-muted">暂无病例。</text>
      <view v-for="item in records" :key="item.id" class="live-list-row">
        <view class="live-row">
          <view>
            <text class="live-preserve">{{ item.visit_date || '就诊日期未填写' }}<text v-if="item.institution"> · {{ item.institution }}</text></text>
            <text class="live-muted">建档时间：{{ item.created_at }}</text>
          </view>
          <view class="live-actions">
            <button role="button" tabindex="0" class="live-link" :aria-expanded="detailId === item.id" @keydown="activateButton" @click="detailId = detailId === item.id ? undefined : item.id">{{ detailId === item.id ? '收起' : '查看病例' }}</button>
            <button role="button" tabindex="0" class="live-link" :disabled="busy" @keydown="activateButton" @click="editCase(item)">编辑</button>
            <button role="button" tabindex="0" class="live-link" :disabled="busy" @keydown="activateButton" @click="removeCase(item.id)">删除</button>
          </view>
        </view>
        <view v-if="detailId === item.id" class="live-grid">
          <view v-for="[label, value] in detailFields(item)" :key="label" class="live-full">
            <text class="live-label">{{ label }}</text>
            <text class="live-preserve">{{ value }}</text>
          </view>
        </view>
      </view>
      <view v-if="total > size" class="live-actions">
        <button role="button" tabindex="0" class="live-secondary" :disabled="page <= 1 || loading || busy" @keydown="activateButton" @click="loadCases(page - 1)">上一页</button>
        <button role="button" tabindex="0" class="live-secondary" :disabled="page * size >= total || loading || busy" @keydown="activateButton" @click="loadCases(page + 1)">下一页</button>
      </view>
    </view>
  </view>
</template>

<script setup lang="ts">
import { computed, nextTick, onScopeDispose, ref, watch, type ComponentPublicInstance } from 'vue'
import { deleteCase, listCases, saveCase, type CaseInput, type CasePrefillResult, type CaseRecord } from '@/api/archive'
import { activateButton } from '@/components/buttonKeyboard'
// 预填面板只在 H5 提供（chooseFile / FileReader 没有小程序实现），小程序本期不做。
// #ifdef H5
import QCasePrefill from '@/components/QCasePrefill.vue'
// #endif
import { useLiveWorkspaceStore } from '@/stores/liveWorkspace'

const workspace = useLiveWorkspaceStore(), auth = workspace.auth
const textFields = [
  ['institution', '医疗机构'], ['department', '就诊科室'], ['chief_complaint', '主诉'],
  ['medical_history', '病史'], ['examinations', '检查及结果'], ['original_diagnosis', '原病历诊断'],
  ['original_management', '原病历处理或医嘱'],
] as const satisfies ReadonlyArray<readonly [keyof CaseInput, string]>
type CaseForm = { [Key in keyof CaseInput]: string }
const editor = ref<{ id?: number; values: CaseForm; initial: CaseForm }>()
const records = ref<CaseRecord[]>([]), detailId = ref<number>()
const page = ref(1), total = ref(0), size = ref(20)
const loading = ref(false), busy = ref(false), listError = ref(''), actionError = ref('')
// 预填只填表里有的项：这两处的字段集合始终一致。
const prefillKeys: ReadonlyArray<keyof CaseForm> = ['visit_date', ...textFields.map(([key]) => key)]
const prefillQuotes = ref<Partial<Record<keyof CaseForm, string[]>>>({})
const quoteField = ref<keyof CaseForm>()
const prefillNotice = ref('')
let ownerVersion = 0, loadVersion = 0

const characterCount = computed(() => textFields.reduce((sum, [key]) => sum + Array.from(editor.value?.values[key] ?? '').length, 0))
// 空白与 Cf 不算实质内容，所以只含这类字符的字段视为空字段、可被预填覆盖：保存校验是同一口径，
// 用户看不见的字符不算他手填的内容。
// Match Python str.isspace() (including U+001C–U+001F) and Unicode category Cf.
// 不用 \p{...}：部分小程序 JS 引擎不支持 Unicode 属性转义，整条正则解析失败。
// 这里列出 Python isspace() 与 Cf 的实际范围（BMP）；\s 覆盖 White_Space 与 FEFF，但不含 U+0085。
const caseContent = /[^\s\u001c-\u001f\u0085\u00ad\u0600-\u0605\u061c\u06dd\u070f\u0890-\u0891\u08e2\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufff9-\ufffb]/
// 只看有值项：只填主诉的病例不该铺出六行空白。判空沿用上面保存校验的同一口径。
function detailFields(item: CaseRecord) {
  const rows: Array<readonly [string, string]> = []
  for (const [key, label] of textFields) if (caseContent.test(item[key] ?? '')) rows.push([label, item[key] ?? ''])
  return rows
}
const caseFields = ref<ComponentPublicInstance>()
// #ifdef H5
watch([caseFields, busy], ([fields]) => {
  const grid: unknown = fields?.$el
  if (!grid || !(grid instanceof HTMLElement)) return
  // IDs belong to the wrappers; uni-app may replace the actual controls when disabled.
  grid.querySelectorAll('.live-input, .live-textarea').forEach((wrapper) => {
    wrapper.querySelector('input, textarea')?.setAttribute('aria-labelledby', `${wrapper.id}-label`)
  })
}, { flush: 'post' })
// #endif
function hasUnsaved() {
  const form = editor.value
  return Boolean(form && (form.values.visit_date !== form.initial.visit_date || textFields.some(([key]) => form.values[key] !== form.initial[key])))
}
function resetPrefill() {
  prefillQuotes.value = {}
  quoteField.value = undefined
  prefillNotice.value = ''
}
function resetEditor() {
  editor.value = undefined
  actionError.value = ''
  resetPrefill()
}
function applyPrefill(result: CasePrefillResult) {
  const form = editor.value
  if (!form) return
  const quotes: Partial<Record<keyof CaseForm, string[]>> = {}
  let filled = 0, returned = 0
  // 手填内容优先：只写当前为空的项，跳过的项不解释、不弹窗。
  for (const key of prefillKeys) {
    const field = result.fields[key]
    if (!field.value) continue
    returned += 1
    if (caseContent.test(form.values[key])) continue
    form.values[key] = field.value
    if (field.quotes.length) quotes[key] = field.quotes
    filled += 1
  }
  prefillQuotes.value = quotes
  quoteField.value = undefined
  // 0 项时分开说：表单项都已有内容，和平台本身什么都没识别出来。
  if (filled) prefillNotice.value = `已填入 ${filled} 项${result.dropped_fields.length ? `，${result.dropped_fields.length} 项未通过校验` : ''}`
  else prefillNotice.value = returned ? '没有可填入的空字段' : '没有识别出可用信息'
}
function toggleQuotes(key: keyof CaseForm) {
  quoteField.value = quoteField.value === key ? undefined : key
}
function quotesText(key: keyof CaseForm) {
  return (prefillQuotes.value[key] ?? []).join('\n')
}
function editCase(item?: CaseRecord) {
  if (editor.value || busy.value) return
  const values: CaseForm = {
    visit_date: item?.visit_date ?? '', institution: item?.institution ?? '', department: item?.department ?? '',
    chief_complaint: item?.chief_complaint ?? '', medical_history: item?.medical_history ?? '',
    examinations: item?.examinations ?? '', original_diagnosis: item?.original_diagnosis ?? '',
    original_management: item?.original_management ?? '',
  }
  actionError.value = ''
  resetPrefill()
  editor.value = { id: item?.id, values, initial: { ...values } }
}
function confirm(title: string, confirmText: string) {
  return new Promise<boolean>((resolve) => uni.showModal({
    title, confirmText, success: (answer) => resolve(answer.confirm), fail: () => resolve(false),
  }))
}
async function confirmLeave() {
  if (!editor.value) return true
  const version = ownerVersion
  if (hasUnsaved() && !await confirm('放弃未保存的病例修改？', '放弃')) return false
  if (version !== ownerVersion) return false
  resetEditor()
  return true
}
defineExpose({ confirmLeave, hasUnsaved })

async function loadCases(requestedPage = page.value) {
  if (!auth.isLoggedIn) return
  const version = ++loadVersion
  loading.value = true
  listError.value = ''
  try {
    const result = await listCases(requestedPage)
    if (version !== loadVersion) return
    records.value = result.records
    total.value = result.total
    page.value = result.page
    size.value = result.size
    if (!result.records.some((item) => item.id === detailId.value)) detailId.value = undefined
  } catch (cause) {
    if (version === loadVersion) listError.value = cause instanceof Error ? cause.message : '读取失败，请重试。'
  } finally {
    if (version === loadVersion) loading.value = false
  }
}
async function submitCase() {
  const form = editor.value
  if (!form || busy.value) return
  if (characterCount.value > 5000) { actionError.value = '病例文本合计不能超过 5000 字。'; return }
  if (!textFields.slice(2).some(([key]) => caseContent.test(form.values[key]))) { actionError.value = '请至少填写一项病例内容'; return }
  const payload: CaseInput = { ...form.values, visit_date: form.values.visit_date || null }
  const version = ownerVersion
  actionError.value = ''
  busy.value = true
  try {
    const saved = await saveCase(payload, form.id)
    if (version !== ownerVersion) return
    detailId.value = saved.id
    resetEditor()
    await loadCases(form.id === undefined ? 1 : page.value)
  } catch (cause) {
    if (version === ownerVersion && editor.value === form) actionError.value = cause instanceof Error ? cause.message : '保存失败，请重试。'
  } finally {
    if (version === ownerVersion) busy.value = false
  }
}
async function removeCase(id: number) {
  if (busy.value || editor.value) return
  const version = ownerVersion
  actionError.value = ''
  busy.value = true
  try {
    if (!await confirm('永久删除这条病例？', '删除') || version !== ownerVersion) return
    await deleteCase(id)
    if (version !== ownerVersion) return
    records.value = records.value.filter((item) => item.id !== id)
    if (detailId.value === id) detailId.value = undefined
    total.value = Math.max(0, total.value - 1)
    await loadCases(Math.min(page.value, Math.max(1, Math.ceil(total.value / size.value))))
  } catch (cause) {
    if (version === ownerVersion) actionError.value = cause instanceof Error ? cause.message : '删除失败，请重试。'
  } finally {
    if (version === ownerVersion) busy.value = false
  }
}
watch(() => auth.user?.id, () => {
  const version = ++ownerVersion
  loadVersion += 1
  records.value = []
  detailId.value = undefined
  page.value = 1
  total.value = 0
  loading.value = false
  busy.value = false
  listError.value = ''
  resetEditor()
  // Invalidate immediately, but wait for the auth store to finish writing its session.
  void nextTick(() => { if (version === ownerVersion) void loadCases(1) })
}, { immediate: true, flush: 'sync' })
watch(() => workspace.accountOpen, (open) => { if (!open) void loadCases(1) })
onScopeDispose(() => { ownerVersion += 1; loadVersion += 1 })
</script>

<style scoped>
.case-archive { display: grid; gap: 12px; }
.case-quote { margin-top: 6px; }
</style>
