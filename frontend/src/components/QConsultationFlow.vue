<template>
  <view class="consultation-flow live-ui">
    <view v-if="workspace.followUpReminder" class="live-card">
      <text class="live-subtitle">{{ workspace.followUpReminder.title }}</text>
      <template v-if="workspace.followUpReminder.status === 'pending'">
        <view v-for="question in followUpQuestions" :key="question.field" class="question-field"><text class="live-label">{{ question.text }}</text><view class="answer-options"><button v-for="option in question.options" :key="option.value" role="button" tabindex="0" @keydown="activateButton" :aria-pressed="workspace.followUpAnswers[question.field] === option.value" :class="{ selected: workspace.followUpAnswers[question.field] === option.value }" @click="workspace.followUpAnswers[question.field] = option.value">{{ option.text }}</button></view></view>
        <label class="live-label" for="followup-note">补充说明（选填）</label><textarea id="followup-note" v-model="workspace.followUpNote" class="live-textarea" maxlength="200" />
        <button role="button" tabindex="0" @keydown="activateButton" class="live-primary" :disabled="workspace.pending" @click="workspace.submitFollowUp">提交随访</button>
      </template>
      <text v-else class="live-notice">本次随访已处理，记录已保存。</text>
      <view v-if="workspace.followUpResponse?.advice" class="result-section"><text class="live-label">复评建议</text><text v-if="workspace.followUpResponse.advice.narrative" class="live-preserve">{{ workspace.followUpResponse.advice.narrative }}</text><text class="live-preserve">{{ workspace.followUpResponse.advice.text }}</text><text v-for="item in workspace.followUpResponse.supplement?.watch_for || []" :key="item" class="prep-item">{{ item }}</text><text class="prep-item">{{ workspace.followUpResponse.supplement?.next_question || '' }}</text></view>
      <view v-if="workspace.followUpReminder.status !== 'pending' && workspace.followUpReminder.source_episode_id" class="result-section">
        <text class="live-label">原问诊</text>
        <text v-if="workspace.followUpReminder.source_excerpt" class="live-muted">{{ workspace.followUpReminder.source_excerpt }}</text>
        <button role="button" tabindex="0" @keydown="activateButton" class="live-link source-episode-link" @click="$emit('openEpisode', workspace.followUpReminder.source_episode_id)">查看原问诊</button>
      </view>
      <view v-if="workspace.followUpResponse?.supplement?.prepare_idx.length" class="result-section">
        <text class="live-label">就医准备</text><text class="live-muted">本次随访关联了 {{ workspace.followUpResponse.supplement.prepare_idx.length }} 项原问诊准备事项，请在原问诊清单中查看。</text>
        <button v-if="!workspace.followUpReminder.source_episode_id" role="button" tabindex="0" @keydown="activateButton" class="live-link" @click="$emit('openArchive')">查看问诊记录</button>
      </view>
      <view v-if="workspace.followUpResponse?.reminder" class="result-section">
        <text class="live-label">下次提醒</text>
        <text class="live-preserve">{{ workspace.followUpResponse.reminder.title }} · {{ workspace.followUpResponse.reminder.due_at }}</text>
        <text class="live-muted">已加入健康计划，到时会在提醒里出现。</text>
        <button role="button" tabindex="0" @keydown="activateButton" class="live-link" @click="$emit('openPlans')">查看健康计划</button>
      </view>
    </view>
    <view v-if="workspace.safety" class="live-card crisis-card" role="alert" aria-live="assertive">
      <text class="live-subtitle">这里有一份想对你说的</text>
      <text v-for="(line, index) in workspace.safety.copy" :key="index" class="crisis-line">{{ line }}</text>
    </view>
    <view v-if="workspace.waitingForDetail && !workspace.streamActive" class="live-card" role="status" aria-live="polite">
      <text class="live-subtitle">问诊状态待确认</text>
      <text class="live-muted">还未确认本轮是否完成。可以查看最新状态；仍在处理中时，稍后再试。</text>
      <view class="live-actions"><button role="button" tabindex="0" @keydown="activateButton" class="live-secondary" :disabled="workspace.pending" @click="workspace.checkConversation">查看最新状态</button></view>
    </view>
    <view v-if="workspace.failed || workspace.canRetryCreate" class="live-card" role="status" aria-live="polite">
      <text class="live-subtitle">{{ workspace.failed ? '本轮问诊未能完成' : '未能确认问诊是否已创建' }}</text>
      <text v-if="workspace.failed && workspace.recentFailedTurn" class="live-preserve">最近提交：{{ workspace.recentFailedTurn.text }}</text>
      <text class="live-muted">{{ workspace.failed ? '可以沿用这次问诊的已提交内容重试，也可以修改完整主诉并新建问诊。' : '可以重试同一份描述，也可以修改完整主诉并新建问诊。' }}</text>
      <text v-if="workspace.error" class="live-error" role="alert" aria-live="assertive">{{ workspace.error }}</text>
      <view v-if="!workspace.editingReplacement" class="live-actions">
        <button role="button" tabindex="0" @keydown="activateButton" class="live-primary" :disabled="workspace.pending" @click="workspace.retry">{{ workspace.failed ? '重试原问诊' : '重试原描述' }}</button>
        <button role="button" tabindex="0" @keydown="activateButton" class="live-secondary" :disabled="workspace.pending" @click="editReplacement">修改后新建问诊</button>
      </view>
    </view>
    <view v-if="workspace.editingReplacement" class="live-card">
      <QComposer ref="replacementComposer" v-model="workspace.replacementDraft" consultation label="完整的新主诉" send-label="确认新建问诊" :pending="workspace.pending" :error="workspace.error" :carry-cases="workspace.carryCases" :carry-cases-available="workspace.carryCasesAvailable" @send="workspace.sendReplacement" @toggle-carry-cases="workspace.toggleCarryCases" />
      <button role="button" tabindex="0" @keydown="activateButton" class="live-link" @click="workspace.cancelReplacement">取消修改</button>
    </view>
    <view v-if="workspace.pendingQuestion && !workspace.failed && !workspace.waitingForDetail" class="live-card clarification-card">
      <text class="live-subtitle">{{ workspace.pendingQuestion.not_understood ? '没太听懂你的描述' : '想再确认一点' }}</text>
      <text class="question-text">{{ workspace.pendingQuestion.text }}</text>
      <input id="clarify-answer" v-model="workspace.answerText" class="live-input" :maxlength="-1" :disabled="workspace.pending" placeholder="一句话说说就好，可以顺带提到别的感受" @keydown="answerKeydown" />
      <text class="live-muted" :aria-label="`已输入 ${answerLength} 字，上限 ${CONSULTATION_TEXT_LIMIT} 字`">{{ answerLength }} / {{ CONSULTATION_TEXT_LIMIT }}</text>
      <text v-if="answerTooLong || workspace.error" class="live-error" role="alert" aria-live="assertive">{{ answerTooLong ? CONSULTATION_TOO_LONG : workspace.error }}</text>
      <view class="live-actions">
        <button role="button" tabindex="0" @keydown="activateButton" class="live-primary" :disabled="answerDisabled" @click="sendAnswer">提交回答</button>
        <button role="button" tabindex="0" @keydown="activateButton" class="live-secondary" :disabled="workspace.pending" @click="workspace.submitAnswer('unknown')">不知道</button>
        <button v-if="workspace.pendingQuestion.can_skip" role="button" tabindex="0" @keydown="activateButton" class="live-secondary" :disabled="workspace.pending" @click="workspace.submitAnswer('skip')">跳过此问</button>
      </view>
    </view>
    <view v-if="workspace.notice?.kind === 'supplement_failed'" class="live-card" role="status" aria-live="polite">
      <text class="live-preserve">{{ workspace.notice.text }}</text>
    </view>
    <!-- 契约 #5：修订成功下发 result_updated 瞬态提示；不重开历史、只属于本轮补充 -->
    <view v-if="workspace.notice?.kind === 'result_updated'" class="live-card" role="status" aria-live="polite">
      <text class="live-subtitle">建议已更新</text>
      <text class="live-preserve">{{ workspace.notice.text }}</text>
    </view>
    <!-- 流内叙述先到即可显示：结果落库后由对话流里的结果卡接管，这里不重复 -->
    <view v-if="workspace.narrative && !workspace.result" class="live-card narrative-card">
      <text class="reply-heading">清诉的回复</text>
      <text class="narrative">{{ workspace.narrative }}</text>
    </view>
    <!-- 覆盖不足只对着这一轮结论讲，放在结果卡之后读起来才顺 -->
    <view v-if="workspace.notice?.kind === 'out_of_coverage'" class="live-card" role="status" aria-live="polite">
      <text class="live-notice">{{ workspace.notice.text }}</text>
    </view>
    <view v-if="workspace.notice && workspace.notice.kind === 'not_understood' && !workspace.result" class="live-card">
      <text class="live-subtitle">这次没太听懂你的描述</text>
      <text class="live-preserve">{{ workspace.notice.text }}</text>
      <view class="live-actions"><button role="button" tabindex="0" @keydown="activateButton" class="live-primary" v-if="!workspace.editingReplacement" @click="editReplacement">重新描述</button></view>
    </view>
    <view v-if="workspace.noConclusionText" class="live-card">
      <text class="live-subtitle">这次没有核验出有依据的结论</text>
      <text class="live-preserve">{{ workspace.noConclusionText }}</text>
    </view>
    <view v-if="workspace.saved && workspace.reminderCreated && !workspace.followUpReminder" class="live-card reminder-receipt" role="status" aria-live="polite">
      <QIcon name="calendar" />
      <view class="reminder-copy"><text class="live-subtitle">已创建提醒</text><text>可在健康计划中查看时间和内容。</text></view>
      <button role="button" tabindex="0" @keydown="activateButton" class="live-link" @click="$emit('openPlans')">查看健康计划</button>
    </view>
  </view>
</template>

<script setup lang="ts">
import { activateButton } from '@/components/buttonKeyboard'
import { computed, nextTick, ref } from 'vue'
import QComposer from '@/components/QComposer.vue'
import QIcon from '@/components/QIcon.vue'
import { CONSULTATION_TEXT_LIMIT, CONSULTATION_TOO_LONG, consultationTextLength } from '@/stores/consultationText'
import { useLiveWorkspaceStore } from '@/stores/liveWorkspace'
defineEmits<{ (e: 'openArchive'): void; (e: 'openPlans'): void; (e: 'openEpisode', episodeId: number): void }>()
const workspace = useLiveWorkspaceStore()
const replacementComposer = ref<InstanceType<typeof QComposer> | null>(null)
const answerLength = computed(() => consultationTextLength(workspace.answerText))
const answerTooLong = computed(() => answerLength.value > CONSULTATION_TEXT_LIMIT)
const answerDisabled = computed(() => workspace.pending || !answerLength.value || answerTooLong.value)
function sendAnswer() { if (!answerDisabled.value) void workspace.submitAnswer('answer') }
function answerKeydown(event: KeyboardEvent) {
  // #ifdef H5
  if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); sendAnswer() }
  // #endif
}
async function editReplacement() {
  workspace.editReplacement()
  await nextTick()
  replacementComposer.value?.focus()
}
const followUpQuestions = [
  { field: 'relieved', text: '症状是否缓解？', options: [{ value: 'yes', text: '已缓解' }, { value: 'no', text: '未缓解' }, { value: 'worse', text: '加重' }] },
  { field: 'visited', text: '是否已经就诊？', options: [{ value: 'yes', text: '是' }, { value: 'no', text: '否' }] },
  { field: 'new_symptom', text: '是否出现新症状？', options: [{ value: 'yes', text: '是' }, { value: 'no', text: '否' }] },
] as const
</script>

<style scoped>
.consultation-flow { margin-left: max(0px, calc(46 * var(--u))); }
.consultation-flow .live-card { padding: 22px; border-radius: 18px; box-shadow: 0 4px 20px #1b1b1803; }
.question-text { display: block; margin: 14px 0 18px; font-size: 17px; line-height: 1.8; }
.crisis-card { border-color: #f0e3d8; }
.crisis-line { display: block; margin-top: 12px; font-size: 15px; line-height: 2; }
.question-field { margin-top: 18px; }
.answer-options { display: flex; flex-wrap: wrap; gap: 6px; margin: 9px 0; }
.answer-options button { padding: 8px 12px; border: 1px solid #e4e4df; border-radius: 20px; background: #fff; }
.answer-options .selected { border-color: #9bb7ff; background: #f0f5ff; color: #2463eb; }
.consultation-flow .narrative-card { padding: 28px; border-color: #dce6f5; background: #f8faff; }
.reply-heading { display: block; margin-bottom: 16px; color: #526a8c; font-size: 13px; }
.narrative { display: block; font-size: 18px; line-height: 2; white-space: pre-wrap; overflow-wrap: anywhere; }
.source-episode-link { width: fit-content; min-height: 44px; padding: 7px 0; border: 0; border-radius: 0; background: transparent; box-shadow: none; }
.source-episode-link::after { border: 0; }
.reminder-receipt { display: flex; align-items: center; flex-wrap: wrap; gap: 14px; border-color: #d6e5db; background: #f4f8f5; }
.reminder-receipt > .q-icon { width: 26px; height: 26px; color: #38654a; }
.reminder-copy { flex: 1 1 180px; font-size: 14px; line-height: 1.8; }
.reminder-copy .live-subtitle { display: block; margin-bottom: 4px; }
.reminder-receipt .live-link { min-height: 44px; }
.result-section { margin: 24px 0; padding-left: 12px; border-left: 2px solid #e4e4df; }
.prep-item { display: block; margin-top: 7px; font-size: 14px; }
@media (max-width: 600px) { .consultation-flow { margin-left: 0; } .consultation-flow .live-card { padding: 18px 16px; } .narrative { font-size: 17px; } }
</style>
