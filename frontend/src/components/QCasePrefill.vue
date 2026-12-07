<template>
  <view class="case-prefill">
    <view v-if="!open" class="live-actions">
      <button role="button" tabindex="0" class="live-secondary" @keydown="activateButton" @click="open = true">从病历文本导入</button>
    </view>
    <view v-else class="case-prefill-panel">
      <label id="case-prefill-text-label" class="live-label" for="case-prefill-text">病历原文</label>
      <textarea id="case-prefill-text" ref="textArea" v-model="recordText" class="live-textarea case-prefill-text" :maxlength="-1" :disabled="submitting" placeholder="粘贴病历原文，或选择 TXT 文件" />
      <text v-if="overflow" class="live-muted live-error">已超出 5000 字</text>
      <text v-else class="live-muted">{{ codePoints }} / 5000 字</text>
      <text v-if="message" class="live-error" role="alert" aria-live="assertive">{{ message }}</text>
      <view class="live-actions">
        <button role="button" tabindex="0" class="live-secondary" :disabled="submitting" @keydown="activateButton" @click="chooseTxt">选择 TXT 文件</button>
        <button role="button" tabindex="0" class="live-primary" :disabled="submitting || overflow" @keydown="activateButton" @click="recognize">{{ submitting ? '识别中…' : '识别' }}</button>
        <button role="button" tabindex="0" class="live-secondary" @keydown="activateButton" @click="close">收起</button>
      </view>
    </view>
  </view>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, watch, type ComponentPublicInstance } from 'vue'
import { generateCasePrefill, type CasePrefillResult } from '@/api/archive'
import { ApiError } from '@/request'
import { activateButton } from '@/components/buttonKeyboard'

const emit = defineEmits<{ (event: 'filled', result: CasePrefillResult): void }>()
const open = ref(false)
const recordText = ref('')
const submitting = ref(false)
const message = ref('')
const textArea = ref<ComponentPublicInstance>()
// uni 的 H5 label 组件不保留 for，控件本体又在 wrapper 里：把标签名直接挂到内层控件上，
// 与 QArchiveCases 给表单字段设 aria-labelledby 的做法一致。
// #ifdef H5
watch([open, textArea], ([isOpen, area]) => {
  const wrapper: unknown = area?.$el
  if (!isOpen || !wrapper || !(wrapper instanceof HTMLElement)) return
  wrapper.querySelector('textarea')?.setAttribute('aria-labelledby', 'case-prefill-text-label')
}, { flush: 'post' })
// #endif
// 后端剥掉开头一个 BOM 再校验码点（docs/api.md 18.1），字数与发出去的正文用同一个串。
const recordBody = computed(() => recordText.value.replace(/^\ufeff/, ''))
const codePoints = computed(() => Array.from(recordBody.value).length)
const overflow = computed(() => codePoints.value > 5000)
// 面板挂在编辑器的 v-if 下：保存成功、离开、账号切换都会卸载它，迟到的响应不能回传表单。
let disposed = false
onScopeDispose(() => { disposed = true })

function close() {
  open.value = false
  message.value = ''
}
function describe(cause: unknown) {
  const code = cause instanceof ApiError ? cause.code : 0
  if (code === 6001) return '该功能暂未开放'
  if (code === 6002) return '这段文本未通过平台校验'
  if (code === 6003 || code === 4004) return '没有识别出可用信息'
  if (code === 4001 || code === 4002 || code === 4003) return '平台暂时不可用，请稍后再试'
  return '识别失败，请稍后再试'
}
function chooseTxt() {
  uni.chooseFile({
    count: 1,
    extension: ['.txt'],
    success: (result) => {
      const chosen = Array.isArray(result.tempFiles) ? result.tempFiles[0] : result.tempFiles
      if (!(chosen instanceof File)) { message.value = '文件读取失败，请改用粘贴'; return }
      const reader = new FileReader()
      reader.onload = () => {
        const text = reader.result
        if (typeof text !== 'string') { message.value = '文件读取失败，请改用粘贴'; return }
        recordText.value = text
        message.value = ''
      }
      reader.onerror = () => { message.value = '文件读取失败，请改用粘贴' }
      reader.readAsText(chosen)
    },
    fail: () => { message.value = '文件读取失败，请改用粘贴' },
  })
}
async function recognize() {
  if (submitting.value || overflow.value) return
  submitting.value = true
  message.value = ''
  try {
    const result = await generateCasePrefill(recordBody.value)
    if (disposed) return
    emit('filled', result)
    close()
  } catch (cause) {
    if (!disposed) message.value = describe(cause)
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.case-prefill-panel { display: grid; gap: 8px; }
.case-prefill-text { height: 180px; }
</style>
