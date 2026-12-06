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
          <button v-if="openArchive" role="button" tabindex="0" @keydown="activateButton" class="utility-button" aria-label="查看健康档案" @click="$emit('openArchive')"><QIcon name="file" /></button>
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

const props = defineProps<{
  modelValue: string
  label?: string
  placeholder?: string
  contextLabel?: string
  compact?: boolean
  consultation?: boolean
  openArchive?: boolean
  sendLabel?: string
  pending?: boolean
  error?: string
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
  (e: 'send'): void
  (e: 'openArchive'): void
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
.utility-button { display: flex; align-items: center; justify-content: center; width: max(28px, calc(46 * var(--u, 1px))); height: max(28px, calc(46 * var(--u, 1px))); padding: 0; margin: 0; border: 1px solid #ededE8; border-radius: 50%; background: #fff; }
.utility-button .q-icon { width: max(21px, calc(28 * var(--u, 1px))); height: max(21px, calc(28 * var(--u, 1px))); }
.utility-button:hover { background: #f5f5f0; }
.send-button { display: flex; align-items: center; justify-content: center; gap: max(9px, calc(12 * var(--u, 1px))); width: max(135px, calc(205 * var(--u, 1px))); height: max(44px, calc(66 * var(--u, 1px))); padding: 0 16px; margin: 0; border-radius: 50px; background: #2463eb; color: #fff; font-size: clamp(14px, calc(22 * var(--u, 1px)), 26px); font-weight: 600; line-height: 1.4; box-shadow: 0 4px 8px #2463eb30; transition: background-color .18s, box-shadow .18s, transform .16s; }
.send-button:active { transform: scale(.94); }
.send-button .q-icon { width: max(18px, calc(24 * var(--u, 1px))); height: max(18px, calc(24 * var(--u, 1px))); filter: brightness(0) invert(1); }
.send-button:hover { background: #1955dc; box-shadow: 0 5px 12px #2463eb38; }
.send-button[disabled] { background: #e4e4df; color: #767674; box-shadow: none; }
.send-button[disabled] .q-icon { filter: none; opacity: .45; }
.send-round { width: max(28px, calc(48 * var(--u, 1px))); height: max(28px, calc(48 * var(--u, 1px))); padding: 0; border-radius: 50%; }
.input-error { display: block; color: #ad4035; font-size: 13px; margin-top: 10px; line-height: 1.6; }
@media (pointer: coarse) { .utility-button, .send-round { width: 44px; height: 44px; } }
@media (max-width: 600px) { .composer { padding: 17px 16px 14px; } .message-input { font-size: 16px; } .composer-label { margin-bottom: -12px; } .utility-button, .send-round { width: 44px; height: 44px; } }
</style>
