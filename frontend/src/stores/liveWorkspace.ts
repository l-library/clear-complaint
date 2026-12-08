import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { useAuthStore } from '@/stores/auth'
import { useProfileDraftStore } from '@/stores/profileDraft'
import { getProfile, type Profile } from '@/api/profile'
import { getPrivacyMeta } from '@/api/meta'
import { respondReminder, type ReminderItem, type ReminderResponseResult } from '@/api/archive'
import { CONSULTATION_TEXT_LIMIT, CONSULTATION_TOO_LONG, consultationTextLength, trimConsultationText } from '@/stores/consultationText'
import { createIdempotencyKey } from '@/request/idempotency'
import {
  createEpisodeStream, clarifyEpisodeStream, retryEpisodeStream,
  getEpisode, listEpisodes, type AnswerAction, type EpisodeDetail, type EpisodeResult, type EpisodeSummary,
  type EpisodeStreamEvent, type PendingQuestion, type SafetyPayload,
} from '@/api/episodes'


// 回答在对话里的可见文案唯一来源：answer 用用户原文，不知道/跳过各有固定说法，都不转成「没有」
function answerCopy(action: AnswerAction, text: string) {
  return action === 'answer' ? trimConsultationText(text) : action === 'unknown' ? '我不清楚' : '已跳过此问'
}

export type WorkspaceTab = 'chat' | 'archive' | 'plans' | 'daily'

interface Message { id: string; role: 'user' | 'assistant'; content: string }
type TurnInput = Parameters<typeof clarifyEpisodeStream>[1]
type Submission = { kind: 'complaint'; raw: string } | {
  kind: 'clarify' | 'supplement'; raw: string; turn: TurnInput; turnIndex: number; bubble: string
}
const DETAIL_RECHECK_DELAYS = [0, 250, 700]
// 建流前 404：自动选材不带 case_ids，后端只会在点名的资源不存在时这样回，
// 所以文案不点名病例，也不指引用户去关一个跟本次失败无关的开关
const REQUEST_NOT_FOUND = '请求的内容已不存在，请重新发起。'
// 回执里的 skipped 原因只有四种（docs/api.md gate.clinical_records）
const CASE_SKIP_REASON: Record<string, string> = {
  no_visit_date: '没有就诊日期，未带上',
  out_of_window: '超过 12 个月，未带上',
  budget: '内容过长，未带上',
  not_found: '已被删除，未带上',
}

export const useLiveWorkspaceStore = defineStore('live-workspace', () => {
  const auth = useAuthStore()
  const screen = ref<'landing' | 'workspace'>('landing')
  const activeTab = ref<WorkspaceTab>('chat')
  const draft = ref('')
  const messages = ref<Message[]>([])
  const pending = ref(false)
  const error = ref('')
  const streamActive = ref(false)
  const needsDetail = ref(false)
  const canRetryCreate = ref(false)
  // 问诊默认带上病例：开→请求体省略 case_ids 由后端自动取，关→发空列表明确不带
  const carryCases = ref(true)
  // 开关摆不摆得出来由后端披露：出厂默认不带，摆一个开着却一份都不带的开关是骗人
  const carryCasesAvailable = ref(false)
  const editingReplacement = ref(false)
  const replacementDraft = ref('')
  const stage = ref('')
  const patientProfile = ref<Profile | null>(null)
  const detail = ref<EpisodeDetail | null>(null)
  const episodeId = ref<number | null>(null)
  const pendingQuestion = ref<PendingQuestion | null>(null)
  const answerText = ref('')
  const safety = ref<SafetyPayload | null>(null)
  const narrative = ref<string | null>(null)
  const notice = ref<{ kind: string; text: string } | null>(null)
  const history = ref<EpisodeSummary[]>([])
  const historyPage = ref(0)
  const historyTotal = ref(0)
  const accountOpen = ref(false)
  const initialized = ref(false)
  const selectedPlanTab = ref<'all' | 'follow_up' | 'medication'>('all')
  const followUpReminder = ref<ReminderItem | null>(null)
  const followUpAnswers = ref({ relieved: '', visited: '', new_symptom: '' })
  const followUpNote = ref('')
  const followUpResponse = ref<ReminderResponseResult | null>(null)
  // 结果卡挂在推出它的那条用户气泡之后：旧版不删，新版接在下面
  const resultMarks = ref<Array<{ afterId: string; revision: number }>>([])
  let generation = 0
  let messageId = 0
  let initialization: Promise<void> | null = null
  let carryCasesDisclosure: Promise<boolean> | null = null
  let lastRequest: { complaint: string; cityCode?: string; key: string; carryCases: boolean } | null = null
  let submission: Submission | null = null
  // 建流失败的原始错误：404 用来区分「请求的东西服务端没有」，普通错误仍只看 error 文案
  let streamError: unknown = null
  // 当前 error 是否只是这一次输入的提示；请求失败的错误不记进来，重试还要靠它。
  let inputNotice = ''
  const saved = computed(() => Boolean(detail.value?.episode.saved_at))
  // 读屏播报：常驻 live region 的文本，优先级 阶段 > 通知 > 保存完成。
  // 流式正文自己不播报，只播报节点性变化，避免逐字轰炸。
  const announcement = computed(() => {
    if (stage.value) return stage.value
    if (notice.value?.text) return notice.value.text
    return saved.value ? '已保存至健康档案' : ''
  })
  const reminderCreated = computed(() => Boolean(detail.value?.reminder_created))
  const result = computed(() => detail.value?.result ?? null)
  const failed = computed(() => detail.value?.episode.status === 'failed' && !needsDetail.value)
  const waitingForDetail = computed(() => needsDetail.value || detail.value?.episode.status === 'generating')
  const recentFailedTurn = computed(() => {
    const turns = detail.value?.turns ?? []
    const turn = turns[turns.length - 1]
    return turn?.action === 'answer' && turn.text ? turn : null
  })
  const noConclusionText = computed(() => {
    if (result.value) return null
    return notice.value?.kind === 'no_conclusion' ? notice.value.text : null
  })
  const profile = computed(() => ({ name: patientProfile.value?.name || (auth.isLoggedIn ? '我的账户' : '未登录'), age: patientProfile.value?.age_years, description: auth.user?.phone || '登录后管理健康记录' }))
  const activeConversation = computed(() => episodeId.value ? ({ id: String(episodeId.value), title: detail.value?.episode.complaint_text || messages.value.find((item) => item.role === 'user')?.content || '新的问诊' }) : null)
  const recentConversations = computed(() => history.value.map((item) => ({ id: String(item.id), title: item.complaint_excerpt })))
  const readyToSend = computed(() => auth.isLoggedIn && initialized.value && patientProfile.value && patientProfile.value.required_missing.length === 0)
  // 回执只说服务端 gate.clinical_records 里有的：开关开着但一份没带上时不假装带了
  const caseReceipt = computed(() => {
    const receipt = detail.value?.gate?.clinical_records
    if (!receipt) return []
    const lines: string[] = []
    if (receipt.count > 0) lines.push(`已带上 ${receipt.count} 份病例`)
    const reasons = new Map<string, number>()
    for (const skipped of receipt.skipped ?? []) reasons.set(skipped.reason, (reasons.get(skipped.reason) ?? 0) + 1)
    for (const [reason, count] of reasons) lines.push(`${count} 份病例${CASE_SKIP_REASON[reason] ?? '未带上'}`)
    return lines
  })
  function openWorkspace(tab: WorkspaceTab = 'chat') {
    clearInputNotice()
    screen.value = 'workspace'
    activeTab.value = tab
    // 直进 chat 的入口（小程序冷启动、消息重开）也拿得到披露
    if (tab === 'chat') ensureCarryCasesDisclosure()
  }
  function newConversation() {
    generation += 1; pending.value = false; messages.value = []; detail.value = null; episodeId.value = null
    pendingQuestion.value = null; answerText.value = ''; safety.value = null; notice.value = null; narrative.value = null
    error.value = ''; stage.value = ''; lastRequest = null; submission = null; carryCases.value = true; streamError = null
    streamActive.value = false; needsDetail.value = false; canRetryCreate.value = false
    editingReplacement.value = false; replacementDraft.value = ''; draft.value = ''
    followUpReminder.value = null; followUpResponse.value = null; followUpNote.value = ''
    resultMarks.value = []
    followUpAnswers.value = { relieved: '', visited: '', new_symptom: '' }
    openWorkspace()
  }
  function reset() {
    const previousScreen = screen.value, previousTab = activeTab.value
    newConversation(); screen.value = previousScreen; activeTab.value = previousTab
    history.value = []; historyTotal.value = 0; historyPage.value = 0
    patientProfile.value = null; initialized.value = false; draft.value = ''
    initialization = null
  }
  function addMessage(role: Message['role'], content: string) {
    const id = `live-${++messageId}`
    messages.value.push({ id, role, content })
    return id
  }
  async function loadHistory(more = false, current = () => true) {
    if (!auth.isLoggedIn) return
    const owner = auth.user?.id
    const page = more ? historyPage.value + 1 : 1
    const response = await listEpisodes(undefined, page)
    if (owner !== auth.user?.id || !current()) return
    history.value = more ? [...history.value, ...response.records] : response.records
    historyPage.value = page; historyTotal.value = response.total
  }
  async function initialize(force = false) {
    ensureCarryCasesDisclosure()
    if (!auth.isLoggedIn || (initialized.value && !force)) return
    if (initialization) return initialization
    const owner = auth.user?.id
    error.value = ''
    const task = (async () => {
      try {
        await auth.ensureFreshSession()
        const response = await getProfile()
        if (owner !== auth.user?.id) return
        patientProfile.value = response.profile
        initialized.value = true
        await loadHistory()
      } catch (cause) { if (owner === auth.user?.id) error.value = message(cause) }
    })()
    initialization = task
    try { await task } finally { if (initialization === task) initialization = null }
  }
  // 披露是部署级事实且一次会话不会变：取一次就缓住（连失败一起缓），发每条消息都要重开会话，不能每条请求一次
  function ensureCarryCasesDisclosure() {
    carryCasesDisclosure ??= getPrivacyMeta()
      .then((meta) => meta.carry_cases === true)
      // 拿不到披露按不可用处理：宁可不渲染，也不站在一个可能什么都不带的开关上
      .catch(() => false)
    void carryCasesDisclosure.then((available) => { carryCasesAvailable.value = available })
  }
  function message(cause: unknown) { return cause instanceof Error ? cause.message : '请求失败，请重试。' }
  // 修订成功的提示只是本次会话的瞬态反馈：详情里没有对应字段，重开历史或再拉详情都不应复现
  function clearTransientNotice() { if (notice.value?.kind === 'result_updated') notice.value = null }
  function beginRun() {
    const run = ++generation, owner = auth.user?.id
    return () => run === generation && owner === auth.user?.id
  }
  // 旧版结论不删：每次补充都会留下上一版的叙述与建议，按修订号从旧到新排在现行版本之上
  const resultHistory = computed(() => [...(detail.value?.result_history ?? [])].sort((left, right) => left.revision - right.revision))
  function replayMessages(value: EpisodeDetail) {
    messages.value = []; resultMarks.value = []
    let last = addMessage('user', value.episode.complaint_text)
    for (const turn of value.turns ?? []) {
      if (turn.question) addMessage('assistant', turn.question)
      const text = answerCopy(turn.action, turn.text ?? '')
      if (text) last = addMessage('user', text)
      if (turn.revision) markResult(last, turn.revision)
    }
    // 未经补充的旧问诊没有配对轮次：现行版本照样跟着最后一句落下
    markResult(last, value.episode.revision ?? 0)
  }
  function markResult(afterId: string | undefined, revision: number | undefined) {
    if (!afterId || !revision || revision <= 0 || resultMarks.value.some((mark) => mark.revision === revision)) return
    resultMarks.value.push({ afterId, revision })
  }
  function resultForRevision(revision: number): EpisodeResult | null {
    if (revision === detail.value?.episode.revision) return detail.value?.result ?? null
    return detail.value?.result_history?.find((item) => item.revision === revision)?.result ?? null
  }
  function applyDetail(value: EpisodeDetail) {
    // 本轮新版结论接在刚发出的那句之后；重开会话时由重放负责落点
    const lastUser = [...messages.value].reverse().find((item) => item.role === 'user')
    markResult(lastUser?.id, value.episode.revision)
    detail.value = value; episodeId.value = value.episode.id
    // N4：叙述随当前修订走（docs/narrative-layer.md 第 5 节）——详情是单一事实源，
    // 当前版没有叙述就清空，旧版叙述只在 result_history 里
    const detailNarrative = value.result?.narrative
    narrative.value = typeof detailNarrative === 'string' && detailNarrative ? detailNarrative : null
    const pending = value.clarify?.pending || null
    // 恢复待答问题；同一编号不重复展示（后端台账幂等）
    pendingQuestion.value = pending
    safety.value = value.gate?.crisis || null
    // 删空不出档（约束四）：历史重开没有 notice 事件，用详情下发的文案补回通知卡片
    // （文案只有一个事实源：后端 compose）；打开别的问诊时清掉残留的删空卡片，避免跨问诊串显
    if (!value.result && value.gate?.no_conclusion && value.no_conclusion_notice) {
      if (notice.value?.kind !== 'no_conclusion') notice.value = { kind: 'no_conclusion', text: value.no_conclusion_notice }
    } else if (notice.value?.kind === 'no_conclusion' && (value.result || !value.gate?.no_conclusion)) {
      notice.value = null
    }
    // 没听懂终态同理（PR-C）：历史重开用详情文案补回通知卡，打开别的问诊时清掉残留卡片
    if (!value.result && value.gate?.not_understood && value.not_understood_notice) {
      if (notice.value?.kind !== 'not_understood') notice.value = { kind: 'not_understood', text: value.not_understood_notice }
    } else if (notice.value?.kind === 'not_understood' && (value.result || !value.gate?.not_understood)) {
      notice.value = null
    }
    // 补充失败（修订失败）同理：result 仍在，历史重开用详情文案补回通知卡；打开别的问诊时清掉残留
    if (value.gate?.supplement_failed && value.supplement_failed_notice) {
      if (notice.value?.kind !== 'supplement_failed') notice.value = { kind: 'supplement_failed', text: value.supplement_failed_notice }
    } else if (notice.value?.kind === 'supplement_failed' && !value.gate?.supplement_failed) {
      notice.value = null
    }
    // 覆盖范围文案详情里没有对应字段可补，重开时显示通用零依据说明；但残留卡片不得串到别的问诊
    if (notice.value?.kind === 'out_of_coverage' && !value.result?.out_of_coverage) notice.value = null
  }
  async function openConversation(id: string) {
    if (!auth.isLoggedIn) { accountOpen.value = true; return false }
    const numeric = Number(id)
    if (!Number.isSafeInteger(numeric) || numeric <= 0) return false
    if (episodeId.value === numeric) {
      openWorkspace()
      if (waitingForDetail.value && !pending.value) await checkConversation()
      return true
    }
    const current = beginRun()
    if (streamActive.value) {
      if (episodeId.value) needsDetail.value = true
      else if (lastRequest) canRetryCreate.value = true
    }
    streamActive.value = false; stage.value = ''; pending.value = true; error.value = ''
    try {
      const value = await getEpisode(numeric)
      if (!current()) return false
      newConversation()
      replayMessages(value); applyDetail(value)
      return true
    } catch { if (current()) error.value = '无法读取这次问诊，请重试。'; return false }
    finally { if (current()) pending.value = false }
  }
  function committedTurn(value: EpisodeDetail, submitted: Exclude<Submission, { kind: 'complaint' }>) {
    const turn = value.turns?.[submitted.turnIndex]
    return turn?.kind === submitted.kind && turn.action === submitted.turn.action && turn.text === submitted.turn.text
  }
  function settleSubmission(value: EpisodeDetail) {
    const submitted = submission
    if (!submitted) return
    const hardFailure = value.episode.status === 'failed'
    const input = submitted.kind === 'clarify' ? answerText : draft
    if (submitted.kind !== 'complaint' && !committedTurn(value, submitted)) {
      messages.value = messages.value.filter((item) => item.id !== submitted.bubble)
      if (!hardFailure) error.value = '本次内容未提交，请核对后再发送。'
    } else {
      // 留着已入账但硬失败的快照；同一问诊重试成功后，只清空仍相同的输入。
      if (hardFailure) return
      if (!value.gate?.supplement_failed && input.value === submitted.raw) input.value = ''
    }
    submission = null
  }
  async function reconcile(id: number, current: () => boolean, delays: number[], interrupted = false) {
    for (const [index, delay] of delays.entries()) {
      if (delay) await new Promise((resolve) => setTimeout(resolve, delay))
      if (!current()) return
      try {
        const value = await getEpisode(id)
        if (!current()) return
        if (value.episode.status === 'generating' || (interrupted && index < delays.length - 1 &&
            submission && submission.kind !== 'complaint' && !committedTurn(value, submission))) {
          applyDetail(value)
          continue
        }
        applyDetail(value)
        settleSubmission(value)
        needsDetail.value = false
        return
      } catch { /* A disconnected stream can race the final database write. */ }
    }
    if (current()) needsDetail.value = true
  }
  async function refreshHistory(current: () => boolean) {
    try { await loadHistory(false, current) } catch { /* Detail remains authoritative if history is unavailable. */ }
  }
  async function checkConversation() {
    if (pending.value || !episodeId.value) return
    const current = beginRun()
    pending.value = true; error.value = ''
    try {
      await reconcile(episodeId.value, current, [0])
      if (current()) await refreshHistory(current)
    } finally { if (current()) pending.value = false }
  }
  async function runStream(action: (onEvent: (event: EpisodeStreamEvent) => void) => Promise<void>) {
    const current = beginRun()
    pending.value = true; streamActive.value = true; needsDetail.value = false
    error.value = ''; stage.value = '正在连接服务…'
    clearTransientNotice()
    let interrupted = false
    streamError = null
    try {
      await auth.ensureFreshSession()
      if (!current()) return
      await action((event) => {
        if (!current()) return
        const data = event.data
        const id = Number(data.episode_id)
        if (Number.isSafeInteger(id) && id > 0) { episodeId.value = id; canRetryCreate.value = false }
        if (event.event === 'stage' && typeof data.text === 'string') stage.value = data.text
        if (event.event === 'question' && typeof data.question_id === 'string') {
          // 单问协议（io.6 / request.v2）：一次一问，后端赋稳定号
          pendingQuestion.value = {
            question_id: String(data.question_id),
            purpose: String(data.purpose || 'other'),
            text: String(data.text || ''),
            can_skip: Boolean(data.can_skip),
            not_understood: Boolean(data.not_understood),
          }
        }
        if (event.event === 'safety' && data.kind === 'crisis') {
          safety.value = {
            kind: 'crisis',
            rule_ids: Array.isArray(data.rule_ids) ? data.rule_ids.map(String) : [],
            version: Number(data.version) || 0,
            copy: Array.isArray(data.copy) ? data.copy.map(String) : [],
          }
        }
        if (event.event === 'result_section' && data.section === 'narrative' && typeof data.payload === 'string' && data.payload) {
          // N4：叙述段先于表单段下发（docs/api.md 5.11）；存下即显示，done 后 applyDetail 再对齐一次
          narrative.value = data.payload
        }
        if (event.event === 'notice' && typeof data.text === 'string') {
          notice.value = { kind: String(data.kind || ''), text: data.text }
        }
      })
    } catch (cause) { interrupted = true; streamError = cause }
    try {
      if (!current()) return
      const id = episodeId.value
      if (!id) {
        canRetryCreate.value = true
        return
      }
      await reconcile(id, current, DETAIL_RECHECK_DELAYS, interrupted)
      if (current()) await refreshHistory(current)
    } finally {
      if (current()) { pending.value = false; streamActive.value = false; stage.value = '' }
    }
  }
  function validateText(raw: string, empty: string) {
    const length = consultationTextLength(raw)
    if (!length || length > CONSULTATION_TEXT_LIMIT) {
      inputNotice = length ? CONSULTATION_TOO_LONG : empty
      error.value = inputNotice
      return false
    }
    return true
  }
  function requireProfile() {
    if (readyToSend.value) return true
    error.value = auth.isLoggedIn ? '请先完善出生日期与性别，并保存档案。' : '请先登录，再开始问诊。'
    accountOpen.value = true
    return false
  }
  // 账户面板由 QWorkspace 用 v-if 挂载，关闭即卸载组件，组件内的 watcher 会跟着被 dispose，
  // 所以“关闭即结束这次表单会话”必须落在这个常驻 store 里，三条关闭路径都走这里。
  function closeAccount() {
    accountOpen.value = false
    const draft = useProfileDraftStore()
    draft.error = ''
    draft.notice = ''
  }
  function toggleCarryCases() {
    carryCases.value = !carryCases.value
    if (episodeId.value || !lastRequest) return
    // 还没建出问诊时改开关：请求体变了就换幂等键，否则重试会命中上一次的问诊
    lastRequest = { ...lastRequest, carryCases: carryCases.value, key: createIdempotencyKey() }
  }
  function createConversation(raw: string) {
    // 先记下开关：newConversation 会把它复位成默认开，这次发送仍按用户当下的选择
    const carry = carryCases.value
    newConversation()
    carryCases.value = carry
    const complaint = trimConsultationText(raw)
    draft.value = raw
    addMessage('user', complaint)
    // 带不带病例和主诉、城市一起冻进快照：重试沿用同一选择，开关变化换幂等键
    lastRequest = { complaint, cityCode: patientProfile.value?.city_code || undefined, carryCases: carry, key: createIdempotencyKey() }
    submission = { kind: 'complaint', raw }
    void sendOriginalComplaint()
  }
  async function sendOriginalComplaint() {
    const request = lastRequest
    if (!request) return
    // 开着就不指定病例（省略 case_ids 让后端按访日倒序取），关着就发空列表明确不带
    await runStream((onEvent) => createEpisodeStream(request.complaint, onEvent, request.cityCode, request.key, request.carryCases ? undefined : []))
    if (episodeId.value) return
    // 建流前服务端回了 404（资源不存在）：保留输入让用户重试，文案只陈述事实
    if ((streamError as { code?: unknown } | null)?.code === 404) error.value = REQUEST_NOT_FOUND
  }
  function submitTurn(id: number, turn: TurnInput, raw: string) {
    const bubble = addMessage('user', answerCopy(turn.action, turn.text))
    submission = { kind: turn.question_id === null ? 'supplement' : 'clarify', raw, turn, bubble, turnIndex: detail.value?.turns?.length ?? 0 }
    return runStream((onEvent) => clarifyEpisodeStream(id, turn, onEvent))
  }
  function sendMessage() {
    if (pending.value) return false
    const raw = draft.value
    if (followUpReminder.value) {
      if (raw.trim()) { followUpNote.value = raw.trim(); void submitFollowUp() }
      return false
    }
    if (editingReplacement.value || (screen.value === 'workspace' && (failed.value || waitingForDetail.value || canRetryCreate.value))) return false
    if (!validateText(raw, '请先填写要描述的内容。') || !requireProfile()) return false
    if (screen.value === 'workspace' && pendingQuestion.value) { error.value = '请先回答上方的问题。'; return false }
    if (screen.value === 'workspace' && episodeId.value && result.value) {
      void submitTurn(episodeId.value, { question_id: null, action: 'answer', text: trimConsultationText(raw) }, raw)
      return false
    }
    createConversation(raw)
    return true
  }
  async function submitAnswer(action: AnswerAction, text?: string) {
    const question = pendingQuestion.value
    if (!episodeId.value || !question || pending.value || waitingForDetail.value || failed.value) return
    const raw = text ?? answerText.value
    if (action === 'answer' && !validateText(raw, '请写下回答，或选择不知道。')) return
    await submitTurn(episodeId.value, { question_id: question.question_id, action, text: action === 'answer' ? trimConsultationText(raw) : '' }, raw)
  }
  function editReplacement() {
    if (pending.value) return
    const complaint = detail.value?.episode.complaint_text ?? lastRequest?.complaint
    if (!complaint) return
    if (!editingReplacement.value) replacementDraft.value = complaint
    editingReplacement.value = true
    error.value = ''
  }
  function cancelReplacement() { editingReplacement.value = false; replacementDraft.value = ''; error.value = '' }
  function sendReplacement() {
    if (!editingReplacement.value || pending.value || !validateText(replacementDraft.value, '请填写完整的新主诉。') || !requireProfile()) return
    createConversation(replacementDraft.value)
  }
  async function retry() {
    if (pending.value || editingReplacement.value) return
    const id = episodeId.value
    if (id && (failed.value || detail.value?.episode.status === 'generating')) {
      await runStream((onEvent) => retryEpisodeStream(id, onEvent))
    } else if (!id && lastRequest) {
      await sendOriginalComplaint()
    }
  }
  function startFollowUp(reminder: ReminderItem) {
    newConversation(); followUpReminder.value = reminder
    addMessage('assistant', reminder.body || reminder.title)
  }
  async function submitFollowUp() {
    const reminder = followUpReminder.value
    if (!reminder || pending.value || reminder.status !== 'pending') return
    if (Object.values(followUpAnswers.value).some((value) => !value)) { error.value = '请先回答三项随访问题。'; return }
    const run = ++generation
    pending.value = true; error.value = ''
    try {
      const response = await respondReminder(reminder.id, { action: 'answer', answers: { ...followUpAnswers.value }, note: followUpNote.value })
      if (run !== generation) return
      followUpResponse.value = response; followUpReminder.value = { ...reminder, status: response.status }
      if (followUpNote.value.trim()) addMessage('user', followUpNote.value.trim())
      draft.value = ''
    } catch (cause) { if (run === generation) error.value = message(cause) }
    finally { if (run === generation) pending.value = false }
  }
  // 未登录→登录不清草稿：刚写的内容不能因登录动作丢失；切换账号或退出仍整页重置
  watch(() => auth.user?.id, (_, previous) => {
    if (previous !== null && previous !== undefined) reset()
    if (auth.isLoggedIn) void initialize()
  })
  // 输入提示跟着输入走：开始改字就撤掉，不会一直挂到下次发送；别的错误（含可重试的失败）不动
  function clearInputNotice() { if (inputNotice && error.value === inputNotice) { error.value = ''; inputNotice = '' } }
  watch(draft, clearInputNotice)
  watch(answerText, clearInputNotice)
  return { auth, screen, activeTab, draft, messages, pending, error, stage, patientProfile, detail, result, resultHistory, resultForRevision, resultMarks, episodeId,
    pendingQuestion, answerText, safety, narrative, notice, noConclusionText, announcement, streamActive, failed, waitingForDetail, canRetryCreate, recentFailedTurn, editingReplacement, replacementDraft, saved, reminderCreated, profile, activeConversation, recentConversations, history, historyTotal, historyPage,
    accountOpen, initialized, readyToSend, selectedPlanTab, closeAccount,
    followUpReminder, followUpAnswers, followUpNote, followUpResponse, startFollowUp, submitFollowUp,
    carryCases, carryCasesAvailable, caseReceipt, toggleCarryCases,
    initialize, loadHistory, openWorkspace, newConversation, openConversation, sendMessage, submitAnswer, retry, checkConversation, editReplacement, cancelReplacement, sendReplacement, reset }
})
