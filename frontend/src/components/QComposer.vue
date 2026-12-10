<template>
  <view class="composer-wrap">
    <view v-if="label" class="composer-label">{{ label }}</view>
    <view class="composer" :class="{ 'composer-invalid': error, 'composer-busy': pending }">
      <textarea
        class="message-input"
        :value="modelValue"
        :placeholder="placeholder || '描述你的不适…'"
        :maxlength="consultation ? -1 : 2000"
        :disabled="pending"
        :auto-height="false"
        :adjust-position="true"
        :focus="focused"
        :aria-label="label || contextLabel || '输入咨询内容'"
        @input="updateValue"
        @blur="focused = false"
        @keydown="handleKeydown"
      />
      <view class="composer-bottom">
        <view class="composer-controls">
          <button v-if="carryCasesAvailable" role="switch" tabindex="0" class="case-pill" :class="{ 'case-pill-on': carryCases }" :aria-checked="carryCases ? 'true' : 'false'" aria-label="携带我的病历数据" @keydown="activateButton" @click="$emit('toggleCarryCases')"><QIcon name="file" /><text>病历数据</text></button>
        </view>
        <text v-if="consultation" class="input-count" :class="{ 'input-error': tooLong }" :aria-label="`已输入 ${length} 字，上限 ${CONSULTATION_TEXT_LIMIT} 字`">{{ length }} / {{ CONSULTATION_TEXT_LIMIT }}</text>
        <button role="button" tabindex="0" @keydown="activateButton" class="send-button" :class="{ 'send-round': compact }" :disabled="sendDisabled" :aria-label="pending ? '正在整理' : sendLabel || '发送消息'" @click="send">
          <text v-if="!compact">{{ pending ? '正在整理…' : sendLabel || '开始交流' }}</text>
          <QIcon :name="pending ? 'clock' : compact ? 'send' : 'arrow-right'" />
        </button>
      </view>
    </view>
    <text v-if="tooLong || error" class="input-error" role="alert" aria-live="assertive">{{ tooLong ? CONSULTATION_TOO_LONG : error }}</text>
  </view>
</template>

<script setup lang="ts">
import { activateButton } from '@/components/buttonKeyboard'
import { computed, nextTick, ref } from 'vue'
import { CONSULTATION_TEXT_LIMIT, CONSULTATION_TOO_LONG, consultationTextLength } from '@/stores/consultationText'
import QIcon from '@/components/QIcon.vue'

const props = withDefaults(defineProps<{
  modelValue: string
  label?: string
  placeholder?: string
  contextLabel?: string
  compact?: boolean
  consultation?: boolean
  carryCases?: boolean
  carryCasesAvailable?: boolean
  sendLabel?: string
  pending?: boolean
  error?: string
}>(), { carryCases: false, carryCasesAvailable: false })
const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'send'): void
  (e: 'toggleCarryCases'): void
}>()
const focused = ref(false)
const length = computed(() => consultationTextLength(props.modelValue))
const tooLong = computed(() => props.consultation && length.value > CONSULTATION_TEXT_LIMIT)
const sendDisabled = computed(() => props.pending || (props.consultation && (!length.value || tooLong.value)))
function send() { if (!sendDisabled.value) emit('send') }

function updateValue(event: unknown) {
  const input = event as { detail: { value: string } }
  emit('update:modelValue', input.detail.value)
}

function handleKeydown(event: KeyboardEvent) {
  // #ifdef H5
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    send()
  }
  // #endif
}

async function focus() {
  focused.value = false
  await nextTick()
  focused.value = true
}

defineExpose({ focus })
</script>

<style scoped>
.composer-wrap { width: 100%; }
.composer-label { position: relative; z-index: 2; display: inline-block; margin: 0 0 calc(-16 * var(--u, 1px)) max(15px, calc(24 * var(--u, 1px))); padding: max(10px, calc(15 * var(--u, 1px))) max(14px, calc(18 * var(--u, 1px))); border-radius: max(18px, calc(28 * var(--u, 1px))) max(18px, calc(28 * var(--u, 1px))) max(18px, calc(28 * var(--u, 1px))) 2px; background: #ebffbd; color: #1b1b18; font-size: clamp(14px, calc(20 * var(--u, 1px)), 24px); font-weight: 600; line-height: 1.4; }
.composer { display: flex; flex-direction: column; height: var(--composer-height, 190px); min-height: 94px; box-sizing: border-box; padding: max(12px, calc(24 * var(--u, 1px))); border: 1px solid #e9e9e4; border-radius: max(16px, calc(24 * var(--u, 1px))); background: #fff; box-shadow: 0 8px 36px #1b1b1806; transition: border-color .18s, box-shadow .18s; }
.composer:focus-within { border-color: #4b85ff; box-shadow: 0 0 0 2px #2463eb20, 0 8px 36px #1b1b1806; }
.composer-invalid { border-color: #b54a3e; }
.message-input { flex: 1; width: 100%; height: 0; min-height: 25px; color: #1b1b18; font-family: var(--font-ui, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif); font-size: clamp(14px, calc(22 * var(--u, 1px)), 26px); line-height: 1.6; }
.message-input :deep(textarea) { padding: 0; outline: 0; }
.message-input :deep(textarea:focus-visible) { outline: 0; }
.message-input :deep(.uni-textarea-placeholder) { color: #767674; }
.composer-bottom { display: flex; align-items: center; justify-content: space-between; flex-shrink: 0; gap: 12px; margin-top: max(9px, calc(12 * var(--u, 1px))); }
.input-count { margin-left: auto; color: #676762; font-size: 13px; white-space: nowrap; }
.composer-controls { display: flex; align-items: center; gap: max(10px, calc(18 * var(--u, 1px))); }
/* 静默态的文字用 #5c5c5a（白底 6.70:1），--muted #767674 只有 4.48:1，够不到 AA；图标靠 0.72 透明度叠出同一个灰 */
.case-pill { display: inline-flex; align-items: center; gap: max(6px, calc(9 * var(--u, 1px))); height: max(32px, calc(42 * var(--u, 1px))); margin: 0; padding: 0 max(12px, calc(16 * var(--u, 1px))); border: 1px solid var(--line, #e4e4df); border-radius: 999px; background: var(--surface, #fff); color: #5c5c5a; font-size: clamp(12px, calc(18 * var(--u, 1px)), 16px); line-height: 1; transition: background-color .18s, border-color .18s, color .18s; }
.case-pill .q-icon { width: max(16px, calc(21 * var(--u, 1px))); height: max(16px, calc(21 * var(--u, 1px))); opacity: .72; }
.case-pill:hover { border-color: #c9c9c3; }
.case-pill:focus { outline: none; }
.case-pill:focus-visible { outline: 2px solid var(--accent, #2463eb); outline-offset: 2px; }
/* 高亮态整体反白：实心 accent 底 + 白字 + 图标反白，和白底静默态一眼能分开 */
.case-pill-on, .case-pill-on:hover { border-color: var(--accent, #2463eb); background: var(--accent, #2463eb); color: #fff; }
.case-pill-on .q-icon { opacity: 1; filter: brightness(0) invert(1); }
.send-button { display: flex; align-items: center; justify-content: center; gap: max(9px, calc(12 * var(--u, 1px))); width: max(135px, calc(205 * var(--u, 1px))); height: max(44px, calc(66 * var(--u, 1px))); padding: 0 16px; margin: 0; border-radius: 50px; background: #2463eb; color: #fff; font-size: clamp(14px, calc(22 * var(--u, 1px)), 26px); font-weight: 600; line-height: 1.4; box-shadow: 0 4px 8px #2463eb30; transition: background-color .18s, box-shadow .18s, transform .16s; }
.send-button:active { transform: scale(.94); }
.send-button .q-icon { width: max(18px, calc(24 * var(--u, 1px))); height: max(18px, calc(24 * var(--u, 1px))); filter: brightness(0) invert(1); }
.send-button:hover { background: #1955dc; box-shadow: 0 5px 12px #2463eb38; }
.send-button[disabled] { background: #e4e4df; color: #767674; box-shadow: none; }
.send-button[disabled] .q-icon { filter: none; opacity: .45; }
.send-round { width: max(28px, calc(48 * var(--u, 1px))); height: max(28px, calc(48 * var(--u, 1px))); padding: 0; border-radius: 50%; }
.input-error { display: block; color: #ad4035; font-size: 13px; margin-top: 10px; line-height: 1.6; }
@media (pointer: coarse) { .case-pill { height: 44px; } .send-round { width: 44px; height: 44px; } }
@media (max-width: 600px) { .composer { padding: 17px 16px 14px; } .message-input { font-size: 16px; } .composer-label { margin-bottom: -12px; } .case-pill { height: 44px; } .send-round { width: 44px; height: 44px; } }
</style>
