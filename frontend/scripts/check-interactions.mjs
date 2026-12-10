import assert from 'node:assert/strict'
import { readFileSync, existsSync, readdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import vm from 'node:vm'

const require = createRequire(import.meta.url)
const ts = require('typescript'), vue = require('vue'), pinia = require('pinia')
const { parse, compileScript } = require('vue/compiler-sfc')
const src = new URL('../src/', import.meta.url)
function platform(source, target) {
  const flags = [true]
  return source.split('\n').filter((line) => {
    const match = line.match(/(?:\/\/|<!--)\s*#(ifdef|ifndef)\s+(\S+)/)
    if (match) { flags.push(flags[flags.length - 1] && (match[2] === target ? match[1] === 'ifdef' : match[1] === 'ifndef')); return false }
    if (/#endif/.test(line)) { flags.pop(); return false }
    return flags[flags.length - 1]
  }).join('\n')
}
function h5(source) { return platform(source, 'H5') }
// MP 预处理会整段丢掉 #ifdef H5：按同一行级规则过滤源码，确认入口不残留。
function mp(source) { return platform(source, 'MP-WEIXIN') }
function loader(overrides = {}, globals = {}) {
  const cache = new Map()
  function load(name) {
    if (Object.hasOwn(overrides, name)) return overrides[name]
    if (name === 'vue') return vue
    if (name === 'pinia') return pinia
    if (!name.startsWith('@/')) return require(name)
    if (name.endsWith('.json')) return { default: JSON.parse(readFileSync(new URL(name.slice(2), src), 'utf8')) }
    if (name.endsWith('.vue') && !['QWorkspace', 'QLiveArchive', 'QArchiveCases', 'QCasePrefill', 'QLivePlans', 'QDailyReport', 'QAccountPanel', 'QCityPicker', 'QEpisodeReview', 'QConsultationFlow', 'QResultCard', 'QSystemEvaluation'].some((component) => name === `@/components/${component}.vue`)) return {}
    if (cache.has(name)) return cache.get(name)
    let url = new URL(name.slice(2) + (name.endsWith('.vue') ? '' : '.ts'), src)
    if (!existsSync(url)) url = new URL(name.slice(2) + '/index.ts', src)
    let source = readFileSync(url, 'utf8')
    if (name.endsWith('.vue')) source = compileScript(parse(source).descriptor, { id: 'live-interaction-test' }).content
    const result = {}
    cache.set(name, result)
    const compiled = ts.transpileModule(h5(source), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText
    vm.runInNewContext(compiled, { exports: result, require: load, console, Date, Error, setTimeout, clearTimeout, ArrayBuffer, Uint8Array, URLSearchParams, ...globals })
    return result
  }
  return load
}

function compileComponent(name, overrides = {}) {
  const descriptor = parse(readFileSync(new URL(`components/${name}.vue`, src), 'utf8')).descriptor
  const script = compileScript(descriptor, { id: 'live-render-test', inlineTemplate: true, templateOptions: { compilerOptions: { isCustomElement: (tag) => /^[a-z]/.test(tag) } } }).content
  const compiled = ts.transpileModule(h5(script), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText
  const result = {}
  vm.runInNewContext(compiled, { exports: result, require: loader({ '@/components/QIcon.vue': { default: { render: () => null } }, ...overrides }), Date })
  return result.default
}
async function renderComponent(name, props = {}, overrides = {}) {
  const app = vue.createSSRApp(compileComponent(name, overrides), props)
  for (const tag of ['picker', 'checkbox', 'checkbox-group', 'scroll-view']) app.component(tag, { setup: (_, { slots }) => () => vue.h(tag, slots.default?.()) })
  return require('@vue/server-renderer').renderToString(app)
}

// Synthetic transport fixtures are used only here, never in the running app.
const stored = new Map()
let network
const baseUni = {
  getStorageSync: (key) => stored.get(key) || '',
  setStorageSync: (key, value) => stored.set(key, JSON.parse(JSON.stringify(value))),
  removeStorageSync: (key) => stored.delete(key),
  request: (options) => { queueMicrotask(() => network(options)); return { abort() {} } },
}
const loadRequest = loader({}, { uni: baseUni })
const sessions = loadRequest('@/auth/session'), api = loadRequest('@/request')
const tokens = { access_token: 'SYNTHETIC-OLD', refresh_token: 'SYNTHETIC-REFRESH', token_type: 'Bearer', access_expires_at: '2099-01-01 00:00:00', refresh_expires_at: '2099-02-01 00:00:00' }
sessions.writeSession({ user: { id: 1, phone: '10000000000', is_demo: false, created_at: '2026-11-22 00:00:00' }, tokens, profileComplete: true })
let refreshes = 0
network = (options) => {
  if (options.url === '/api/auth/refresh') { refreshes += 1; options.success({ statusCode: 200, data: { code: 0, data: { tokens: { ...tokens, access_token: 'SYNTHETIC-NEW' } } } }); return }
  assert.equal(options.url, '/api/profile')
  options.success(options.header.Authorization.endsWith('OLD')
    ? { statusCode: 401, data: { code: 1004, message: 'expired' } }
    : { statusCode: 200, data: { code: 0, data: { profile: null } } })
}
await Promise.all([api.request('/profile', { auth: true }), api.request('/profile', { auth: true })])
assert.equal(refreshes, 1, 'Concurrent failures must share a single token rotation')
assert.equal(sessions.getAccessToken(), 'SYNTHETIC-NEW')
let finishOldRefresh
const caseAttempts = []
network = (options) => {
  if (options.url === '/api/auth/refresh') { finishOldRefresh = () => options.success({ statusCode: 200, data: { code: 0, data: { tokens: { ...tokens, access_token: 'SYNTHETIC-LATE-OLD' } } } }); return }
  assert.equal(options.url, '/api/archive/cases')
  assert.equal(options.method, 'POST')
  caseAttempts.push(options.header.Authorization)
  options.success({ statusCode: 401, data: { code: 1004, message: 'expired' } })
}
const oldAccountRequest = loadRequest('@/api/archive').saveCase({ chief_complaint: 'SYNTHETIC OLD CASE' })
for (let i = 0; i < 4; i += 1) await Promise.resolve()
sessions.writeSession({ user: { id: 2, phone: '10000000001', is_demo: false, created_at: '2026-11-22 00:00:00' }, tokens: { ...tokens, access_token: 'SYNTHETIC-ACCOUNT-B', refresh_token: 'SYNTHETIC-B-REFRESH' }, profileComplete: true })
finishOldRefresh()
await assert.rejects(oldAccountRequest)
assert.deepEqual(caseAttempts, ['Bearer SYNTHETIC-NEW'], 'A case write must never be retried with the new account token')
assert.equal(sessions.getAccessToken(), 'SYNTHETIC-ACCOUNT-B', 'An old refresh must not overwrite or clear the new account')
network = (options) => options.fail({ errMsg: 'network failed' })
await assert.rejects(api.request('/profile', { auth: true }), (cause) => cause.code === -1)
let expired = false
api.setAuthExpiredHandler(() => { expired = true })
network = (options) => options.success({ statusCode: 401, data: { code: 1004, message: 'expired' } })
await assert.rejects(api.request('/profile', { auth: true }))
assert.equal(expired, true)
assert.equal(sessions.readSession(), null)
let callsWithoutToken = 0
network = () => { callsWithoutToken += 1 }
await assert.rejects(api.request('/profile', { auth: true }), /请先登录/)
assert.equal(callsWithoutToken, 0)

const filterCalls = []
const filteredApi = loader({ '@/request': { request: async (path, options) => { filterCalls.push({ path, options }); return {} } } })
await filteredApi('@/api/episodes').listEpisodes('ready,saved', 2, 'clinic')
await filteredApi('@/api/health').listVitals(3, 'bp')
await filteredApi('@/api/medications').getMedications('long_term', 'stopped')
await filteredApi('@/api/archive').getArchiveTrend(30, 50)
await filteredApi('@/api/medications').updateMedication(8, { status: 'active' })
assert.deepEqual(filterCalls.map((item) => item.path), ['/episodes?page=2&size=20&status=ready%2Csaved&triage=clinic', '/vitals?page=3&size=20&kind=bp', '/medications?kind=long_term&status=stopped', '/archive/trend?days=30&limit=50', '/medications/8'])
assert.equal(filterCalls[4].options.data.status, 'active')

const parseModule = loadRequest('@/request/sseParser')
const events = []
const parser = parseModule.createSseParser((event) => events.push(event))
const decode = parseModule.createUtf8Decoder()
const text = 'id: 1\r\nevent: stage\r\ndata: {"text":"合成中文🗣️"}\r\n\r\nevent: done\r\ndata: {"episode_id":71}\r\n\r\n'
for (const byte of new TextEncoder().encode(text)) parser.push(decode(new Uint8Array([byte])))
parser.finish()
assert.equal(events.length, 2)
assert.equal(events[0].data.text, '合成中文🗣️')
assert.equal(events[1].data.episode_id, 71)
assert.throws(() => parseModule.createSseParser(() => {}).push('event: done\ndata: invalid\n\n'), /格式/)
// 契约 #8：自然读完的流不再 abort（无条件 abort 会让正常关闭在 DevTools 里变成 net::ERR_ABORTED），超时与问题早退仍 abort
const sseSource = readFileSync(new URL('request/sse.ts', src), 'utf8')
assert.match(sseSource, /if \(done\) \{ ended = true;/, 'A naturally finished read marks the stream as server-ended')
assert.match(sseSource, /if \(!ended\) controller\.abort\(\)/, 'Only a stream that did not read to the end gets aborted')
assert.match(sseSource, /finish\(undefined, true\)/, 'The mini program branch does not abort a response that completed on its own')
const profile = { name: 'SYNTHETIC USER', birth_date: '2000-01-01', sex: 'undisclosed', city_code: null, age_years: 26, required_missing: [], conditions: null, allergies: null }
// 契约 #7：详情带回问诊轮次（turns），重开历史据此按顺序重放对话
const clarifyTurn = { kind: 'clarify', question: 'SYNTHETIC QUESTION', action: 'unknown', text: '' }
const supplementTurn = { kind: 'supplement', question: null, action: 'answer', text: 'SYNTHETIC SUPPLEMENT' }
const detail = { episode: { id: 71, status: 'clarifying', created_at: '2026-11-22 10:00:00', complaint_text: 'SYNTHETIC UI TEST', saved_at: null, expires_at: '2026-11-23 10:00:00', revision: 0 }, clarify: { asked_count: 1, limit: 10, skipped: false, pending: { question_id: 'q1', purpose: 'duration', text: 'SYNTHETIC QUESTION', can_skip: true } }, result: { triage: 'clinic', triage_label: '门诊', urgency_note: 'SYNTHETIC ONLY', department_primary: 'SYNTHETIC', department_secondary: null, conditions: [], prep: { bring: [], describe: [], go_now: [] }, disclaimer: 'SYNTHETIC ONLY' }, reminder_created: true, turns: [] }
const clone = (value) => JSON.parse(JSON.stringify(value))
const settle = async () => { for (let i = 0; i < 16; i += 1) { await Promise.resolve(); await vue.nextTick() } }
// 与后端 compose.NO_CONCLUSION_NOTICE 逐字一致的合成载荷（两处合成响应共用）
const noConclusionNotice = '这次没能核验出有依据的结论，不提供分诊档位与就诊科室。可以补充更多细节（哪里不舒服、什么时候开始、有没有伴随表现）再发起一次；症状明显加重时请直接前往医院就诊。'
// 删空不出档（约束四）：已存档、无 result；详情下发删空文案与 reminder_created（后端 N1b）
const noConclusionDetail = { ...clone(detail), result: null, clarify: null, no_conclusion_notice: noConclusionNotice, reminder_created: true, turns: [clarifyTurn], gate: { citations_verified: 0, citations_dropped: 1, degraded: false, no_conclusion: true }, episode: { ...clone(detail).episode, status: 'saved', saved_at: '2026-11-22 10:00:00' } }
function setup(route = 'pages/index/index', options = {}) {
  const noConclusion = Boolean(options.noConclusion)
  const narrativeText = typeof options.narrative === 'string' ? options.narrative : null
  const auth = vue.reactive({ user: { id: 1 }, isLoggedIn: true, ensureFreshSession: async () => true })
  let failCreate = false, detailResolver, delayedDetail = false
  const creations = [], routes = [], flights = [], answers = [], retries = []
  // 病例开关可见性来自 /meta/privacy 的 carry_cases：默认可用，可切成关闭或请求失败
  const privacyMetaCalls = []
  const getPrivacyMeta = options.privacyMetaFails
    ? async () => { privacyMetaCalls.push(1); throw new Error('SYNTHETIC META FAILURE') }
    : async () => { privacyMetaCalls.push(1); return { current_version: '2026-11-01', policy_url: '', sensitive_policy_url: '', carry_cases: options.carryCases !== false } }
  // 慢流夹具：建流停在原地，由用例手动发迟到事件再放行
  let slowEvent, releaseSlow
  // 详情队列：复现「流断了但终态还没落库」的连续拉取；最后一个值会一直重复
  let detailQueue = Array.isArray(options.detailQueue) ? options.detailQueue.map(clone) : null
  // 未入账夹具：提交被发出但详情里没有这一轮（后端没写进去）
  let dropTurn = Boolean(options.dropTurn)
  let currentProfile = clone(profile)
  function nextDetail() { return detailQueue?.length ? (detailQueue.length > 1 ? detailQueue.shift() : detailQueue[0]) : currentDetail }
  let page = { route, options: {} }
  // 没听懂态只出现一次：重发后的第二次建流走正常单问分支，验证 retry 换了新 episode
  let notUnderstoodOnce = Boolean(options.notUnderstood)
  // 失败问诊夹具：终态 failed，detail 里没有结论，重开应给失败卡与两个动作
  // 补充失败夹具（PR-C 修订失败）：result 保持上一版，gate.supplement_failed + 详情文案补回通知卡
  const supplementFailed = Boolean(options.supplementFailed)
  const supplementFailedNotice = 'SYNTHETIC SUPPLEMENT FAILED COPY'
  // 修订成功（契约 #5）：notice result_updated 是瞬态的，详情里没有对应字段可还原
  const resultUpdated = Boolean(options.resultUpdated)
  const resultUpdatedNotice = 'SYNTHETIC RESULT UPDATED COPY'
  // N4 夹具形状来自 docs/api.md 5.11 / 5.6：叙述段先于表单段下发，详情的 result.narrative 键存在才有叙述
  let currentDetail = noConclusion ? noConclusionDetail : narrativeText
    ? { ...clone(detail), clarify: null, turns: [clarifyTurn, supplementTurn], episode: { ...clone(detail).episode, status: 'saved', saved_at: '2026-11-22 10:00:00', revision: 1 }, result: { ...clone(detail).result, narrative: narrativeText } }
    : options.supplementFailed
    ? { ...clone(detail), clarify: null, turns: [clarifyTurn], episode: { ...clone(detail).episode, status: 'saved', saved_at: '2026-11-22 10:00:00', revision: 1 }, result: clone(detail).result, gate: { supplement_failed: true, degraded: false }, supplement_failed_notice: supplementFailedNotice }
    : resultUpdated
    ? { ...clone(detail), clarify: null, turns: [clarifyTurn], episode: { ...clone(detail).episode, status: 'saved', saved_at: '2026-11-22 10:00:00', revision: 1 }, result: clone(detail).result }
    : options.failedEpisode
    ? { ...clone(detail), clarify: null, result: null, turns: [clarifyTurn, { kind: 'clarify', question: 'SYNTHETIC QUESTION', action: 'answer', text: 'SYNTHETIC FAILED TURN' }], episode: { ...clone(detail).episode, status: 'failed' } }
    : options.notUnderstood
    ? { ...clone(detail), clarify: null, result: null, gate: { not_understood: true, degraded: false } }
    : detail
  const episodes = {
    listEpisodes: async () => ({ records: [], total: 0, page: 1, size: 20 }),
    createEpisodeStream: async (complaint, event, city, key, caseIds) => {
      creations.push({ complaint, key, ...(caseIds ? { caseIds } : {}) })
      // 服务端在建流前回了 404（资源不存在）
      if (options.missingResource && caseIds === undefined) throw Object.assign(new Error('SYNTHETIC RESOURCE MISSING'), { code: 404 })
      // 后端把这次提交的主诉记进详情，重新描述据此取原文
      currentDetail = { ...currentDetail, episode: { ...currentDetail.episode, complaint_text: complaint } }
      if (detailQueue) detailQueue = detailQueue.map((item) => ({ ...item, episode: { ...item.episode, complaint_text: complaint } }))
      if (failCreate) throw new Error('SYNTHETIC transport failure')
      if (options.slowCreate) {
        slowEvent = event
        event({ event: 'stage', data: { episode_id: 71, text: 'SYNTHETIC stage' } })
        await new Promise((resolve) => { releaseSlow = resolve })
        return
      }
      if (notUnderstoodOnce) {
        notUnderstoodOnce = false
        event({ event: 'stage', data: { episode_id: 71, text: 'SYNTHETIC stage' } })
        event({ event: 'notice', data: { episode_id: 71, kind: 'not_understood', text: 'SYNTHETIC NOT UNDERSTOOD COPY' } })
        event({ event: 'done', data: { episode_id: 71, triage: null, conditions_count: 0, gate: { not_understood: true, degraded: false } } })
        return
      }
      if (noConclusion) {
        event({ event: 'stage', data: { episode_id: 71, text: 'SYNTHETIC stage' } })
        event({ event: 'notice', data: { episode_id: 71, kind: 'no_conclusion', text: noConclusionNotice } })
        event({ event: 'done', data: { episode_id: 71, triage: null, conditions_count: 0, gate: { citations_dropped: 1, no_conclusion: true, degraded: false } } })
        return
      }
      if (narrativeText) {
        event({ event: 'stage', data: { episode_id: 71, text: 'SYNTHETIC stage' } })
        event({ event: 'result_section', data: { episode_id: 71, section: 'narrative', payload: narrativeText } })
        event({ event: 'result_section', data: { episode_id: 71, section: 'triage', payload: { triage: 'clinic', triage_label: '门诊', urgency_note: 'SYNTHETIC ONLY' } } })
        event({ event: 'done', data: { episode_id: 71, triage: 'clinic', conditions_count: 0, gate: { citations_dropped: 0, degraded: false } } })
        return
      }
      event({ event: 'stage', data: { episode_id: 71, text: 'SYNTHETIC stage' } })
      event({ event: 'question', data: { episode_id: 71, question_id: 'q1', purpose: 'duration', text: 'SYNTHETIC QUESTION', can_skip: true } })
    },
    getEpisode: () => delayedDetail ? new Promise((resolve) => { detailResolver = resolve }) : Promise.resolve(clone(nextDetail())),
    clarifyEpisodeStream: async (id, answer, event) => {
      answers.push({ id, answer })
      // 后端把入账的轮次写进详情：未入账的提交不会出现在 turns 里
      const recordTurn = (turn) => { currentDetail = { ...currentDetail, turns: [...(currentDetail.turns ?? []), turn] } }
      if (resultUpdated) {
        // 修订成功：后端发 notice result_updated，done 载荷带 revision
        event({ event: 'notice', data: { episode_id: id, kind: 'result_updated', text: resultUpdatedNotice, revision: 1 } })
        event({ event: 'done', data: { episode_id: id, triage: 'clinic', conditions_count: 0, revision: 1, gate: { degraded: false } } })
        return
      }
      if (supplementFailed) {
        // 补充流：平台这轮没给出新结论，后端发 supplement_failed 通知，result 保持上一版
        event({ event: 'notice', data: { episode_id: id, kind: 'supplement_failed', text: supplementFailedNotice } })
        event({ event: 'done', data: { episode_id: id, triage: 'clinic', conditions_count: 0, gate: { supplement_failed: true, degraded: false } } })
        return
      }
      if (narrativeText) {
        // 修订流：平台这一轮没有给出叙述，事件里没有 narrative 段
        event({ event: 'result_section', data: { episode_id: id, section: 'triage', payload: { triage: 'clinic', triage_label: '门诊', urgency_note: 'SYNTHETIC ONLY' } } })
        event({ event: 'done', data: { episode_id: id, triage: 'clinic', conditions_count: 0, gate: { degraded: false } } })
        return
      }
      if (!dropTurn) recordTurn({ kind: answer.question_id === null ? 'supplement' : 'clarify', question: answer.question_id === null ? null : 'SYNTHETIC QUESTION', action: answer.action, text: answer.text })
      event({ event: 'question', data: { episode_id: id, question_id: 'q2', purpose: 'duration', text: 'SYNTHETIC NEXT', can_skip: true } })
    }, retryEpisodeStream: async (id) => { retries.push({ id }) },
  }
  const uni = {
    ...baseUni,
    redirectTo(options) { routes.push(options.url); const [route, query] = options.url.slice(1).split('?'); page = { route, options: Object.fromEntries(new URLSearchParams(query)) }; options.complete?.() },
    createSelectorQuery() { let selector; return { select(value) { selector = value; return this }, boundingClientRect(callback) { callback(selector.startsWith('#bubble-') ? { left: 640, top: 90, width: 180, height: 60 } : { left: 400, top: 350, width: 500, height: 120 }); return this }, exec() {} } },
  }
  const modules = loader({
    '@/stores/auth': { useAuthStore: () => auth },
    '@/api/episodes': episodes,
    '@/api/profile': { getProfile: async () => ({ profile: clone(currentProfile) }) },
    '@/api/meta': { getPrivacyMeta },
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
  }, { uni, getCurrentPages: () => [page], document: { activeElement: null, querySelector: () => null, querySelectorAll: () => [] }, HTMLElement: class {} })
  pinia.setActivePinia(pinia.createPinia())
  const scope = vue.effectScope()
  const store = scope.run(() => modules('@/stores/liveWorkspace').useLiveWorkspaceStore())
  if (route !== 'pages/index/index') store.openWorkspace('chat')
  const component = scope.run(() => modules('@/components/QWorkspace.vue').default.setup({}, { expose() {} }))
  component.messageTransition.value = { play: (...args) => flights.push(args) }
  return { auth, store, component, creations, answers, retries, routes, flights, privacyMetaCalls, stop: () => scope.stop(), setFail: (value) => { failCreate = value }, setProfile: (value) => { currentProfile = value }, emitLate: (event) => slowEvent?.(event), releaseSlow: () => releaseSlow?.(), keepTurn: () => { dropTurn = false }, delay: () => { delayedDetail = true }, resolve: () => detailResolver?.(clone(detail)), dropNarrative: () => { const revised = clone(currentDetail); delete revised.result.narrative; currentDetail = revised }, clearSupplement: () => { const revised = clone(currentDetail); delete revised.gate; delete revised.supplement_failed_notice; currentDetail = revised } }
}
for (const route of ['pages/index/index', 'pages/chat/index']) {
  const app = setup(route)
  await app.store.initialize()
  assert.equal(app.store.screen, route === 'pages/index/index' ? 'landing' : 'workspace')
  app.store.draft = 'SYNTHETIC UI TEST'
  await app.component.handleSend()
  assert.equal(app.store.messages[0].content, 'SYNTHETIC UI TEST')
  assert.equal(app.flights.length, 1)
  assert.equal(app.routes.length, 0, 'Navigation must wait for the message flight')
  await app.component.handleSend()
  assert.equal(app.creations.length, 1, 'A repeated click must not send another request')
  app.component.finishTransfer()
  await settle()
  assert.match(app.routes[0], /^\/pages\/chat\/index\?conversation_id=71/)
  assert.equal(app.store.result.triage, 'clinic')
  assert.equal(app.store.messages.length, 1, 'No canned assistant messages may appear')
  // 单问协议（issue #23）：一次一问，答案按动作原样提交
  assert.equal(app.store.pendingQuestion?.question_id, 'q1', 'A single question must be pending after creation')
  await app.store.submitAnswer('unknown')
  assert.equal(app.store.messages.at(-1).content, '我不清楚')
  assert.equal(app.answers.at(-1).answer.action, 'unknown')
  assert.equal(JSON.stringify(app.answers.at(-1).answer), '{"question_id":"q1","action":"unknown","text":""}', 'The unknown action passes through verbatim')
  // 生成完成即自动归档（issue #24）：详情带 saved_at，没有任何保存请求要发
  app.store.detail.episode.saved_at = '2026-11-22 10:00:00'
  assert.equal(app.store.saved, true, 'A completed consult must read as archived')
  // 保存行按后端事实说话：reminder_created 为真才提提醒（api.md 5.7）
  assert.equal(app.component.savedLine.value, '问诊完成，已保存至健康档案。', 'The footer only confirms archival; reminders have their own receipt')
  app.store.detail.reminder_created = false
  assert.equal(app.component.savedLine.value, '问诊完成，已保存至健康档案。', 'Without reminder_created the saved line must stay short')
  app.store.detail.reminder_created = true
  // 结果后补充（修订）：问题答完（无挂起）时，sendMessage 沿用同一问诊
  app.store.pendingQuestion = null
  app.store.draft = '补充：还有点咳嗽'
  await app.store.sendMessage()
  await settle()
  assert.equal(JSON.stringify(app.answers.at(-1).answer), '{"question_id":null,"action":"answer","text":"补充：还有点咳嗽"}', 'Post-result input supplements the same episode')
  app.component.goHome()
  await settle()
  assert.equal(app.store.screen, 'landing', 'Returning home must restore the separate landing page')
  assert.equal(app.routes.at(-1), '/pages/index/index')
  assert.equal(app.store.messages[0].content, 'SYNTHETIC UI TEST', 'Returning home must preserve the active consultation')
  app.stop()
}

const archiveAuth = vue.reactive({ user: { id: 8 }, isLoggedIn: true })
const archiveWorkspace = vue.reactive({ auth: archiveAuth, activeTab: 'archive', history: [{ id: 900 }], historyTotal: 1 })
const archiveCalls = [], statusChanges = [], vitalWrites = []
let releasePage, deferPage = false
const archiveModules = loader({
  vue: { ...vue, onMounted() {} },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => archiveWorkspace },
  '@/api/archive': { getArchiveOverview: async () => ({}), getArchiveTrend: async (...args) => { archiveCalls.push(['trend', ...args]); return {} } },
  '@/api/episodes': { listEpisodes: async (...args) => { archiveCalls.push(['episodes', ...args]); const result = { records: [{ id: args[1] }], total: 50 }; return deferPage ? new Promise((resolve) => { releasePage = () => resolve(result) }) : result } },
  '@/api/health': { listVitals: async (...args) => { archiveCalls.push(['vitals', ...args]); return { records: [], total: 50 } }, saveVital: async (...args) => { vitalWrites.push(args); return {} } },
  '@/api/medications': { getMedications: async (...args) => { archiveCalls.push(['medications', ...args]); return { records: [] } }, updateMedication: async (...args) => statusChanges.push(args) },
}, { uni: { showModal(options) { options.success({ confirm: true }) }, showToast() {} } })
const archiveScope = vue.effectScope()
const archive = archiveScope.run(() => archiveModules('@/components/QLiveArchive.vue').default.setup({}, { expose() {} }))
archive.episodeStatusIndex.value = 4; archive.triageIndex.value = 2; archive.vitalFilterIndex.value = 1
archive.medicationKindIndex.value = 1; archive.medicationStatusIndex.value = 2; archive.trendDayIndex.value = 1; archive.trendLimitIndex.value = 2
await archive.load()
assert.deepEqual(archiveCalls.slice(-4).map((item) => Array.from(item)), [['episodes', 'saved', 1, 'clinic'], ['vitals', 1, 'bp'], ['medications', 'long_term', 'stopped'], ['trend', 30, 50]])
await archive.moreEpisodes()
assert.deepEqual(archiveCalls.at(-1), ['episodes', 'saved', 2, 'clinic'])
assert.equal(archive.episodes.value.length, 2)
assert.equal(archiveWorkspace.history[0].id, 900, 'Archive filters must not replace sidebar history')
await archive.moreVitals()
assert.deepEqual(archiveCalls.at(-1), ['vitals', 2, 'bp'])
archive.restoreMedication({ id: 8, status: 'stopped' })
await settle()
assert.equal(statusChanges[0][0], 8)
assert.equal(statusChanges[0][1].status, 'active')
// 体温/血氧：留空即不记录，只发填了的类型
archive.newVital()
archive.vital.temperature_c = '37.2'
archive.submitVital()
await settle()
assert.deepEqual(vitalWrites.map((write) => write[0].kind), ['temp'], 'Only the filled temperature is written')
assert.equal(vitalWrites[0][0].temperature_c, 37.2)
assert.ok(!('spo2' in vitalWrites[0][0]), 'A blank spo2 stays out of the request body')
assert.equal(archive.vital.temperature_c, '', 'A saved vital clears its input')
assert.equal(archive.vitalOpen.value, false)
vitalWrites.length = 0
archive.newVital()
archive.vital.weight_kg = '66'
archive.submitVital()
await settle()
assert.deepEqual(vitalWrites.map((write) => write[0].kind), ['weight'], 'Empty temperature and spo2 add no record')
vitalWrites.length = 0
archive.newVital()
archive.submitVital()
await settle()
assert.equal(vitalWrites.length, 0, 'An all-blank form writes nothing')
assert.notEqual(archive.error.value, '', 'An all-blank form reports that a value is needed')
vitalWrites.length = 0
archive.newVital()
archive.vital.systolic = '128'
archive.submitVital()
await settle()
assert.equal(vitalWrites.length, 0, 'A lone systolic value is never written')
assert.notEqual(archive.error.value, '', 'A lone systolic value reports the missing pair')
vitalWrites.length = 0
archive.newVital()
archive.vital.systolic = '128'
archive.vital.diastolic = '82'
archive.vital.temperature_c = '38.1'
archive.submitVital()
await settle()
assert.deepEqual(vitalWrites.map((write) => write[0].kind), ['bp', 'temp'], 'Each filled vital kind is written once')
assert.ok(!('pulse' in vitalWrites[0][0]), 'An empty pulse is not sent')
// 范围前置校验：与后端 _VITAL_FIELDS 同一批阈值，报错是中文名 + 范围，且不会写请求
vitalWrites.length = 0
archive.newVital()
archive.vital.systolic = '300'
archive.vital.diastolic = '82'
archive.submitVital()
await settle()
assert.equal(vitalWrites.length, 0, 'An out-of-range systolic is never written')
assert.match(archive.error.value, /^收缩压须在 60 到 260 mmHg 之间/, 'The systolic range error names the vital in Chinese with its range')
archive.newVital()
archive.vital.systolic = '128'
archive.vital.diastolic = '82'
archive.vital.pulse = '-5'
archive.submitVital()
await settle()
assert.equal(vitalWrites.length, 0, 'An out-of-range pulse is never written')
assert.match(archive.error.value, /^脉搏须在 30 到 220 次\/分 之间/)
archive.newVital()
archive.vital.temperature_c = '999'
archive.submitVital()
await settle()
assert.equal(vitalWrites.length, 0, 'An out-of-range temperature is never written')
assert.match(archive.error.value, /^体温须在 34 到 43 ℃ 之间/)
assert.doesNotMatch(archive.error.value, /systolic|diastolic|pulse|temperature_c|spo2/, 'Range errors never expose column names')
assert.match(archive.vitalText({ kind: 'temp', temperature_c: 36.5 }), /36\.5 ℃/, 'A temperature row shows one decimal and the unit')
assert.match(archive.vitalText({ kind: 'spo2', spo2: 97 }), /97 %/, 'A spo2 row shows the unit')
const vitalSource = h5(readFileSync(new URL('components/QLiveArchive.vue', src), 'utf8'))
assert.match(vitalSource, /<label id="temperature_c-label" class="live-label" for="temperature_c">[^<]*℃[^<]*<\/label><input id="temperature_c"[^>]*type="digit" step="0\.1"/, 'Body temperature has a labelled one-decimal input')
assert.match(vitalSource, /<label id="spo2-label" class="live-label" for="spo2">[^<]*%[^<]*<\/label><input id="spo2"[^>]*type="number" step="1"/, 'Blood oxygen has a labelled whole-number input')
// H5 的 label 组件不保留 for，可访问名称靠脚本按 wrapper id 注入 aria-labelledby：两边 id 必须对得上
for (const fieldId of ['systolic', 'diastolic', 'pulse', 'vital-height', 'vital-weight', 'temperature_c', 'spo2', 'medicine-name', 'medicine-dosage', 'medicine-frequency']) {
  assert.match(vitalSource, new RegExp(`<label id="${fieldId}-label" class="live-label" for="${fieldId}">`), `Field ${fieldId} has a label carrying its own id`)
  assert.match(vitalSource, new RegExp(`<input id="${fieldId}" `), `Field ${fieldId} is the control the label points at`)
}
deferPage = true
const stalePage = archive.moreEpisodes()
archiveAuth.user = null; archiveAuth.isLoggedIn = false
await settle()
releasePage()
await stalePage
assert.equal(archive.episodes.value.length, 0, 'A page response after logout must not restore health records')
archiveScope.stop()

const caseAuth = vue.reactive({ user: { id: 31 }, isLoggedIn: true })
const caseWorkspace = vue.reactive({ auth: caseAuth, accountOpen: false })
const caseWrites = [], caseDeletes = [], casePrompts = []
let allowCaseLeave = false, failCaseSave = true, deferredCases = false, deferredSave = false
let deferredDeleteConfirm = false, deferredDelete = false
let releaseCases, releaseSave, releaseDeleteConfirm, releaseDelete
const caseRecord = (id, values = {}) => ({ id, visit_date: null, institution: null, department: null, chief_complaint: 'SYNTHETIC CASE', medical_history: null, examinations: null, original_diagnosis: null, original_management: null, created_at: '2026-12-06 12:00:00', updated_at: '2026-12-06 12:00:00', ...values })
const otherCase = caseRecord(73, { chief_complaint: 'SYNTHETIC OTHER CASE' })
let ownCases = []
const caseModules = loader({
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => caseWorkspace },
  '@/api/archive': {
    listCases: async (page) => {
      const records = caseAuth.user.id === 31 ? ownCases : [otherCase]
      const result = { records, total: records.length, page, size: 20 }
      return deferredCases ? new Promise((resolve) => { releaseCases = () => resolve(result) }) : result
    },
    saveCase: async (values, id) => {
      caseWrites.push({ values, id })
      if (failCaseSave) throw new Error('SYNTHETIC WRITE ERROR')
      const saved = caseRecord(id ?? 72, values)
      if (deferredSave) return new Promise((resolve) => { releaseSave = () => resolve(saved) })
      ownCases = [saved]
      return saved
    },
    deleteCase: async (id) => {
      const ownerId = caseAuth.user.id
      caseDeletes.push({ id, ownerId })
      if (deferredDelete) await new Promise((resolve) => { releaseDelete = resolve })
      if (ownerId === 31) ownCases = ownCases.filter((record) => record.id !== id)
    },
  },
}, { uni: { showModal: (options) => {
  casePrompts.push(options.confirmText)
  if (deferredDeleteConfirm && options.confirmText === '删除') {
    releaseDeleteConfirm = () => options.success({ confirm: true })
    return
  }
  options.success({ confirm: allowCaseLeave })
} } })
const caseScope = vue.effectScope()
const caseTab = caseScope.run(() => caseModules('@/components/QArchiveCases.vue').default.setup({}, { expose() {} }))
await settle()
// 病例详情只列有值项：只填主诉的病例不铺出六行空字段
assert.deepEqual(Array.from(caseTab.detailFields({ chief_complaint: 'SYNTHETIC COMPLAINT' }), (row) => row[0]), ['主诉'], 'A case with only a chief complaint renders one detail row')
assert.deepEqual(Array.from(caseTab.detailFields({ institution: 'SYNTHETIC HOSPITAL', chief_complaint: ' \u200b\u3000', medical_history: '   ' }), (row) => row[0]), ['医疗机构'], 'Blank and invisible fields stay out of the detail rows')
assert.equal(caseTab.detailFields({}).length, 0, 'A case with no detail values renders no rows')
caseTab.editCase()
assert.equal(caseTab.editor.value.values.visit_date, '', 'Unknown visit date is not filled with the current date')
caseTab.editor.value.values.institution = 'SYNTHETIC INSTITUTION'
for (const blank of ['\u200b', '\ufeff', ' \u3000\u001c\u0085\u200d\u2060']) {
  caseTab.editor.value.values.chief_complaint = blank
  await caseTab.submitCase()
  assert.equal(caseWrites.length, 0, 'Whitespace and format characters alone are not clinical content')
  assert.equal(caseTab.actionError.value, '请至少填写一项病历内容')
  assert.equal(caseTab.editor.value.values.chief_complaint, blank)
}
caseTab.editor.value.values.institution = ''
caseTab.editor.value.values.chief_complaint = '🧪'.repeat(5000)
assert.equal(caseTab.characterCount.value, 5000, 'Supplementary Unicode characters are counted once')
caseTab.editor.value.values.original_diagnosis = '字'
await caseTab.submitCase()
assert.equal(caseWrites.length, 0, '5001 characters are rejected without truncation')
caseTab.editor.value.values.original_diagnosis = ''
await caseTab.submitCase()
assert.equal(caseWrites[0].values.visit_date, null)
assert.equal(caseTab.actionError.value, 'SYNTHETIC WRITE ERROR')
assert.equal(caseTab.editor.value.values.chief_complaint, '🧪'.repeat(5000), 'Save failure retains the exact draft')
assert.equal(await caseTab.confirmLeave(), false)
assert.equal(caseTab.hasUnsaved(), true, 'Canceling the leave prompt retains edits')
allowCaseLeave = true
assert.equal(await caseTab.confirmLeave(), true)
assert.equal(caseTab.editor.value, undefined)
assert.equal(casePrompts.at(-1), '放弃')

failCaseSave = false
caseTab.editCase()
const caseTextWithFormat = '\u200bSYNTHETIC NEW CASE\ufeff 👩\u200d🔬'
caseTab.editor.value.values.chief_complaint = caseTextWithFormat
await caseTab.submitCase()
assert.equal(caseWrites.at(-1).values.chief_complaint, caseTextWithFormat)
assert.equal(caseTab.editor.value, undefined)
assert.equal(caseTab.detailId.value, 72)
caseTab.editCase(caseTab.records.value[0])
caseTab.editor.value.values.medical_history = 'SYNTHETIC EDIT'
await caseTab.submitCase()
assert.equal(caseWrites.at(-1).id, 72)
assert.equal(caseTab.records.value[0].medical_history, 'SYNTHETIC EDIT')
allowCaseLeave = false
await caseTab.removeCase(72)
assert.equal(casePrompts.at(-1), '删除')
assert.deepEqual(caseDeletes, [], 'Canceling the delete prompt must not delete the record')
allowCaseLeave = true
await caseTab.removeCase(72)
assert.deepEqual(caseDeletes, [{ id: 72, ownerId: 31 }])
assert.equal(caseTab.records.value.length, 0)

caseTab.editCase()
caseTab.editor.value.values.examinations = 'SYNTHETIC PRIVATE DRAFT'
deferredCases = true
const staleCases = caseTab.loadCases()
deferredSave = true
const staleCaseSave = caseTab.submitCase()
caseAuth.user = { id: 32 }
assert.equal(caseTab.editor.value, undefined, 'An account switch immediately clears the form')
assert.equal(caseTab.records.value.length, 0, 'An account switch immediately clears the list')
deferredCases = false
await settle()
caseTab.editCase(otherCase)
releaseCases()
releaseSave()
await Promise.all([staleCases, staleCaseSave])
assert.deepEqual(caseTab.records.value.map(({ id }) => id), [73], 'Late reads and writes must not restore the old account')
assert.equal(caseTab.editor.value.id, 73, 'A late write cannot close the new account editor')

ownCases = [caseRecord(74)]
caseAuth.user = { id: 31 }
await settle()
deferredDeleteConfirm = true
const staleDeleteConfirm = caseTab.removeCase(74)
assert.equal(casePrompts.at(-1), '删除')
caseAuth.user = { id: 32 }
await settle()
deferredDeleteConfirm = false
releaseDeleteConfirm()
await staleDeleteConfirm
assert.equal(caseDeletes.length, 1, 'Confirming after an account switch must not start the old deletion')
assert.deepEqual(caseTab.records.value.map(({ id }) => id), [73])

caseAuth.user = { id: 31 }
await settle()
deferredDelete = true
const staleDelete = caseTab.removeCase(74)
await settle()
assert.deepEqual(caseDeletes.at(-1), { id: 74, ownerId: 31 }, 'Deletion already started with the old owner')
caseAuth.user = { id: 32 }
await settle()
caseTab.detailId.value = 73
const newOwnerRecords = caseTab.records.value
releaseDelete()
await staleDelete
assert.equal(caseDeletes.length, 2, 'An old deletion must not be sent again after switching owners')
assert.equal(caseTab.records.value, newOwnerRecords, 'A late deletion must not modify or reload the new account list')
assert.equal(caseTab.total.value, 1)
assert.equal(caseTab.detailId.value, 73)

// —— 病例结构化预填：只填空字段、5001 码点拦截、6001 文案、迟到响应丢弃 ——
const caseSource = readFileSync(new URL('components/QArchiveCases.vue', src), 'utf8')
assert.doesNotMatch(caseSource, /'未填写'/, 'An empty case field renders nothing instead of a placeholder')
assert.match(h5(caseSource), /<QCasePrefill @filled="applyPrefill" \/>/, 'H5 编辑表单带预填入口')
assert.doesNotMatch(mp(caseSource), /QCasePrefill/, 'MP 构建里没有预填面板')
const prefillCalls = []
let prefillFailure, deferPrefill, releasePrefill
let chosenFiles = []
const prefillResult = () => ({
  schema_version: 'clear-complaint.record-prefill.workflow.v1',
  workflow_version: '2026-12-06.record-prefill.4',
  status: 'prefill_ready',
  fields: {
    visit_date: { value: '2026-12-01', quotes: ['2026-12-01'] },
    institution: { value: 'SYNTHETIC HOSPITAL', quotes: ['SYNTHETIC HOSPITAL'] },
    department: { value: null, quotes: [] },
    chief_complaint: { value: 'SYNTHETIC COMPLAINT', quotes: ['SYNTHETIC COMPLAINT'] },
    medical_history: { value: 'SYNTHETIC HISTORY', quotes: ['SYNTHETIC HISTORY'] },
    examinations: { value: null, quotes: [] },
    original_diagnosis: { value: null, quotes: [] },
    original_management: { value: null, quotes: [] },
  },
  dropped_fields: ['examinations'],
  backend_validation_required: true,
  persisted: false,
})
const prefillModules = loader({
  '@/api/archive': {
    generateCasePrefill: async (recordText) => {
      prefillCalls.push(recordText)
      if (deferPrefill) return new Promise((resolve) => { releasePrefill = () => resolve(prefillResult()) })
      if (prefillFailure) throw prefillFailure
      return prefillResult()
    },
  },
  // 同一个 ApiError 类，面板的 error instanceof ApiError 判定才有效
  '@/request': api,
}, {
  uni: { chooseFile: (options) => options.success({ tempFiles: chosenFiles, tempFilePaths: [] }) },
  File,
  TextDecoder,
})
const prefillScope = vue.effectScope()
const prefillEmitted = []
const prefill = prefillScope.run(() => prefillModules('@/components/QCasePrefill.vue').default.setup({}, { expose() {}, emit: (event, payload) => prefillEmitted.push({ event, payload }) }))

// 契约一：值非空且表单该项为空才写入，已有内容一律跳过，来源只挂本次填入的项
caseTab.editCase()
caseTab.editor.value.values.chief_complaint = 'SYNTHETIC MANUAL COMPLAINT'
caseTab.applyPrefill(prefillResult())
assert.equal(caseTab.editor.value.values.chief_complaint, 'SYNTHETIC MANUAL COMPLAINT', '预填不覆盖手填内容')
assert.equal(caseTab.editor.value.values.institution, 'SYNTHETIC HOSPITAL', '空字段被填入')
assert.equal(caseTab.editor.value.values.visit_date, '2026-12-01', '空就诊日期被填入')
assert.equal(caseTab.editor.value.values.department, '', 'value 为 null 的字段保持为空')
assert.deepEqual(Object.keys(caseTab.prefillQuotes.value).sort(), ['institution', 'medical_history', 'visit_date'], '只有本次填入的字段挂来源')
assert.deepEqual([...caseTab.prefillQuotes.value.institution], ['SYNTHETIC HOSPITAL'])
assert.equal(caseTab.prefillNotice.value, '已填入 3 项，1 项未通过校验')
assert.equal(caseTab.quotesText('medical_history'), 'SYNTHETIC HISTORY')
assert.equal(caseTab.quoteField.value, undefined, '默认不展开原文')
caseTab.toggleQuotes('institution')
assert.equal(caseTab.quoteField.value, 'institution')
caseTab.toggleQuotes('institution')
assert.equal(caseTab.quoteField.value, undefined, '再点一次收起')

// 契约二：5001 码点在面板里被拦住，一次请求都不发
prefill.open.value = true
prefill.recordText.value = `\ufeff${'🧪'.repeat(5000)}`
assert.equal(prefill.codePoints.value, 5000, '开头 BOM 不计入，代理对按一个码点计')
assert.equal(prefill.overflow.value, false)
prefill.recordText.value += '字'
assert.equal(prefill.codePoints.value, 5001)
assert.equal(prefill.overflow.value, true)
await prefill.recognize()
assert.equal(prefillCalls.length, 0, '超长正文不发请求')

// 契约三：选 TXT 读进同一个 textarea；非法 UTF-8 不猜测，读失败保留原文本
chosenFiles = [new File(['\ufeffSYNTHETIC FILE TEXT'], 'case.txt', { type: 'text/plain' })]
prefill.chooseTxt()
await settle()
assert.equal(prefill.recordText.value, 'SYNTHETIC FILE TEXT', '文件正文替换草稿')
assert.equal(prefill.codePoints.value, 19)
assert.equal(prefill.message.value, '')
chosenFiles = [new File([new Uint8Array([0x73, 0x80, 0x79])], 'invalid.txt', { type: 'text/plain' })]
prefill.chooseTxt()
await settle()
assert.equal(prefill.recordText.value, 'SYNTHETIC FILE TEXT', '非法 UTF-8 不覆盖原文本')
assert.equal(prefill.message.value, '文件读取失败，请改用粘贴')
chosenFiles = [{ path: 'synthetic-case.txt', size: 8 }]
prefill.chooseTxt()
await settle()
assert.equal(prefill.recordText.value, 'SYNTHETIC FILE TEXT', '读失败保留原文本')
assert.equal(prefill.message.value, '文件读取失败，请改用粘贴')

// 契约四：6001 只给固定文案，textarea 与已填字段都不动
prefill.recordText.value = '\ufeffSYNTHETIC PREFILL DRAFT'
prefillFailure = new api.ApiError(6001, 'SYNTHETIC RECORD PREFILL DISABLED')
await prefill.recognize()
assert.equal(prefillCalls.at(-1), 'SYNTHETIC PREFILL DRAFT', '发给后端前先剥掉开头 BOM')
assert.equal(prefill.message.value, '该功能暂未开放')
assert.equal(prefill.recordText.value, '\ufeffSYNTHETIC PREFILL DRAFT', '失败不动 textarea')
assert.equal(prefillEmitted.length, 0, '失败不回传表单')
assert.equal(caseTab.editor.value.values.chief_complaint, 'SYNTHETIC MANUAL COMPLAINT', '失败不动已填字段')
assert.equal(caseTab.editor.value.values.institution, 'SYNTHETIC HOSPITAL')
prefillFailure = null

// 契约五：请求中不重复提交；账号切换卸载面板后，迟到响应不得写进新账号的表单
deferPrefill = true
const latePrefill = prefill.recognize()
await settle()
assert.equal(prefill.submitting.value, true, '请求期间按钮保持进行中')
await prefill.recognize()
assert.equal(prefillCalls.length, 2, '请求期间不会重复提交')
caseAuth.user = { id: 33 }
assert.equal(caseTab.editor.value, undefined, '账号切换立即清空编辑器')
// 面板挂在 v-if="editor" 上：编辑器没了面板就卸载，这里用停止作用域等价模拟
prefillScope.stop()
deferPrefill = false
releasePrefill()
await latePrefill
assert.equal(prefillEmitted.length, 0, '迟到的识别结果不回传给表单')
caseTab.applyPrefill(prefillResult())
assert.equal(caseTab.prefillNotice.value, '', '没有编辑器时合并不写任何东西')
caseTab.editCase(otherCase)
await settle()
assert.equal(caseTab.editor.value.values.institution, '', '新账号的表单里没有上个账号的识别结果')
assert.equal(caseTab.editor.value.values.visit_date, '')

// 契约六：只含空白 / 零宽字符的初值算空字段（与保存校验同一口径），含实质字符的不动
caseTab.editor.value.values.visit_date = '   '
caseTab.editor.value.values.institution = '\u3000'
caseTab.editor.value.values.chief_complaint = '\u200b'
caseTab.editor.value.values.medical_history = '手填'
caseTab.applyPrefill(prefillResult())
assert.equal(caseTab.editor.value.values.visit_date, '2026-12-01', '只含普通空格的字段视为空字段，可被预填覆盖')
assert.equal(caseTab.editor.value.values.institution, 'SYNTHETIC HOSPITAL', '只含全角空格的字段视为空字段，可被预填覆盖')
assert.equal(caseTab.editor.value.values.chief_complaint, 'SYNTHETIC COMPLAINT', '只含零宽空格的字段视为空字段，可被预填覆盖')
assert.equal(caseTab.editor.value.values.medical_history, '手填', '含实质字符的字段不被预填覆盖')

// 契约七：0 项时两种文案分开——表单项都已有内容 vs 平台没识别出可用字段
caseTab.editor.value.values.visit_date = '2026-11-01'
caseTab.editor.value.values.institution = '手填机构'
caseTab.editor.value.values.chief_complaint = '手填主诉'
caseTab.editor.value.values.medical_history = '手填病史'
caseTab.applyPrefill(prefillResult())
assert.equal(caseTab.prefillNotice.value, '没有可填入的空字段', '平台有字段但表单项都已有内容时的文案')
assert.doesNotMatch(caseTab.prefillNotice.value, /已填入 0 项/)
const allDropped = prefillResult()
for (const field of Object.values(allDropped.fields)) { field.value = null; field.quotes = [] }
allDropped.dropped_fields = ['institution', 'chief_complaint']
caseTab.applyPrefill(allDropped)
assert.equal(caseTab.prefillNotice.value, '没有识别出可用信息', '平台没返回可用字段时的文案')
assert.doesNotMatch(caseTab.prefillNotice.value, /已填入 0 项/)
caseScope.stop()

const guardedWorkspace = setup('pages/health-records/index')
guardedWorkspace.store.openWorkspace('archive')
await settle()
let approveLeave = false, queriedLeave = 0
let dirtyCase = true
let approvePlansLeave = true, plansQueried = 0, dirtyPlans = false
guardedWorkspace.component.healthArchive.value = {
  hasUnsaved: () => dirtyCase,
  confirmLeave: async () => { queriedLeave += 1; if (approveLeave) dirtyCase = false; return approveLeave },
}
guardedWorkspace.component.healthPlans.value = {
  hasUnsaved: () => dirtyPlans,
  confirmLeave: async () => { plansQueried += 1; if (approvePlansLeave) dirtyPlans = false; return approvePlansLeave },
}
await guardedWorkspace.component.navigate('plans')
await guardedWorkspace.component.requestNewConversation()
assert.equal(guardedWorkspace.store.activeTab, 'archive', 'Workspace navigation and new conversation both respect canceled case edits')
assert.equal(queriedLeave, 2)
approveLeave = true
await guardedWorkspace.component.navigate('plans')
assert.equal(guardedWorkspace.store.activeTab, 'plans')
dirtyCase = false; dirtyPlans = true; approvePlansLeave = false
await guardedWorkspace.component.navigate('chat')
assert.equal(guardedWorkspace.store.activeTab, 'plans', 'Leaving the plans pane with unsaved plan edits is refused too')
assert.equal(plansQueried, 2)
dirtyPlans = false
guardedWorkspace.stop()

const reviewProps = vue.reactive({ detail: { ...clone(detail), normalized: { symptom: ['SYNTHETIC SYMPTOM'], duration_text: 'unknown' }, self_attribution: 'SYNTHETIC ATTRIBUTION', gate: { red_flags: [{ rule_id: 'SYNTHETIC', name: 'SYNTHETIC FLAG' }], citations_verified: 0, citations_dropped: 2, clarify_rounds: 1, observations: { vitals: 1, device_days: 7 } } }, pending: false })
const review = loader()('@/components/QEpisodeReview.vue').default.setup(reviewProps, { expose() {} })
assert.equal(review.fields.value[0].value, 'SYNTHETIC SYMPTOM')
assert.equal(review.fields.value[1].value, '本人暂不确定')
assert.equal(review.gate.value.citations_verified, 0)
assert.equal(review.gate.value.citations_dropped, 2)
assert.equal(review.gate.value.red_flags[0].name, 'SYNTHETIC FLAG')
const reviewHtml = await renderComponent('QEpisodeReview', reviewProps)
assert.match(reviewHtml, /SYNTHETIC ATTRIBUTION/)
assert.match(reviewHtml, /SYNTHETIC FLAG/)
assert.match(reviewHtml, /本人暂不确定/)
assert.match(reviewHtml, /需要尽快就医的警示信号/)
assert.match(reviewHtml, /本次参考/)
assert.match(reviewHtml, /近 30 天体征/)
assert.match(reviewHtml, /1 条/)
assert.match(reviewHtml, /近 7 天设备/)
assert.match(reviewHtml, /7 天/)
assert.match(reviewHtml, /不能单独判断病情变化/)
assert.doesNotMatch(reviewHtml, /引用已核验|引用已剔除|命中的红旗规则|本次校验未记录红旗命中/, 'Gate counters and audit wording stay off the user surface')
assert.doesNotMatch(reviewHtml, /待接入|待补充/)
const quietHtml = await renderComponent('QEpisodeReview', vue.reactive({ detail: { ...clone(detail), gate: { citations_verified: 3, citations_dropped: 0 } }, pending: false }))
assert.doesNotMatch(quietHtml, /警示信号|红旗/, 'No red flags renders nothing, not an audit announcement')
assert.doesNotMatch(quietHtml, /本次参考/, 'Missing observations render no empty context block')
reviewProps.detail = null
assert.equal(review.fields.value.length, 0)
assert.equal(review.hasGate.value, false)
// 平台曾把开始时间原样填进持续时间：两行重复时显示端兑底丢弃持续时间行（根治在平台）
const duplicateOnset = loader()('@/components/QEpisodeReview.vue').default.setup(vue.reactive({ detail: { ...clone(detail), normalized: { symptom: ['SYNTHETIC SYMPTOM'], onset_at: '昨天下午', duration_text: '昨天下午' }, gate: { citations_verified: 1, citations_dropped: 0 } }, pending: false }), { expose() {} })
assert.equal(duplicateOnset.fields.value.at(-1).value, '昨天下午', 'The onset row keeps its value')
assert.ok(!duplicateOnset.fields.value.some((field) => field.label === '持续时间'), 'A duration identical to the onset must not repeat as its own row')
const startSuffix = loader()('@/components/QEpisodeReview.vue').default.setup(vue.reactive({ detail: { ...clone(detail), normalized: { symptom: ['SYNTHETIC SYMPTOM'], onset_at: '昨天下午', duration_text: '前天晚上开始' }, gate: { citations_verified: 1, citations_dropped: 0 } }, pending: false }), { expose() {} })
assert.ok(!startSuffix.fields.value.some((field) => field.label === '持续时间'), 'A duration ending in 开始 duplicates the onset and must be dropped')

const renderedWorkspace = { detail: clone(detail), result: clone(detail.result), questions: [], saved: true, pending: false, followUpReminder: null }
const renderFlow = () => renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => renderedWorkspace } })
assert.doesNotMatch(await renderFlow(), /按建议就诊前会收到提醒|继续补充新的情况会更新这份建议/, 'The result card carries no reminder hint and no self-explaining interaction copy')
renderedWorkspace.result.triage = 'emergency'
assert.doesNotMatch(await renderFlow(), /按建议就诊前会收到提醒|补建就诊提醒/)
renderedWorkspace.result = null
renderedWorkspace.followUpReminder = { title: 'SYNTHETIC FOLLOWUP', status: 'done' }
renderedWorkspace.followUpResponse = { advice: { text: 'SYNTHETIC ADVICE' }, supplement: { prepare_idx: [0, 2], watch_for: [], next_question: '' } }
assert.match(await renderFlow(), /2 项原问诊准备事项/)
assert.match(await renderFlow(), /查看问诊记录/)
renderedWorkspace.followUpReminder.source_episode_id = 71
renderedWorkspace.followUpReminder.source_excerpt = 'SYNTHETIC SOURCE VISIT'
const sourceVisitHtml = await renderFlow()
assert.match(sourceVisitHtml, /SYNTHETIC SOURCE VISIT/)
assert.match(sourceVisitHtml, /查看原问诊/, 'A completed follow-up links directly to its source episode')
assert.doesNotMatch(sourceVisitHtml, /查看问诊记录/, 'The archive fallback is not shown when the source episode is known')
const failed = setup()
await failed.store.initialize()
failed.setFail(true)
failed.store.draft = 'SYNTHETIC RETRY'
failed.store.sendMessage()
await settle()
assert.equal(failed.store.error, '', 'A failed create must not leave a raw transport string on screen')
assert.equal(failed.store.canRetryCreate, true, 'An unknown create outcome must offer the retry card')
assert.equal(failed.store.draft, 'SYNTHETIC RETRY', 'A failed send must keep the typed complaint')
assert.equal(failed.store.messages.length, 1)
assert.equal(failed.store.result, null)
const failedHtml = await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => failed.store } })
assert.match(failedHtml, /未能确认问诊是否已创建/, 'A create without an episode id must explain the unknown outcome')
assert.match(failedHtml, /重试原描述/, 'The retry card carries the reuse action')
assert.match(failedHtml, /修改后新建问诊/, 'The retry card carries the edit-then-create action')
const key = failed.creations[0].key
await failed.store.retry()
assert.equal(failed.creations[1].key, key, 'A network retry must reuse the original idempotency key')
failed.stop()
// 没听懂态（not_understood）：「重新描述」进修改入口，改后新建必须换新幂等键，不能复用旧键
const unclear = setup('pages/chat/index', { notUnderstood: true })
await unclear.store.initialize()
unclear.store.draft = 'SYNTHETIC UNCLEAR'
unclear.store.sendMessage()
await settle()
assert.equal(unclear.store.notice.kind, 'not_understood')
assert.equal(unclear.store.result, null)
assert.match(await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => unclear.store } }), /重新描述/, 'The not-understood notice card must render the redescription button')
assert.equal(unclear.retries.length, 0, 'A not-understood episode is archived, so its retry action must not re-POST /retry')
const unclearKey = unclear.creations[0].key
unclear.store.editReplacement()
assert.equal(unclear.store.editingReplacement, true, '重新描述 opens the replacement composer')
assert.equal(unclear.store.replacementDraft, 'SYNTHETIC UNCLEAR', 'The replacement composer starts from the original complaint')
unclear.store.replacementDraft = 'SYNTHETIC UNCLEAR, REWRITTEN'
unclear.store.sendReplacement()
await settle()
assert.equal(unclear.creations.length, 2, 'Redescribing must create a new episode')
assert.equal(unclear.creations[1].complaint, 'SYNTHETIC UNCLEAR, REWRITTEN')
assert.notEqual(unclear.creations[1].key, unclearKey, 'A redescription must take a fresh idempotency key: the same key would return the same episode')
assert.equal(unclear.store.notice, null)
assert.equal(unclear.store.error, '')
assert.equal(unclear.store.editingReplacement, false, 'Sending the replacement closes the editor')
assert.equal(unclear.store.messages.length, 1, 'The resend restarts the conversation with the rewritten complaint')
assert.equal(unclear.store.messages[0].content, 'SYNTHETIC UNCLEAR, REWRITTEN')
unclear.stop()
// 删空不出档（约束四）：notice 渲染、诚实占位、不再假承诺提醒、历史重开恢复
const closed = setup('pages/chat/index', { noConclusion: true })
await closed.store.initialize()
closed.store.draft = 'SYNTHETIC NO CONCLUSION'
closed.store.sendMessage()
await settle()
assert.equal(closed.store.result, null, 'A no-conclusion stream must not publish a result')
assert.equal(closed.store.saved, true)
assert.equal(closed.store.notice.kind, 'no_conclusion')
assert.equal(closed.component.savedLine.value, '问诊完成，已保存至健康档案。', 'A no-conclusion save uses the same concise archive status')
assert.match(await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => closed.store } }), /这次没能核验出有依据的结论/, 'The backend no-conclusion copy must render as a card')
assert.equal(closed.component.composerPlaceholder.value, '本次问诊已结束，输入新的描述将开始新的问诊。', 'The closed state must promise a new consultation, not processing')
assert.doesNotMatch(closed.component.composerPlaceholder.value, /正在整理/)
closed.store.newConversation()
assert.equal(closed.store.notice, null)
assert.equal(await closed.store.openConversation('71'), true)
await settle()
assert.equal(closed.store.notice.kind, 'no_conclusion', 'Reopening a saved no-conclusion episode must restore the notice from the detail-provided copy')
assert.match(closed.store.noConclusionText, /不提供分诊档位与就诊科室/, 'The reopen path renders the copy the detail endpoint provides')
assert.deepEqual(Array.from(closed.store.messages, (message) => `${message.role}:${message.content}`), ['user:SYNTHETIC NO CONCLUSION', 'assistant:SYNTHETIC QUESTION', 'user:我不清楚'], 'Reopening replays the complaint and the clarification turn from the detail payload, with the same visible answer copy as submission')
closed.stop()
// N4 叙述主声部：流内叙述段先于表单段渲染、缺席时表单照常、历史重开恢复、修订降级清除
const narrativeText = 'SYNTHETIC NARRATIVE 从你描述的腹痛和腹泻半天看，这次更像常见的急性胃肠问题……'
const narrativeApp = setup('pages/chat/index', { narrative: narrativeText })
await narrativeApp.store.initialize()
narrativeApp.store.draft = '腹痛、腹泻半天'
narrativeApp.store.sendMessage()
await settle()
assert.equal(narrativeApp.store.result.triage, 'clinic')
assert.equal(narrativeApp.store.narrative, narrativeText, 'The stream narrative section must populate the displayed narrative')
const narrativeCard = await renderComponent('QResultCard', { result: { ...clone(detail).result, narrative: narrativeText }, revision: 1, current: true })
assert.match(narrativeCard, /SYNTHETIC NARRATIVE/)
assert.doesNotMatch(narrativeCard, /沟通说明/, 'The narrative stands as the lead voice without a layer label')
assert.ok(narrativeCard.indexOf(narrativeText) < narrativeCard.indexOf('建议摘要'), 'The narrative must render as the lead voice above the form sections')
assert.match(narrativeCard, /class="live-card narrative-card"/, 'The narrative owns a full card, not an inset inside the fixed result')
assert.doesNotMatch(narrativeCard, /第 1 版/, 'The current version carries no revision label')
const quietNarrativeCard = await renderComponent('QResultCard', { result: clone(detail).result, revision: 1, current: true })
assert.doesNotMatch(quietNarrativeCard, /class="narrative"|沟通说明|SYNTHETIC NARRATIVE|AI 生成|正在整理/, 'No narrative element, label, or placeholder may render when the section is absent')
// 补充信息后的旧版结论不删：每版一张卡，卡片自带那一版的结果与叙述，旧版标注版本号
const firstVersionCard = await renderComponent('QResultCard', { result: { ...clone(detail).result, narrative: 'SYNTHETIC FIRST NARRATIVE' }, revision: 1, current: false })
assert.match(firstVersionCard, /SYNTHETIC FIRST NARRATIVE/, 'A superseded version keeps its own narrative')
assert.match(firstVersionCard, /第 1 版 · 已被后来补充的信息更新/, 'A superseded version is labelled with its revision and marked as superseded')
assert.ok(firstVersionCard.indexOf('SYNTHETIC FIRST NARRATIVE') < firstVersionCard.indexOf('建议摘要'), 'A superseded version keeps narrative above its own summary')
narrativeApp.store.newConversation()
assert.equal(narrativeApp.store.narrative, null)
assert.equal(await narrativeApp.store.openConversation('71'), true)
await settle()
assert.equal(narrativeApp.store.narrative, narrativeText, 'Reopening an episode must restore the narrative from the detail payload')
assert.deepEqual(Array.from(narrativeApp.store.messages, (message) => `${message.role}:${message.content}`), ['user:腹痛、腹泻半天', 'assistant:SYNTHETIC QUESTION', 'user:我不清楚', 'user:SYNTHETIC SUPPLEMENT'], 'Replay covers both turn kinds: a clarification question with its answer, and a supplement answer with no question')
assert.deepEqual(Array.from(narrativeApp.store.resultMarks, (mark) => mark.revision), [narrativeApp.store.detail.episode.revision], 'Replay marks the current result exactly once, however many turns the episode has')
assert.equal(narrativeApp.store.resultMarks[0].afterId, narrativeApp.store.messages.at(-1).id, 'The result card hangs under the last user message instead of the end of the flow')
assert.equal(narrativeApp.store.resultForRevision(narrativeApp.store.detail.episode.revision).triage, 'clinic', 'A mark resolves its own revision from the current result or the stored history')
narrativeApp.dropNarrative()
narrativeApp.store.draft = '补充：夜里又腹泻了两次'
await narrativeApp.store.sendMessage()
await settle()
assert.equal(narrativeApp.answers.at(-1).answer.text, '补充：夜里又腹泻了两次', 'The post-result supplement reuses the same episode')
assert.equal(narrativeApp.store.narrative, null, 'A revision without narrative must clear the displayed one: the current revision is the truth')
assert.match(await renderComponent('QResultCard', { result: narrativeApp.store.result, revision: 1, current: true }), /建议摘要/, 'The summary remains available once the narrative drops')
narrativeApp.stop()
// 补充失败主声部：通知卡先于仍在的结果卡，历史重开恢复，重开已不再是补充失败态时清除
const supplementApp = setup('pages/chat/index', { supplementFailed: true })
await supplementApp.store.initialize()
supplementApp.store.draft = 'SYNTHETIC COMPLAINT'
supplementApp.store.sendMessage()
await settle()
await supplementApp.store.submitAnswer('unknown')
await settle()
assert.equal(supplementApp.store.notice.kind, 'supplement_failed', 'The stream must surface the supplement-failed notice')
assert.ok(supplementApp.store.result, 'A failed supplement must keep the previous verified result')
assert.equal(supplementApp.store.result.triage, 'clinic')
const supplementHtml = await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => supplementApp.store } })
assert.match(supplementHtml, /SYNTHETIC SUPPLEMENT FAILED COPY/, 'The supplement-failed notice card renders the backend copy')
assert.doesNotMatch(supplementHtml, /建议摘要/, 'The still-present result lives in its own bubble card, not in the notice flow')
assert.match(await renderComponent('QResultCard', { result: supplementApp.store.result, revision: 1, current: true }), /建议摘要/, 'A failed supplement keeps the previous verified result card')
supplementApp.store.newConversation()
assert.equal(supplementApp.store.notice, null)
assert.equal(await supplementApp.store.openConversation('71'), true)
await settle()
assert.equal(supplementApp.store.notice.kind, 'supplement_failed', 'Reopening must restore the notice from the detail copy')
assert.deepEqual(Array.from(supplementApp.store.messages, (message) => `${message.role}:${message.content}`), ['user:SYNTHETIC COMPLAINT', 'assistant:SYNTHETIC QUESTION', 'user:我不清楚'], 'Replaying turns must not resurrect a transient notice: the supplement-failed card still owns the slot')
supplementApp.clearSupplement()
supplementApp.store.newConversation()
assert.equal(await supplementApp.store.openConversation('71'), true)
await settle()
assert.equal(supplementApp.store.notice, null, 'Opening an episode that is no longer supplement-failed must clear the stale card')
supplementApp.stop()
// 修订成功（契约 #5）：result_updated notice 带标题渲染，且只是本次会话的瞬态提示，重开历史不得复现
const revised = setup('pages/chat/index', { resultUpdated: true })
await revised.store.initialize()
revised.store.draft = 'SYNTHETIC REVISION'
revised.store.sendMessage()
await settle()
assert.ok(revised.store.result, 'The fixture episode already carries a verified result')
revised.store.draft = '补充：夜里又腹泻了两次'
revised.store.sendMessage()
await settle()
assert.equal(revised.store.notice.kind, 'result_updated', 'A successful revision must surface the backend notice kind')
assert.equal(revised.store.notice.text, 'SYNTHETIC RESULT UPDATED COPY')
const revisedHtml = await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => revised.store } })
assert.match(revisedHtml, /建议已更新/, 'The revision notice renders its own title')
assert.match(revisedHtml, /SYNTHETIC RESULT UPDATED COPY/, 'The revision notice renders the backend copy verbatim')
assert.doesNotMatch(revisedHtml, /建议摘要/, 'The updated result lives in its own bubble card, not in the notice flow')
revised.store.newConversation()
assert.equal(await revised.store.openConversation('71'), true)
await settle()
assert.equal(revised.store.notice, null, 'Reopening the history must not replay the transient revision notice')
revised.stop()
const storeSource = readFileSync(new URL('stores/liveWorkspace.ts', src), 'utf8')
assert.doesNotMatch(storeSource, /这次没能核验出/, 'The frontend must not mirror backend copy: the detail endpoint is the single source of the notice text')
const workspaceSource = h5(readFileSync(new URL('components/QWorkspace.vue', src), 'utf8'))
assert.doesNotMatch(workspaceSource, /并按建议安排了提醒/, 'Reminder creation is no longer buried in the composer footer')
assert.match(workspaceSource, /@open-plans="navigate\('plans'\)"/, 'The receipt opens plans through the existing navigation guards')
assert.match(workspaceSource, /@open-episode="openSourceEpisode"/, 'The follow-up source action routes through the guarded conversation opener')
assert.match(workspaceSource, /问诊完成，已保存至健康档案。/)
assert.match(storeSource, /markResult\(lastUser\?\.id, value\.episode\.revision\)/, 'A detail that lands mid-stream pins its result to the last user bubble, so a supplement keeps its answer and its reply together')
assert.match(workspaceSource, /class="message-bubble"[^]*?<QResultCard v-for="revision in marksAfter\[message\.id\]/, 'Result cards are nested in the message list directly under the bubble they answer')
assert.match(workspaceSource, /:key="`result-\$\{revision\}`"/, 'Each version is its own keyed card, so a new revision appends instead of replacing the old one')
// composer 左下只剩携带病例的胶囊：图标+「病例数据」，开关语义靠 aria 与高亮，外加一句说明都没有
const composerSource = h5(readFileSync(new URL('components/QComposer.vue', src), 'utf8'))
assert.doesNotMatch(composerSource, /name="plus"/, 'The composer may not reuse the new-consultation plus icon')
assert.match(composerSource, /role="switch"/, 'The carry pill is a switch for assistive technology')
assert.match(composerSource, /:aria-checked="carryCases \? 'true' : 'false'"/, 'The pill reports whether cases are carried')
assert.match(composerSource, /aria-label="携带我的病历数据"/, 'The pill is named for the screen reader; its visible copy stays short')
assert.match(composerSource, /<text>病历数据<\/text>/, 'The pill carries the short visible label')
assert.doesNotMatch(composerSource, /privacy-button|showPrivacy|anonymous/, 'The ghost privacy button is gone: privacy lives on the account panel and policy pages')
const compactComposer = await renderComponent('QComposer', { modelValue: '', compact: true, carryCases: true, carryCasesAvailable: true })
assert.match(compactComposer, /aria-checked="true"/, 'A carrying composer renders the pill in its checked state')
assert.match(compactComposer, /病历数据/, 'The compact composer shows the pill label')
assert.doesNotMatch(compactComposer, /最近 12 个月|最多 5 份/, 'The pill carries no explanatory copy')
assert.doesNotMatch(compactComposer, /隐私/, 'The compact composer must not carry a mute privacy button')
assert.doesNotMatch(compactComposer, /aria-label="添加健康资料"/, 'The old upload-residue label must be gone')
const landingComposer = await renderComponent('QComposer', { modelValue: '' })
assert.doesNotMatch(landingComposer, /隐私保护/, 'The landing composer no longer carries the ghost privacy affordance')
assert.match(workspaceSource, /class="mobile-nav"[\s\S]*?aria-label="账户信息"/, 'Removing the compact privacy button must not orphan the mobile account entry')
assert.doesNotMatch(workspaceSource, /medical-note|仅供健康信息整理|健康信息整理，不构成诊断|健康信息整理，不能替代医生诊断/, 'The landing identity disclaimers moved to the dedicated disclaimer page')
assert.match(workspaceSource, /如有紧急情况，请立即联系当地急救服务。/, 'The emergency line stays, but only on the first screen where no message exists yet')
assert.doesNotMatch(workspaceSource, /记录症状、管理健康档案|回看今天值得肯定/, 'The landing page restates neither its features nor the daily card title')
const identityHtml = await renderComponent('QResultCard', { result: clone(detail.result), revision: 1, current: true })
assert.doesNotMatch(identityHtml, /可能相关情况与依据|就医携带|向医生描述|result-toggle/, 'Empty result sections and their toggle must not render')
assert.doesNotMatch(identityHtml, /这次没有核验到可引用的资料依据/, 'Zero conditions render the heading alone, with no verification status line')
// Minimal Vue host: exercise the real disclosure button and emitted plan action without a DOM or a new test dependency.
function mountComponent(component, store, props = {}) {
  const node = (type, text = '') => ({ type, text, props: {}, children: [], parent: null })
  const renderer = vue.createRenderer({
    createElement: (type) => node(type), createText: (text) => node('#text', text), createComment: () => node('#comment'),
    setText: (item, text) => { item.text = text },
    setElementText: (item, text) => { item.text = text; item.children = [] },
    patchProp: (item, key, _old, value) => { item.props[key] = value },
    insert: (item, parent, anchor) => {
      if (item.parent) item.parent.children.splice(item.parent.children.indexOf(item), 1)
      item.parent = parent
      const index = anchor ? parent.children.indexOf(anchor) : -1
      parent.children.splice(index < 0 ? parent.children.length : index, 0, item)
    },
    remove: (item) => { item.parent?.children.splice(item.parent.children.indexOf(item), 1); item.parent = null },
    parentNode: (item) => item.parent,
    nextSibling: (item) => item.parent?.children[item.parent.children.indexOf(item) + 1] ?? null,
  })
  const root = node('root')
  const app = renderer.createApp(compileComponent(component, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => store } }), props)
  app.mount(root)
  const nodes = (item) => [item, ...item.children.flatMap(nodes)]
  const text = (item) => item.text + item.children.map(text).join('')
  return { text: () => text(root), find: (predicate) => nodes(root).find(predicate), stop: () => app.unmount() }
}
const mountFlow = (workspace, props = {}) => mountComponent('QConsultationFlow', workspace, props)
const mountCard = (props) => mountComponent('QResultCard', {}, props)
let openedSourceEpisode
const followupSourceFlow = mountFlow({
  followUpReminder: { title: 'SYNTHETIC FOLLOWUP', status: 'done', source_episode_id: 71, source_excerpt: 'SYNTHETIC SOURCE' },
  followUpResponse: { advice: { text: 'SYNTHETIC ADVICE' }, supplement: null },
}, { onOpenEpisode: (episodeId) => { openedSourceEpisode = episodeId } })
const sourceEpisodeButton = followupSourceFlow.find((item) => item.type === 'button' && followupSourceFlow.text().includes('查看原问诊') && String(item.props.class).includes('source-episode-link'))
assert.ok(sourceEpisodeButton, 'The completed follow-up renders a source episode button')
sourceEpisodeButton.props.onClick()
assert.equal(openedSourceEpisode, 71, 'The source episode button emits the backend-provided episode ID')
followupSourceFlow.stop()
const unverifiedResult = { ...clone(detail).result, conditions: [{ name: 'SYNTHETIC 未核验情况', evidence: [] }] }
const unverifiedFlow = mountCard({ result: unverifiedResult, revision: 1, current: true })
unverifiedFlow.find((item) => item.props['aria-controls'])?.props.onClick()
await vue.nextTick()
assert.match(unverifiedFlow.text(), /SYNTHETIC 未核验情况/, 'Expanding a condition with zero evidence still renders its name')
assert.doesNotMatch(unverifiedFlow.text(), /这次没有核验到可引用的资料依据|已核验/, 'Zero-evidence conditions carry no invented verification copy')
assert.equal(unverifiedFlow.find((item) => item.props.class === 'evidence'), undefined, 'Zero-evidence conditions render no evidence block')
unverifiedFlow.stop()
// 平台 issue85.1 之后 section 没有可核实的来源（活体验证证明留在库里的旧值是正文片段）：
// 引用只展示文档名与逐字引文，section 无论有没有值都不渲染
const evidenceResult = (section) => ({ ...clone(detail).result, conditions: [{ name: 'SYNTHETIC 情况', evidence: [{ doc_title: 'SYNTHETIC 规范（2024 年版）', section, quote: 'SYNTHETIC VERIFIED QUOTE' }] }] })
const renderEvidence = async (section) => {
  const flow = mountCard({ result: evidenceResult(section), revision: 1, current: true })
  flow.find((item) => item.props['aria-controls']).props.onClick()
  await vue.nextTick()
  const text = flow.text()
  flow.stop()
  return text
}
for (const section of [null, 'SYNTHETIC SECTION']) {
  const html = await renderEvidence(section)
  assert.match(html, /SYNTHETIC VERIFIED QUOTE/, 'A verified quote always renders')
  assert.match(html, /SYNTHETIC 规范（2024 年版）/, 'The document name always renders')
  assert.doesNotMatch(html, /SYNTHETIC SECTION/, 'The section is never rendered, even when the backend still carries a legacy value')
  assert.doesNotMatch(html, /SYNTHETIC 规范（2024 年版）\s*·/, 'The evidence meta line carries no dangling separator')
}
// Result presentation: self-observation is not a visit plan; safety stays outside the disclosure.
const selfObserveResult = {
  ...clone(detail).result, triage: 'self_observe', triage_label: '自我观察',
  conditions: evidenceResult(null).conditions,
  prep: { bring: ['SYNTHETIC BRING'], describe: ['SYNTHETIC DESCRIBE'], go_now: ['SYNTHETIC SAFETY'] },
}
const selfObserveCard = mountCard({ result: selfObserveResult, revision: 2, current: true })
assert.match(selfObserveCard.text(), /建议摘要自我观察/)
assert.match(selfObserveCard.text(), /SYNTHETIC SAFETY/, 'Escalation advice stays visible even while details are collapsed')
assert.doesNotMatch(selfObserveCard.text(), /建议科室|就医携带|向医生描述|SYNTHETIC BRING|SYNTHETIC DESCRIBE|SYNTHETIC VERIFIED QUOTE/)
selfObserveCard.find((item) => item.props['aria-controls']).props.onClick()
await vue.nextTick()
assert.match(selfObserveCard.text(), /SYNTHETIC VERIFIED QUOTE/, 'Self-observation still has accessible source evidence')
assert.doesNotMatch(selfObserveCard.text(), /就医携带|向医生描述|SYNTHETIC BRING|SYNTHETIC DESCRIBE/, 'Expanding evidence never exposes irrelevant visit preparation for self-observation')
assert.equal(selfObserveCard.find((item) => item.props['aria-controls']).props['aria-expanded'], true)
selfObserveCard.stop()
for (const triage of ['clinic', 'emergency']) {
  // 新版结论是一张新卡（按修订号 key），所以它总是从折叠状态开始
  const card = mountCard({ result: { ...selfObserveResult, triage, triage_label: triage === 'clinic' ? '门诊' : '急诊' }, revision: 3, current: true })
  assert.match(card.text(), /建议科室/)
  assert.match(card.text(), /SYNTHETIC SAFETY/)
  assert.doesNotMatch(card.text(), /SYNTHETIC BRING|SYNTHETIC DESCRIBE/)
  card.find((item) => item.props['aria-controls']).props.onClick()
  await vue.nextTick()
  assert.match(card.text(), /就医携带SYNTHETIC BRING/)
  assert.match(card.text(), /向医生描述SYNTHETIC DESCRIBE/)
  card.stop()
}
// 流内只剩叙述与提醒回执；结果卡在对话流里由 QWorkspace 按气泡挂载
const presentationStore = vue.reactive({ episodeId: 71, saved: true, reminderCreated: true, narrative: 'SYNTHETIC REPLY\n第二段原文', result: null })
let openedPlans = 0
const presentation = mountFlow(presentationStore, { onOpenPlans: () => { openedPlans += 1 } })
assert.match(presentation.text(), /清诉的回复SYNTHETIC REPLY\n第二段原文/, 'The model reply is rendered unchanged in its own card')
assert.doesNotMatch(presentation.text(), /建议摘要/)
presentationStore.reminderCreated = false
await vue.nextTick()
assert.doesNotMatch(presentation.text(), /已创建提醒|查看健康计划/, 'No receipt may claim a reminder without backend confirmation')
presentationStore.narrative = null
await vue.nextTick()
assert.doesNotMatch(presentation.text(), /清诉的回复/, 'Missing narrative has no placeholder card')
presentationStore.reminderCreated = true
await vue.nextTick()
assert.match(presentation.text(), /已创建提醒/, 'An archived no-conclusion episode can still truthfully show its reminder receipt')
presentation.find((item) => item.props.onClick && item.props.class === 'live-link').props.onClick()
assert.equal(openedPlans, 1, 'The reminder receipt emits the action for opening health plans')
presentationStore.saved = false
await vue.nextTick()
assert.doesNotMatch(presentation.text(), /已创建提醒/, 'An unsaved episode cannot show a completed reminder receipt')
presentation.stop()
const coverageHtml = await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => ({ result: clone(detail).result, notice: { kind: 'out_of_coverage', text: 'SYNTHETIC COVERAGE NOTICE' } }) } })
assert.match(coverageHtml, /SYNTHETIC COVERAGE NOTICE/, 'Coverage notices stay visible outside collapsed evidence and empty sections')
const consultationSource = h5(readFileSync(new URL('components/QConsultationFlow.vue', src), 'utf8'))
assert.doesNotMatch(consultationSource, /资料库暂不覆盖|没能完成核验/, 'Coverage and supplement-failed copy must come from the backend notice, never mirrored here')
assert.match(consultationSource, /supplement_failed/, 'The supplement-failed card keys off the backend notice kind')
assert.doesNotMatch(consultationSource, /不构成诊断/, 'The result card no longer repeats the identity disclaimer')
assert.doesNotMatch(consultationSource, /智能生成未完成|已核验|沟通说明|暂无额外准备项/, 'Implementation status, layer labels, verification badges and filler lines stay off the result card')
assert.match(consultationSource, /本次随访已处理，记录已保存。/, 'A finished followup confirms that the record was saved')
const reviewSource = h5(readFileSync(new URL('components/QEpisodeReview.vue', src), 'utf8'))
assert.doesNotMatch(reviewSource, /资料库暂不覆盖/, 'The review panel no longer mirrors the coverage disclaimer')
assert.doesNotMatch(reviewSource, /保守降级处理|此内容单独记录/, 'Engine status and data-model notes stay off the review panel')
const dailySource = h5(readFileSync(new URL('components/QDailyReport.vue', src), 'utf8'))
assert.doesNotMatch(dailySource, /单日设备变化不能判断|STANDING_DISCLAIMER/, 'The standing disclaimer moved to the dedicated disclaimer page')
assert.doesNotMatch(dailySource, /模拟数据|降级小结|模板兜底|引用档案记录|这不替代急诊处理|只属于本人账户/, 'Environment notes, implementation states, record tallies and repeated disclaimers stay off the daily page')
const plansSource = h5(readFileSync(new URL('components/QLivePlans.vue', src), 'utf8'))
assert.match(plansSource, /留空按开始日 \+ 30 天/, 'The empty end-date picker states the backend default contract')
assert.doesNotMatch(plansSource, /未填写/, 'A blank end date is a stated default, not an unfilled blank')
assert.doesNotMatch(plansSource, /清诉 · 计划|提醒按本人已有用药记录|随访与复查提醒在保存问诊时生成/, 'The plans page repeats neither its own title nor its form mechanics')
const privacySource = h5(readFileSync(new URL('pages/privacy/index.vue', src), 'utf8'))
assert.match(privacySource, /免责声明/, 'The policy page carries the new disclaimer section')
assert.match(privacySource, /不构成诊断，最终判断以医生为准/, 'The diagnosis boundary lives on the disclaimer page')
assert.match(privacySource, /单日设备变化不能用来判断病情好转或恶化/, 'The single-day device caveat lives on the disclaimer page')
assert.doesNotMatch(privacySource, /模拟数据，不是真实设备记录/, 'The deploy-environment mock note is off the disclaimer page')
assert.doesNotMatch(privacySource, /逐条核对来源原文/, 'The page does not advertise the evidence rendering it already performs')
assert.match(privacySource, /服务主体与联系信息[\s\S]*?尚未对外提供服务[\s\S]*?请不要在服务中填写真实健康信息/, 'The disclaimer page still names the operator and warns that the service is not live yet')
assert.match(privacySource, /资料库暂不覆盖/, 'The coverage note lives on the disclaimer page')
assert.doesNotMatch(privacySource, /相关处理不能代替医生诊断/, 'The privacy section keeps its informational scope')
const accountSource = h5(readFileSync(new URL('components/QAccountPanel.vue', src), 'utf8'))
assert.match(accountSource, /删除数据与注销/, 'The danger action reads as deletion, not neutral data management')
assert.match(accountSource, /免责声明/, 'The disclaimer entry is reachable from the account panel')
assert.match(accountSource, /v-if="error" class="live-error"/, 'The account panel shows only its own errors')
assert.match(accountSource, /:start="earliestBirth" :end="today"/, 'The birth picker starts at 1900 instead of the uni-h5 default 150 years back')
assert.match(accountSource, /notice\.value = `有效期至 \$\{result\.expires_at\}，只能下载一次`/, 'The export notice says the link works only once')
assert.match(accountSource, /<a v-if="downloadUrl" class="download-link" :href="downloadUrl"/, 'H5 keeps the direct download link')
assert.match(mp(readFileSync(new URL('components/QAccountPanel.vue', src), 'utf8')), /<button v-if="downloadUrl" class="live-link" @click="copyDownload">复制下载地址<\/button>/, 'The mini program offers a copy action instead of a bare link')
assert.doesNotMatch(mp(readFileSync(new URL('components/QAccountPanel.vue', src), 'utf8')), /<a /, 'The mini program side has no anchor element to tap')
assert.doesNotMatch(mp(readFileSync(new URL('components/QAccountPanel.vue', src), 'utf8')), /window\.|document\./, 'The mini program side never touches a DOM API')
assert.match(accountSource, /隐私政策有更新，需要你重新确认/, 'An outdated consent renders the reconsent prompt')
assert.match(accountSource, /v-if="consent\?\.outdated"/, 'The reconsent block only renders for an outdated consent')
assert.match(accountSource, />同意并继续<\/button>/, 'The reconsent action reads as agreeing and continuing')
const late = setup()
await late.store.initialize()
late.delay()
late.store.draft = 'SYNTHETIC SESSION'
late.store.sendMessage()
await settle()
late.auth.isLoggedIn = false
late.auth.user = null
await settle()
late.resolve()
await settle()
assert.equal(late.store.result, null, 'Late responses must not reinsert data after logout')
assert.equal(late.store.messages.length, 0)
late.stop()
const anonymous = setup()
anonymous.auth.isLoggedIn = false
anonymous.auth.user = null
await settle()
anonymous.store.draft = 'SYNTHETIC UNSENT'
await anonymous.component.handleSend()
assert.equal(anonymous.store.screen, 'landing', 'A sign-in prompt must keep the user on the landing page')
assert.equal(anonymous.routes.length, 0)
assert.equal(anonymous.flights.length, 0)
assert.equal(anonymous.creations.length, 0)
assert.equal(anonymous.store.draft, 'SYNTHETIC UNSENT')
assert.equal(anonymous.store.accountOpen, true)
anonymous.stop()

// 未登录→登录保草稿：刚写的内容不因登录动作丢失；切换账号仍整页重置
const relogin = setup()
await relogin.store.initialize()
relogin.auth.isLoggedIn = false
relogin.auth.user = null
await settle()
relogin.store.draft = 'SYNTHETIC LOGIN DRAFT'
relogin.auth.isLoggedIn = true
relogin.auth.user = { id: 9 }
await settle()
assert.equal(relogin.store.draft, 'SYNTHETIC LOGIN DRAFT', 'Signing in must keep the drafted complaint')
assert.equal(relogin.store.initialized, true, 'Signing in must initialize the workspace')
relogin.auth.user = { id: 10 }
await settle()
assert.equal(relogin.store.draft, '', 'Switching to another account resets the workspace')
relogin.stop()

const formAuth = vue.reactive({ user: { id: 43 }, isLoggedIn: true, updateProfileComplete() {} })
const formWorkspace = vue.reactive({ patientProfile: clone(profile), initialized: true, error: '', accountOpen: true })
const profileWrites = [], policyRoutes = [], bodyWrites = []
const bodyVitals = { latest_height_cm: 170, latest_weight_kg: 65 }
let rejectWeight = true
let rejectProfile = true
const formModules = loader({
  vue: { ...vue, onMounted() {} },
  '@/stores/auth': { useAuthStore: () => formAuth },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => formWorkspace },
  '@/api/profile': { updateProfile: async (payload) => { profileWrites.push(payload); if (rejectProfile) throw new Error('SYNTHETIC SAVE FAILED'); return { ...clone(profile), ...payload } } },
  '@/api/archive': { getArchiveOverview: async () => ({ vitals: { ...bodyVitals } }) },
  '@/api/health': { saveVital: async (payload) => {
    bodyWrites.push(payload)
    if (payload.kind === 'weight' && rejectWeight) throw new Error('SYNTHETIC WEIGHT SAVE FAILED')
    if (payload.kind === 'height') bodyVitals.latest_height_cm = payload.height_cm
    else bodyVitals.latest_weight_kg = payload.weight_kg
    return { height_cm: payload.height_cm ?? null, weight_kg: payload.weight_kg ?? null }
  } },
}, { uni: { navigateTo: ({ url }) => policyRoutes.push(url) } })
pinia.setActivePinia(pinia.createPinia())
const firstFormScope = vue.effectScope()
const firstForm = firstFormScope.run(() => formModules('@/components/QAccountPanel.vue').default.setup({}, { expose() {} }))
firstForm.form.value.name = 'SYNTHETIC UNSAVED'
firstForm.editing.value = true
firstForm.saveProfile()
await settle()
assert.match(firstForm.error.value, /SAVE FAILED/)
firstFormScope.stop()
const secondFormScope = vue.effectScope()
const secondForm = secondFormScope.run(() => formModules('@/components/QAccountPanel.vue').default.setup({}, { expose() {} }))
assert.equal(secondForm.form.value.name, 'SYNTHETIC UNSAVED', 'Reopening a failed form must retain the draft')
assert.equal(secondForm.editing.value, true)
assert.equal(profileWrites[0].city_code, null, 'An unselected optional city must be submitted as null')
assert.equal(profileWrites[0].city_name, null)
rejectProfile = false
secondForm.saveProfile()
await settle()
assert.equal(secondForm.error.value, '')
secondForm.openPolicy('privacy')
assert.equal(policyRoutes[0], '/pages/privacy/index?section=privacy')
secondForm.openPolicy('disclaimer')
assert.equal(policyRoutes[1], '/pages/privacy/index?section=disclaimer', 'The disclaimer entry routes to its own policy section')
await secondForm.loadMeasurements()
assert.equal(secondForm.measurements.value.height_cm, '170')
secondForm.measurements.value.height_cm = '172'
secondForm.measurements.value.weight_kg = '67'
secondForm.editing.value = true
secondForm.saveProfile()
await settle()
assert.match(secondForm.error.value, /尚未全部保存/)
assert.equal(secondForm.editor.savedMeasurements.height_cm, '172')
assert.equal(secondForm.editor.savedMeasurements.weight_kg, '65')
assert.equal(secondForm.measurements.value.weight_kg, '67', 'A failed weight save must preserve the draft')
secondFormScope.stop()
const reopenedFormScope = vue.effectScope()
const reopenedForm = reopenedFormScope.run(() => formModules('@/components/QAccountPanel.vue').default.setup({}, { expose() {} }))
await reopenedForm.loadMeasurements()
assert.equal(reopenedForm.measurements.value.weight_kg, '67', 'Reopening and reloading must not replace an unsaved measurement')
rejectWeight = false
reopenedForm.saveProfile()
await settle()
assert.equal(reopenedForm.error.value, '')
assert.deepEqual(bodyWrites.map((item) => item.kind), ['height', 'weight', 'weight'], 'Retry only measurements that have not already been saved')
reopenedForm.measurements.value.height_cm = '172.0'
reopenedForm.measurements.value.weight_kg = ''
reopenedForm.saveProfile()
await settle()
assert.equal(bodyWrites.length, 3, 'Equivalent numbers and empty optional fields must not create duplicate measurements')
assert.equal(reopenedForm.measurements.value.height_cm, '172')
assert.equal(reopenedForm.measurements.value.weight_kg, '67')
const previousProfileWrites = profileWrites.length
reopenedForm.measurements.value.height_cm = '40'
reopenedForm.saveProfile()
await settle()
assert.match(reopenedForm.error.value, /50–250/)
assert.equal(profileWrites.length, previousProfileWrites, 'Validate both measurements before writing any part of the form')
reopenedForm.form.value.birth_date = '1899-12-31'
reopenedForm.saveProfile()
await settle()
assert.match(reopenedForm.error.value, /^出生日期须在 1900-01-01 与今天之间/, 'A birth date before 1900 is rejected before submitting')
assert.equal(profileWrites.length, previousProfileWrites, 'An out-of-range birth date writes nothing')
reopenedForm.form.value.birth_date = '2199-01-01'
reopenedForm.saveProfile()
await settle()
assert.match(reopenedForm.error.value, /^出生日期须在 1900-01-01 与今天之间/, 'A birth date in the future is rejected before submitting')
// 关闭账户面板：上一轮的保存报错不跟到下一次打开
reopenedForm.form.value.birth_date = '1990-05-06'
reopenedForm.saveProfile()
await settle()
assert.notEqual(reopenedForm.error.value, '', 'A failed save still reports while the panel is open')
// 成功提示属于这次面板会话：打开期间照常显示，关闭时才清
rejectProfile = false
reopenedForm.measurements.value.height_cm = '172'
reopenedForm.saveProfile()
await settle()
assert.match(reopenedForm.notice.value, /^基础信息已保存。/, 'A successful save still shows its notice while the panel stays open')
// 面板由 v-if 挂载，关闭即卸载，组件内的 watch 会被 dispose；清理只能落在常驻 store 的关闭入口上
const closeAuth = vue.reactive({ user: { id: 43 }, isLoggedIn: true })
const closeModules = loader({
  vue,
  '@/stores/auth': { useAuthStore: () => closeAuth },
  '@/api/profile': { getProfile: async () => ({ profile: clone(profile) }) },
}, { uni: baseUni })
pinia.setActivePinia(pinia.createPinia())
const closeScope = vue.effectScope()
const closeStore = closeScope.run(() => closeModules('@/stores/liveWorkspace').useLiveWorkspaceStore())
const closeDraft = closeScope.run(() => closeModules('@/stores/profileDraft').useProfileDraftStore())
closeStore.accountOpen = true
closeDraft.error = '出生日期须在 1900-01-01 与今天之间。'
closeDraft.notice = '基础信息已保存。'
closeStore.closeAccount()
assert.equal(closeStore.accountOpen, false, 'The close entry must close the account panel')
assert.equal(closeDraft.error, '', 'Closing the account panel must clear the save error before the next open')
assert.equal(closeDraft.notice, '', 'The success notice belongs to the session that just closed')
closeScope.stop()
const cityChanges = []
const city = formModules('@/components/QCityPicker.vue').default.setup({ code: '', name: '' }, { expose() {}, emit: (...args) => cityChanges.push(args) })
city.choose({ detail: { value: [0, 0] } })
assert.equal(cityChanges[0][1].code, '110100')
assert.equal(cityChanges[0][1].name, '北京市')
// 城市选择只是浏览：取消/关闭后回到已保存的城市，不留下还没提交的位置
const citySource = h5(readFileSync(new URL('components/QCityPicker.vue', src), 'utf8'))
assert.match(citySource, /@cancel="restoreSaved"/, 'Cancel restores the saved city instead of keeping the browsed one')
const savedCity = formModules('@/components/QCityPicker.vue').default.setup({ code: '310100', name: '上海市' }, { expose() {}, emit: (...args) => cityChanges.push(args) })
assert.deepEqual(Array.from(savedCity.indices.value), [8, 0], 'A saved city opens on its own province and city')
savedCity.changeColumn({ detail: { column: 0, value: 0 } })
savedCity.changeColumn({ detail: { column: 1, value: 1 } })
assert.deepEqual(Array.from(savedCity.indices.value), [0, 1], 'Browsing moves the picker columns')
savedCity.restoreSaved()
assert.deepEqual(Array.from(savedCity.indices.value), [8, 0], 'Canceling puts the columns back on the saved city')
assert.equal(savedCity.ranges.value[0][savedCity.indices.value[0]], '上海市')
const clearedCity = formModules('@/components/QCityPicker.vue').default.setup({ code: '', name: '' }, { expose() {}, emit: (...args) => cityChanges.push(args) })
clearedCity.changeColumn({ detail: { column: 0, value: 3 } })
clearedCity.restoreSaved()
assert.deepEqual(Array.from(clearedCity.indices.value), [0, 0], 'Without a saved city, canceling returns to the first province')
formAuth.user = null; formAuth.isLoggedIn = false
await settle()
assert.equal(secondForm.form.value.name, '', 'Logout must clear the in-memory health draft')
assert.equal(reopenedForm.measurements.value.height_cm, '')
assert.equal(reopenedForm.measurements.value.weight_kg, '')
reopenedFormScope.stop()

const requestedDays = []
const weekModules = loader({
  vue: { ...vue, onMounted() {} },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => ({ auth: { user: { id: 5 }, isLoggedIn: true }, activeTab: 'plans', selectedPlanTab: 'all' }) },
  '@/api/archive': { getReminders: async (date) => { requestedDays.push(date); return { groups: { medication: [], followup: [{ id: Number(date.slice(-2)), due_at: `${date} 09:00:00` }], recheck: [] } } } },
  '@/api/health': { listSchedules: async () => ({ records: [] }) },
  '@/api/medications': { getMedications: async () => ({ records: [] }) },
})
const weekScope = vue.effectScope()
const week = weekScope.run(() => weekModules('@/components/QLivePlans.vue').default.setup({}, { expose() {} }))
week.day.value = '2026-12-28'
await week.load()
assert.equal(requestedDays.length, 7)
assert.equal(requestedDays[6], '2027-01-03')
assert.equal(week.reminders.value.length, 7)
assert.equal(week.reminders.value[0].due_at, '2026-12-28 09:00:00')
weekScope.stop()

// 复查改期与计划表单离开守卫：改期先选日期再带 due_date 提交，成功提示并重拉；卡片带来源摘要
const planWrites = [], planToasts = []
let planModalTitle = '', planModalAnswer = false, planDue = '2026-12-28'
let deferPlanFailure = false, releasePlanFailure
const planWorkspace = vue.reactive({ auth: { user: { id: 5 }, isLoggedIn: true }, activeTab: 'plans', selectedPlanTab: 'all', accountOpen: false })
const planModules = loader({
  vue: { ...vue, onMounted() {} },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => planWorkspace },
  '@/api/archive': {
    getReminders: async (date) => {
      if (deferPlanFailure) return new Promise((_resolve, reject) => { releasePlanFailure = () => reject(new Error('SYNTHETIC BACKGROUND FAILURE')) })
      return { groups: { medication: [], followup: [], recheck: planDue === date ? [{ id: 77, kind: 'recheck', title: '复查：血压', due_at: `${planDue} 09:00:00`, status: 'pending', body: 'SYNTHETIC BODY', source_excerpt: '血压偏高两周' }] : [] } }
    },
    respondReminder: async (...args) => { planWrites.push(args); if (args[1].action === 'planned' && args[1].due_date) planDue = args[1].due_date },
  },
  '@/api/health': { listSchedules: async () => ({ records: [] }), createSchedule: async (...args) => { planWrites.push(['create', ...args]) } },
  '@/api/medications': { getMedications: async () => ({ records: [{ id: 3, name: 'SYNTHETIC DRUG', status: 'active' }] }) },
}, { uni: { showToast: (options) => planToasts.push(options.title), showModal: (options) => { planModalTitle = options.title; options.success({ confirm: planModalAnswer }) } } })
const planScope = vue.effectScope()
const plans = planScope.run(() => planModules('@/components/QLivePlans.vue').default.setup({}, { expose() {} }))
plans.day.value = planDue
await plans.load()
assert.match(plansSource, /v-if="reminder\.source_excerpt"[^>]*>来源问诊：/, 'A reminder with a source excerpt renders it, reminders without one render nothing')
// 复查卡按钮说的是它真正做的事：改期，不是“计划就诊”
assert.match(plansSource, />改回诊时间<\/button>/, 'The recheck card names the reschedule it performs')
assert.doesNotMatch(plansSource, /计划就诊/, 'The recheck card no longer promises a plan')
assert.equal(plans.filteredReminders.value[0].source_excerpt, '血压偏高两周')
plans.planVisit(plans.filteredReminders.value[0])
assert.equal(planWrites.length, 0, '改回诊时间 only opens the date picker, it does not respond yet')
const rescheduled = plans.planDeadline
plans.planDate.value = rescheduled
await plans.confirmPlan()
await settle()
assert.equal(JSON.stringify(planWrites.at(-1)), JSON.stringify([77, { action: 'planned', due_date: rescheduled }]), 'The reschedule carries the picked date as due_date')
assert.equal(planToasts.at(-1), `已改到 ${rescheduled}`, 'The reschedule reports the new date')
assert.equal(plans.planTarget.value, null)
assert.equal(plans.reminders.value[0].due_at, `${rescheduled} 09:00:00`, 'The reloaded card shows the new date')

// 已就诊/已好转：卡片从列表消失是唯一的视觉变化，成功也要说一声（改期提示在 confirmPlan 里，不重复）
plans.respond(plans.reminders.value[0], 'visited')
await settle()
assert.equal(JSON.stringify(planWrites.at(-1)), JSON.stringify([77, { action: 'visited' }]), 'Visited is sent as the action')
assert.equal(planToasts.at(-1), '已标记为已就诊', 'Marking a reminder as visited reports it')
plans.respond(plans.reminders.value[0], 'improved')
await settle()
assert.equal(JSON.stringify(planWrites.at(-1)), JSON.stringify([77, { action: 'improved' }]), 'Improved is sent as the action')
assert.equal(planToasts.at(-1), '已标记为已好转', 'Marking a reminder as improved reports it')

// 计划表单：dirty 时离开要确认，取消留下且输入不丢，保存或放弃后不再拦
plans.newSchedule()
assert.equal(plans.hasUnsaved(), false, 'A freshly opened blank plan form is not dirty yet')
plans.form.times = '08:00,20:00'
assert.equal(plans.hasUnsaved(), true)
assert.equal(await plans.confirmLeave(), false, 'Canceling the leave prompt keeps the form open')
assert.equal(planModalTitle, '放弃未保存的用药计划？')
assert.equal(plans.form.times, '08:00,20:00', 'Canceling the leave prompt keeps the typed input')
assert.equal(plans.scheduleOpen.value, true)
await plans.submitSchedule()
await settle()
assert.equal(JSON.stringify(planWrites.at(-1)), JSON.stringify(['create', { times: ['08:00', '20:00'], started_on: plans.form.started_on, ended_on: null, note: '', medication_id: 3 }]))
assert.equal(plans.scheduleOpen.value, false)
assert.equal(plans.hasUnsaved(), false, 'A saved plan form stops blocking navigation')
plans.newSchedule()
plans.form.note = 'SYNTHETIC NOTE'
planModalAnswer = true
assert.equal(await plans.confirmLeave(), true)
assert.equal(plans.hasUnsaved(), false, 'Explicitly giving up the draft clears the dirty flag')
// 离开计划页后，还在路上的请求不能把错误写回面板
planWorkspace.activeTab = 'plans'
deferPlanFailure = true
const background = plans.load()
planWorkspace.activeTab = 'archive'
await settle()
assert.equal(plans.error.value, '', 'Leaving the plans tab clears what it was showing')
releasePlanFailure()
await background
await settle()
assert.equal(plans.error.value, '', 'A late background failure must not write into the panel after leaving')
planScope.stop()

// 每日小结（D4）：业务码分支、模拟与降级标记、summary=null 的兜底文案
const dailyWorkspace = { auth: vue.reactive({ user: { id: 31 }, isLoggedIn: true }), activeTab: 'daily', accountOpen: false }
const dailyCalls = []
let dailyAction = async () => { throw new Error('SYNTHETIC NO FIXTURE') }
const dailyModules = loader({
  vue: { ...vue, onMounted() {} },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => dailyWorkspace },
  '@/api/daily': {
    getDailyReport: (date) => { dailyCalls.push(['get', date]); return dailyAction() },
    generateDailyReport: (date) => { dailyCalls.push(['generate', date]); return dailyAction() },
  },
})
const DailyApiError = dailyModules('@/request').ApiError
// 夹具形状必须来自真实捕获或 docs/api.md 的契约，不能照着实现里的类型写。
// 这里的四个板块曾按 string[] 造数据，与真实的对象数组不符：猜测验证了猜测，
// 页面在真实响应下四个板块全部不渲染，而 CI 一路绿。
const dailyReport = { report_date: '2026-12-01', status: 'ready', degraded: false, data_source: 'mock', workflow_version: '2026-11-24.daily-companion.2', summary: { title: 'SYNTHETIC DAILY TITLE', greeting: 'SYNTHETIC GREETING', highlights: [{ id: 'metric:steps', label: 'SYNTHETIC LABEL', text: 'SYNTHETIC HIGHLIGHT', source_refs: ['watch_data.metrics.steps'] }], health_connections: [], gentle_reminders: [{ id: 'quality', label: 'SYNTHETIC REMINDER LABEL', text: 'SYNTHETIC REMINDER', source_refs: [] }], tomorrow_actions: [{ id: 'action:1', label: 'SYNTHETIC ACTION LABEL', text: 'SYNTHETIC ACTION', source_refs: [] }], closing: 'SYNTHETIC CLOSING', limitations: 'SYNTHETIC LIMITATION' }, data_quality: { wear_minutes: 600 }, used_record_ids: ['ep12'], created_at: '2026-12-01 21:00:00', updated_at: '2026-12-01 21:00:00' }
const dailyScope = vue.effectScope()
const daily = dailyScope.run(() => dailyModules('@/components/QDailyReport.vue').default.setup({}, { expose() {} }))
dailyAction = async () => clone(dailyReport)
await daily.load()
assert.equal(daily.state.value, 'ready')
assert.equal(dailyCalls[0][0], 'get', 'The pane reads the current report on load')
assert.deepEqual(Array.from(daily.blocks.value, (block) => block.key), ['highlights', 'gentle_reminders', 'tomorrow_actions'], 'Absent and empty blocks must not render')
assert.deepEqual(Array.from(daily.blocks.value[0].items, (item) => ({ label: item.label, text: item.text })), [{ label: 'SYNTHETIC LABEL', text: 'SYNTHETIC HIGHLIGHT' }], 'Object-shaped summary items render their label and text')
assert.equal(daily.heading.value, 'SYNTHETIC DAILY TITLE')
assert.equal(daily.greeting.value, 'SYNTHETIC GREETING')
assert.doesNotMatch(daily.meta.value, /2026-11-24\.daily-companion\.2/, 'Internal workflow versions must not be shown to users')
assert.doesNotMatch(daily.meta.value, /部分内容未通过校验/, 'A ready report carries no validation marker')
dailyAction = async () => ({ ...clone(dailyReport), summary: { ...dailyReport.summary, title: '' } })
await daily.load()
assert.equal(daily.heading.value, '每日小结', 'An empty backend title falls back to the pane heading')
dailyAction = async () => ({ ...clone(dailyReport), summary: { ...dailyReport.summary, highlights: ['LEGACY STRING HIGHLIGHT'] } })
await daily.load()
assert.deepEqual(Array.from(daily.blocks.value[0].items, (item) => ({ label: item.label, text: item.text })), [{ label: '', text: 'LEGACY STRING HIGHLIGHT' }], 'Legacy string summary items remain compatible')
dailyAction = async () => ({ ...clone(dailyReport), status: 'degraded', degraded: true, data_source: 'device' })
await daily.load()
assert.equal(daily.state.value, 'ready', 'A degraded report renders its sections like any other')
assert.match(daily.meta.value, /部分内容未通过校验/, 'A degraded report carries its validation marker in the meta line')
dailyAction = async () => ({ ...clone(dailyReport), summary: null })
await daily.load()
assert.equal(daily.state.value, 'review', 'A row without summary must not throw and falls back to the review state')
assert.equal(daily.blocks.value.length, 0, 'review_required must not render activity or tomorrow items')
assert.equal(daily.emptyState.value.title, '今天的小结需要人工核实')
assert.doesNotMatch(daily.emptyState.value.detail, /急救|信号|急诊/, 'The review state explains nothing and repeats no disclaimer')
assert.equal(daily.emptyState.value.action, null, 'review_required offers no generate action')
assert.equal(daily.heading.value, '每日小结')
dailyAction = async () => { throw new DailyApiError(5001, 'SYNTHETIC MESSAGE') }
await daily.load()
assert.equal(daily.state.value, 'missing', 'A missing report is an empty state, not an error')
assert.equal(daily.emptyState.value.action.label, '生成今日小结')
assert.equal(daily.error.value, '')
dailyAction = async () => clone(dailyReport)
daily.handleAction()
await settle()
assert.equal(dailyCalls.at(-1)[0], 'generate', 'The empty state action generates the first report')
assert.equal(daily.state.value, 'ready')
for (const [code, state, title] of [[5002, 'insufficient', '今天记录不足，先不生成小结'], [5003, 'review', '今天的小结需要人工核实'], [5004, 'invalid', '这次生成没有通过输入校验']]) {
  dailyAction = async () => { throw new DailyApiError(code, 'SYNTHETIC MESSAGE') }
  await daily.load()
  assert.equal(daily.state.value, state, `Code ${code} maps to its local empty state`)
  assert.equal(daily.emptyState.value.title, title)
  assert.equal(daily.emptyState.value.action, null)
  assert.equal(daily.error.value, '', `Code ${code} must not surface the server message`)
  assert.equal(daily.blocks.value.length, 0)
}
dailyAction = async () => clone({ ...dailyReport, report_date: daily.yesterday })
daily.selectDate(daily.yesterday)
await settle()
assert.equal(daily.selectedDate.value, daily.yesterday)
assert.deepEqual(Array.from(dailyCalls.at(-1)), ['get', daily.yesterday], 'Switching to yesterday reads that date')
assert.equal(daily.selectedDateLabel.value, '昨天')
dailyAction = async () => ({ ...clone(dailyReport), report_date: daily.yesterday, summary: { ...dailyReport.summary, title: '今天的小结' } })
await daily.load()
assert.equal(daily.heading.value, '昨天的小结', 'Viewing yesterday swaps 今天 for 昨天 in the title only')
assert.equal(daily.blocks.value[0].title, '昨天的主要发现', 'Section titles follow the selected date just like the heading')
assert.equal(daily.greeting.value, 'SYNTHETIC GREETING', 'The greeting stays verbatim from the backend')
dailyAction = async () => { throw new DailyApiError(5001, 'SYNTHETIC MESSAGE') }
await daily.load()
assert.equal(daily.state.value, 'missing')
assert.equal(daily.emptyState.value.title, '昨天还没有小结')
assert.equal(daily.emptyState.value.action?.label, '生成昨日小结', 'A historical day at or before today offers generation with date-aware copy')
dailyAction = async () => clone(dailyReport)
daily.handleAction()
await settle()
assert.deepEqual(Array.from(dailyCalls.at(-1)), ['generate', daily.yesterday], 'Generating a historical report uses the selected date')
assert.equal(daily.state.value, 'ready')
dailyAction = async () => { throw new Error('SYNTHETIC DAILY TRANSPORT') }
await daily.load()
assert.equal(daily.state.value, 'error')
assert.match(daily.error.value, /TRANSPORT/)
let releaseDaily
dailyAction = () => new Promise((resolve) => { releaseDaily = () => resolve(clone(dailyReport)) })
const pendingDaily = daily.load()
dailyWorkspace.auth.user = null; dailyWorkspace.auth.isLoggedIn = false
releaseDaily()
await pendingDaily
await settle()
assert.equal(daily.state.value, 'idle', 'A report that arrives after logout must not render')
assert.equal(daily.report.value, null)
dailyScope.stop()
assert.match(await renderComponent('QDailyReport', {}, {
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => ({ auth: { isLoggedIn: false }, activeTab: 'daily', accountOpen: false }) },
  '@/api/daily': {},
}), /登录后查看每日小结/)
const collapsedEvaluationHtml = await renderComponent('QSystemEvaluation', { open: false })
assert.doesNotMatch(collapsedEvaluationHtml, /系统评估/, 'Closed system evaluation must not render panel content')
const expandedEvaluationHtml = await renderComponent('QSystemEvaluation', { open: true })
assert.match(expandedEvaluationHtml, /澄清触发一致性/)
assert.match(expandedEvaluationHtml, /分诊一致性/)
assert.match(expandedEvaluationHtml, /科室一致性/)
assert.match(expandedEvaluationHtml, /70\.2%/)
assert.match(expandedEvaluationHtml, /97\.2%/)
assert.match(expandedEvaluationHtml, /86\.8%/)
assert.match(expandedEvaluationHtml, /99\.6%/)
assert.match(expandedEvaluationHtml, /75\.0%/)
assert.match(expandedEvaluationHtml, /151 对表述/, 'Every metric must show the denominator it is computed on')
assert.match(expandedEvaluationHtml, /1066\/1070 条候选保留/)
assert.match(expandedEvaluationHtml, /数据日期/, 'The panel must label the date as the data date')
const nullValueEvaluation = JSON.parse(readFileSync(new URL('data/system-evaluation.json', src), 'utf8'))
nullValueEvaluation.metrics[0].value = null
const nullValueHtml = await renderComponent('QSystemEvaluation', { open: true }, { '@/data/system-evaluation.json': { default: nullValueEvaluation } })
assert.match(nullValueHtml, /澄清触发一致性/)
assert.match(nullValueHtml, /—/, 'A metric with no denominator must render a dash instead of 0%')
assert.doesNotMatch(nullValueHtml, /70\.2%/)
const navApp = setup('pages/chat/index')
await navApp.store.initialize()
assert.deepEqual(Array.from(navApp.component.navigationTabs, (tab) => tab.id), ['chat', 'archive', 'plans', 'daily'], 'The mobile navigation must expose all four workspace tabs')
navApp.store.openWorkspace('daily')
await settle()
assert.equal(navApp.component.pageTitle.value, '每日小结')
assert.equal(navApp.routes.at(-1), '/pages/daily/index', 'Opening the daily tab must route to its page')
navApp.stop()
class Button { disabled = false; clicks = 0; hasAttribute() { return this.disabled } click() { this.clicks += 1 } }
const keyboard = loader({}, { HTMLElement: Button })('@/components/buttonKeyboard')
const control = new Button()
for (const key of ['Enter', ' ', 'Tab']) keyboard.activateButton({ key, currentTarget: control, preventDefault() {} })
control.disabled = true
keyboard.activateButton({ key: 'Enter', currentTarget: control, preventDefault() {} })
assert.equal(control.clicks, 2)
// —— 失败恢复与输入防丢失 ——
// 上限按码点算：500 个 emoji（1000 个 UTF-16 单元）可以发，501 个一个请求都不发、原文留在输入框
const emoji = (count) => '😀'.repeat(count)
const boundaryComposerHtml = (value) => renderComponent('QComposer', { modelValue: value, consultation: true })
const composer500 = await boundaryComposerHtml(emoji(500))
assert.match(composer500, /500 \/ 500/, 'The counter counts code points, not UTF-16 units')
assert.doesNotMatch(composer500, /请将内容缩短到/, '500 code points are allowed')
const composer501 = await boundaryComposerHtml(emoji(501))
assert.match(composer501, /请将内容缩短到 500 字以内/, '501 code points are refused with the limit copy')
assert.match(composer501, /class="send-button"[^>]*disabled/, 'An over-limit input cannot be sent')
const overLimit = setup('pages/chat/index')
await overLimit.store.initialize()
overLimit.store.draft = emoji(500)
overLimit.store.sendMessage()
await settle()
assert.equal(overLimit.creations.length, 1, 'A 500-code-point complaint must reach the network')
assert.equal(Array.from(overLimit.creations[0].complaint).length, 500)
assert.equal(overLimit.store.error, '')
overLimit.stop()
const overLimitStop = setup('pages/chat/index')
await overLimitStop.store.initialize()
overLimitStop.store.draft = emoji(501)
overLimitStop.store.sendMessage()
// The composer clears the last error once the draft changes again, so read the refusal while it is fresh.
assert.match(overLimitStop.store.error, /请将内容缩短到 500 字以内/, 'A 501-code-point complaint is refused with the limit copy')
await settle()
assert.equal(overLimitStop.creations.length, 0, 'A 501-code-point complaint must not reach the network')
assert.equal(overLimitStop.store.messages.length, 0)
assert.equal(overLimitStop.store.draft, emoji(501), 'The over-limit text stays in the composer')
overLimitStop.stop()

// 输入提示跟着输入走：改字就撤掉，不会一直挂到下次发送
const emptyNotice = setup('pages/chat/index')
await emptyNotice.store.initialize()
emptyNotice.store.sendMessage()
await settle()
assert.equal(emptyNotice.store.error, '请先填写要描述的内容。')
assert.equal(emptyNotice.creations.length, 0)
emptyNotice.store.draft = '头'
await settle()
assert.equal(emptyNotice.store.error, '', 'Typing clears the empty-input notice instead of keeping it until the next send')
emptyNotice.stop()

// 追问回答同样按码点算，超限时保留输入、不发请求
const answerLimit = setup('pages/chat/index')
await answerLimit.store.initialize()
answerLimit.store.draft = 'SYNTHETIC COMPLAINT'
answerLimit.store.sendMessage()
await settle()
assert.equal(answerLimit.store.pendingQuestion.question_id, 'q1')
answerLimit.store.answerText = emoji(500)
await answerLimit.store.submitAnswer('answer')
await settle()
assert.equal(answerLimit.answers.length, 1, 'A 500-code-point clarifying answer must reach the network')
assert.equal(Array.from(answerLimit.answers[0].answer.text).length, 500)
answerLimit.store.answerText = emoji(501)
answerLimit.store.submitAnswer('answer')
assert.match(answerLimit.store.error, /请将内容缩短到 500 字以内/, 'A 501-code-point answer is refused with the limit copy')
await settle()
assert.equal(answerLimit.answers.length, 1, 'A 501-code-point answer must not reach the network')
assert.equal(answerLimit.store.answerText, emoji(501), 'The over-limit answer stays in the input')
assert.match(await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => answerLimit.store } }), /请将内容缩短到 500 字以内/, 'The clarify card surfaces the limit copy next to the answer input')
answerLimit.store.answerText = 'SYNTHETIC SHORTER ANSWER'
await settle()
assert.equal(answerLimit.store.error, '', 'Editing the answer clears the limit notice instead of keeping it until the next send')
answerLimit.stop()

// 结果后补充同样按码点算
const supplementLimit = setup('pages/chat/index')
await supplementLimit.store.initialize()
supplementLimit.store.draft = 'SYNTHETIC COMPLAINT'
supplementLimit.store.sendMessage()
await settle()
supplementLimit.store.pendingQuestion = null
supplementLimit.store.draft = emoji(500)
supplementLimit.store.sendMessage()
await settle()
assert.equal(supplementLimit.answers.at(-1).answer.question_id, null, 'A post-result answer goes out as a supplement')
assert.equal(Array.from(supplementLimit.answers.at(-1).answer.text).length, 500, 'A 500-code-point supplement must reach the network')
assert.equal(supplementLimit.store.error, '')
const supplementCount = supplementLimit.answers.length
supplementLimit.store.draft = emoji(501)
supplementLimit.store.sendMessage()
await settle()
assert.equal(supplementLimit.answers.length, supplementCount, 'A 501-code-point supplement must not reach the network')
assert.equal(supplementLimit.store.draft, emoji(501), 'The over-limit supplement stays in the composer')
supplementLimit.stop()

// 历史里的失败问诊：重开显示失败卡＋两个动作，重试原问诊只复用同一条 episode
const failedHistory = setup('pages/chat/index', { failedEpisode: true })
await failedHistory.store.initialize()
assert.equal(await failedHistory.store.openConversation('71'), true)
await settle()
assert.equal(failedHistory.store.failed, true, 'A stored failed episode reopens as failed')
const failedHistoryHtml = await renderComponent('QConsultationFlow', {}, { '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => failedHistory.store } })
assert.match(failedHistoryHtml, /本轮问诊未能完成/, 'The card names the failure')
assert.match(failedHistoryHtml, /重试原问诊/, 'Reopening a failed episode offers the same-episode retry')
assert.match(failedHistoryHtml, /修改后新建问诊/, 'Reopening a failed episode offers edit-then-create')
assert.match(failedHistoryHtml, /SYNTHETIC FAILED TURN/, 'The card shows what was submitted last')
await failedHistory.store.retry()
await settle()
assert.deepEqual(Array.from(failedHistory.retries, (item) => item.id), [71], 'Retrying a failed episode re-POSTs that episode')
assert.equal(failedHistory.creations.length, 0, 'Retrying a failed episode must not create another one')
assert.equal(failedHistory.store.result, null)
failedHistory.stop()

// 建流后终态落库为 failed：停在失败态，重试复用同一条，改描述才新建（新幂等键、旧记录原样）
const generatingDetail = { ...clone(detail), clarify: null, episode: { ...clone(detail).episode, status: 'generating' } }
const failedDetail = { ...clone(detail), clarify: null, turns: [{ kind: 'clarify', question: 'SYNTHETIC QUESTION', action: 'answer', text: 'SYNTHETIC FAILED TURN' }], episode: { ...clone(detail).episode, status: 'failed' } }
const failedRun = setup('pages/chat/index', { detailQueue: [generatingDetail, failedDetail] })
await failedRun.store.initialize()
failedRun.store.draft = 'SYNTHETIC FAILED COMPLAINT'
failedRun.store.sendMessage()
await settle()
assert.equal(failedRun.store.waitingForDetail, true, 'A status still generating shows the unconfirmed card until the recheck lands')
await new Promise((resolve) => setTimeout(resolve, 400))
await settle()
assert.equal(failedRun.store.failed, true, 'A stream that dies before the terminal write still settles on failed')
assert.equal(failedRun.store.waitingForDetail, false)
assert.equal(failedRun.store.streamActive, false)
assert.equal(failedRun.store.draft, 'SYNTHETIC FAILED COMPLAINT', 'The typed complaint survives a failed run')
assert.equal(failedRun.store.messages.length, 1, 'The unsent complaint stays as the only bubble')
const failedKey = failedRun.creations[0].key
failedRun.store.editReplacement()
assert.equal(failedRun.store.replacementDraft, 'SYNTHETIC FAILED COMPLAINT', 'The replacement composer starts from the failed complaint')
failedRun.store.replacementDraft = 'SYNTHETIC FAILED COMPLAINT, REWRITTEN'
failedRun.store.sendReplacement()
await settle()
assert.equal(failedRun.creations.length, 2, 'Editing the description creates a new episode')
assert.notEqual(failedRun.creations[1].key, failedKey, 'A rewritten complaint takes a fresh idempotency key: the old key would return the failed episode')
assert.equal(failedRun.creations[1].complaint, 'SYNTHETIC FAILED COMPLAINT, REWRITTEN')
assert.deepEqual(failedRun.creations[0], { complaint: 'SYNTHETIC FAILED COMPLAINT', key: failedKey }, 'The failed record keeps its own text and key')
failedRun.stop()

// 未入账的回答：气泡撤回、输入保留、同一条问题可以接着答
const unrecorded = setup('pages/chat/index', { dropTurn: true })
await unrecorded.store.initialize()
unrecorded.store.draft = 'SYNTHETIC COMPLAINT'
unrecorded.store.sendMessage()
await settle()
unrecorded.store.answerText = 'SYNTHETIC UNRECORDED ANSWER'
await unrecorded.store.submitAnswer('answer')
assert.match(unrecorded.store.error, /本次内容未提交/, 'An answer the backend did not record is reported as unsubmitted')
assert.equal(unrecorded.store.answerText, 'SYNTHETIC UNRECORDED ANSWER', 'The unrecorded answer stays in the input')
unrecorded.store.answerText = 'SYNTHETIC UNRECORDED ANSWER EDITED'
await settle()
assert.match(unrecorded.store.error, /本次内容未提交/, 'Editing the input keeps a retryable failure on screen')
assert.equal(unrecorded.store.pendingQuestion?.question_id, 'q1', 'The same question stays answerable')
assert.deepEqual(Array.from(unrecorded.store.messages, (item) => `${item.role}:${item.content}`), ['user:SYNTHETIC COMPLAINT'], 'The unrecorded bubble is withdrawn so the transcript does not lie')
unrecorded.keepTurn()
await unrecorded.store.submitAnswer('answer')
await settle()
assert.equal(unrecorded.answers.length, 2, 'The retained input can be submitted again')
assert.equal(unrecorded.store.error, '')
assert.equal(unrecorded.store.answerText, '', 'A recorded answer clears the input')
unrecorded.stop()

// 慢流：终态未落库时保持待确认，收敛后再展示结果
const savedDetail = { ...clone(detail), clarify: null, episode: { ...clone(detail).episode, status: 'saved', saved_at: '2026-11-22 10:00:00' } }
const slowReconcile = setup('pages/chat/index', { detailQueue: [generatingDetail, savedDetail] })
await slowReconcile.store.initialize()
slowReconcile.store.draft = 'SYNTHETIC SLOW STREAM'
slowReconcile.store.sendMessage()
await settle()
assert.equal(slowReconcile.store.waitingForDetail, true, 'A poll that only sees generating keeps the unconfirmed card')
await new Promise((resolve) => setTimeout(resolve, 400))
await settle()
assert.equal(slowReconcile.store.waitingForDetail, false, 'The recheck settles once the terminal state lands')
assert.equal(slowReconcile.store.streamActive, false)
assert.equal(slowReconcile.store.failed, false)
assert.ok(slowReconcile.store.result, 'The settlement publishes the result')
assert.equal(slowReconcile.store.messages.length, 1)
slowReconcile.stop()

// 慢流：离开后迟到的事件不得写进新会话
const abandoned = setup('pages/chat/index', { slowCreate: true })
await abandoned.store.initialize()
abandoned.store.draft = 'SYNTHETIC ABANDONED'
abandoned.store.sendMessage()
await settle()
assert.equal(abandoned.store.streamActive, true, 'The create stream is still open')
assert.equal(abandoned.store.episodeId, 71)
abandoned.store.newConversation()
abandoned.emitLate({ event: 'question', data: { episode_id: 71, question_id: 'q9', purpose: 'duration', text: 'LATE QUESTION', can_skip: true } })
abandoned.emitLate({ event: 'notice', data: { episode_id: 71, kind: 'no_conclusion', text: 'LATE NOTICE' } })
abandoned.emitLate({ event: 'safety', data: { episode_id: 71, kind: 'crisis', rule_ids: ['LATE'], version: 1, copy: ['LATE COPY'] } })
await settle()
assert.equal(abandoned.store.pendingQuestion, null, 'A late question must not open on the new session')
assert.equal(abandoned.store.notice, null, 'A late notice must not land on the new session')
assert.equal(abandoned.store.safety, null, 'A late safety event must not land on the new session')
assert.equal(abandoned.store.messages.length, 0)
abandoned.releaseSlow()
await settle()
assert.equal(abandoned.store.messages.length, 0, 'Finishing the abandoned stream must not touch the new session')
assert.equal(abandoned.store.episodeId, null)
assert.equal(abandoned.store.pendingQuestion, null)
abandoned.stop()

// 读屏播报：阶段文本优先，其次通知，最后是保存结果；正文不参与播报
const announce = setup('pages/chat/index', { slowCreate: true })
await announce.store.initialize()
assert.equal(announce.store.announcement, '', 'Nothing is announced before a run starts')
announce.store.draft = 'SYNTHETIC ANNOUNCE'
announce.store.sendMessage()
await settle()
assert.equal(announce.store.stage, 'SYNTHETIC stage')
assert.equal(announce.store.announcement, 'SYNTHETIC stage', 'The stage text wins while a run is open')
assert.equal(announce.store.streamActive, true, 'An open stream drives aria-busy')
announce.store.notice = { kind: 'synthetic', text: 'SYNTHETIC NOTICE' }
assert.equal(announce.store.announcement, 'SYNTHETIC stage', 'A notice never replaces an active stage')
announce.store.stage = ''
assert.equal(announce.store.announcement, 'SYNTHETIC NOTICE', 'The notice is announced once the stage clears')
announce.store.notice = null
assert.equal(announce.store.announcement, '', 'An empty notice falls back to nothing')
announce.releaseSlow()
await settle()
announce.store.detail = savedDetail
assert.equal(announce.store.saved, true)
assert.equal(announce.store.announcement, '已保存至健康档案', 'A saved episode is announced once nothing else speaks')
announce.stop()

// 清空→重建→可发送：清空后不重建已删数据，重建入口把光标落到基础资料表单，保存后能重新开始问诊
const panelCalls = { cleared: 0, profile: [] }
const rebuildAuth = vue.reactive({ user: { id: 1, phone: 'SYNTHETIC' }, isLoggedIn: true, loading: false, updateProfileComplete() {}, clearLocalSession() {}, logout: async () => {} })
const clearedProfile = { ...clone(profile), birth_date: null, sex: null, age_years: null, required_missing: ['birth_date', 'sex'] }
const editorForm = vue.ref({ name: '', birth_date: '', sex: '', city_code: null, city_name: '', conditions: '', allergies: '', condition_note: '', allergy_note: '', conditionState: 0, allergyState: 0 })
const editorFake = {
  form: editorForm, measurements: vue.ref({ height_cm: '', weight_kg: '' }), measurementsLoaded: vue.ref(true),
  busy: vue.ref(false), error: vue.ref(''), notice: vue.ref(''), editing: vue.ref(false),
  savedMeasurements: { height_cm: '', weight_kg: '' }, dirty: false,
  hydrate(value) { editorForm.value = { ...editorForm.value, name: value?.name || '', birth_date: value?.birth_date || '', sex: value?.sex || '', city_code: value?.city_code || null, city_name: value?.city_name || '' } },
  hydrateMeasurements() {}, accept() { editorFake.dirty = false }, acceptMeasurement() {}, reset() { editorForm.value = { ...editorForm.value, name: '', birth_date: '', sex: '', conditions: '', allergies: '', condition_note: '', allergy_note: '', conditionState: 0, allergyState: 0 } },
}
const panelWorkspace = setup('pages/chat/index')
panelWorkspace.setProfile(clearedProfile)
await panelWorkspace.store.initialize()
await panelWorkspace.store.initialize(true)
assert.equal(panelWorkspace.store.readyToSend, false, 'A cleared account cannot start a consult')
panelWorkspace.store.draft = 'SYNTHETIC BEFORE REBUILD'
assert.equal(panelWorkspace.store.sendMessage(), false, 'A cleared account gets the profile prompt instead of a request')
assert.equal(panelWorkspace.creations.length, 0)
const panelUni = { showModal: (options) => options.success({ confirm: true }), navigateTo() {}, setClipboardData() {}, getStorageSync: baseUni.getStorageSync }
function mountAccountPanel() {
  const modules = loader({
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
    '@/stores/auth': { useAuthStore: () => rebuildAuth },
    '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => panelWorkspace.store },
    '@/stores/profileDraft': { useProfileDraftStore: () => editorFake },
    '@/api/profile': { updateProfile: async (body) => { panelCalls.profile.push(body); return { ...clearedProfile, ...body, required_missing: [], age_years: 26 } } },
    '@/api/account': { clearAccountData: async () => { panelCalls.cleared += 1 }, deleteAccount: async () => {}, exportAccountData: async () => ({ url: '/api/export/synthetic', expires_at: 'SYNTHETIC' }) },
    '@/api/health': { getConsentRecord: async () => null, saveVital: async () => ({}) },
    '@/api/archive': { getArchiveOverview: async () => ({ vitals: [] }) },
    '@/api/meta': { getPrivacyMeta: async () => ({ current_version: 1 }) },
    '@/request': { getApiBaseUrl: () => 'http://localhost:8000/api' },
  }, { uni: panelUni })
  const scope = vue.effectScope()
  return scope.run(() => modules('@/components/QAccountPanel.vue').default.setup({}, { expose() {} }))
}
const panelComponent = mountAccountPanel()
assert.equal(panelComponent.rebuildPending.value, false, 'A freshly opened panel does not claim the data was cleared')
panelComponent.confirmation.value = '删除'
panelComponent.confirmDestruction(false)
await settle()
assert.equal(panelCalls.cleared, 1, 'Clearing health data calls the account API once')
assert.equal(panelComponent.rebuildPending.value, true, 'A successful clear offers the rebuild entry')
assert.equal(panelComponent.error.value, '', 'A successful clear leaves no error behind')
assert.equal(panelCalls.profile.length, 0, 'Clearing must not recreate a profile from the deleted data')
assert.equal(panelWorkspace.store.readyToSend, false)
panelComponent.startRebuild()
assert.equal(panelComponent.rebuildPending.value, false, 'The entry hands over to the existing profile form')
assert.equal(panelComponent.editing.value, true, 'The rebuild entry opens the existing profile form')
await settle()
assert.equal(panelComponent.nameFocused.value, true, 'The rebuild entry focuses the profile form')
editorForm.value.birth_date = '2000-01-02'
editorForm.value.sex = 'undisclosed'
panelComponent.saveProfile()
await settle()
assert.equal(panelCalls.profile.length, 1, 'Rebuilding saves through the existing profile endpoint')
assert.equal(JSON.stringify(panelCalls.profile[0]), JSON.stringify({ name: 'SYNTHETIC USER', birth_date: '2000-01-02', sex: 'undisclosed', city_code: null, city_name: null, conditions: null, allergies: null, condition_note: '', allergy_note: '' }), 'Rebuilding sends only the fields the profile form owns')
assert.equal(panelWorkspace.store.readyToSend, true, 'Saved basics make the account able to start a consult again')
panelWorkspace.store.draft = 'SYNTHETIC AFTER REBUILD'
assert.equal(panelWorkspace.store.sendMessage(), true, 'After rebuilding basics the account can send a complaint again')
await settle()
assert.equal(panelWorkspace.creations.at(-1).complaint, 'SYNTHETIC AFTER REBUILD')
panelWorkspace.stop()

// 老账号升版后重新同意：outdated 渲染 banner，双击只发一次 POST，成功后 banner 消退
let consentState = { current_version: '2026-12-07', consented_version: '2026-11-01', consented_at: '2026-11-20 10:00:00', outdated: true }
const reconsentCalls = []
let consentReads = 0
const reconsentAuth = vue.reactive({ user: { id: 88 }, isLoggedIn: true, loading: false, updateProfileComplete() {}, clearLocalSession() {}, logout: async () => {} })
const reconsentWorkspace = vue.reactive({ patientProfile: clone(clearedProfile), initialized: true, error: '', accountOpen: true })
const reconsentModules = loader({
  vue: { ...vue, onMounted() {}, onUnmounted() {} },
  '@/stores/auth': { useAuthStore: () => reconsentAuth },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => reconsentWorkspace },
  '@/stores/profileDraft': { useProfileDraftStore: () => editorFake },
  '@/api/profile': { updateProfile: async (body) => ({ ...clearedProfile, ...body, required_missing: [] }) },
  '@/api/account': { clearAccountData: async () => {}, deleteAccount: async () => {}, exportAccountData: async () => ({ url: '/api/export/synthetic', expires_at: 'SYNTHETIC' }) },
  '@/api/health': {
    getConsentRecord: async () => { consentReads += 1; return consentState },
    acceptConsentVersion: async (version) => { reconsentCalls.push(version); consentState = { ...consentState, consented_version: version, outdated: false }; return consentState },
    saveVital: async () => ({}),
  },
  '@/api/archive': { getArchiveOverview: async () => ({ vitals: [] }) },
  '@/api/meta': { getPrivacyMeta: async () => ({ current_version: '2026-12-07' }) },
  '@/request': { getApiBaseUrl: () => 'http://localhost:8000/api' },
}, { uni: panelUni })
const reconsentScope = vue.effectScope()
const reconsentPanel = reconsentScope.run(() => reconsentModules('@/components/QAccountPanel.vue').default.setup({}, { expose() {} }))
await reconsentPanel.loadConsent()
assert.equal(reconsentPanel.consent.value.outdated, true, 'An upgraded account starts with an outdated consent')
reconsentPanel.reconsent()
reconsentPanel.reconsent()
await settle()
assert.equal(reconsentCalls.length, 1, 'A double click must send only one consent request')
assert.equal(reconsentCalls[0], '2026-12-07', 'The reconsent request carries the current version')
assert.equal(reconsentPanel.consent.value.outdated, false, 'A successful reconsent clears the banner')
assert.equal(consentReads, 2, 'A successful reconsent re-reads the consent record once')
reconsentScope.stop()
const shellSource = h5(readFileSync(new URL('components/QWorkspace.vue', src), 'utf8'))
assert.match(shellSource, /v-if="!store\.auth\.isLoggedIn" class="composer-footnote"/, 'The save hint belongs to the logged-out state')
assert.equal(shellSource.match(/role="main"/g).length, 2, 'The shell marks exactly two main containers, one per view')
assert.match(shellSource, /class="landing-main" role="main"/, 'The landing view owns main')
assert.match(shellSource, /class="workspace-main" role="main"/, 'The workspace view owns main')
assert.equal(shellSource.match(/role="navigation"/g).length, 2, 'The sidebar and the mobile bar are both navigation')
assert.match(shellSource, /class="sidebar" role="navigation"/, 'The sidebar is navigation')
assert.match(shellSource, /class="mobile-nav" role="navigation" aria-label="主要导航"/, 'The mobile bar keeps its name')
assert.match(shellSource, /<text role="status" aria-live="polite">\{\{ savedLine \}\}<\/text>/, 'The saved line is announced as a status update')
// 常驻播报区：不在任何 v-if 里，属性写死，正文不逐字播报
const liveRegion = shellSource.match(/<view[^>]*class="sr-only"[^>]*>/)[0]
assert.match(liveRegion, /aria-live="polite" aria-atomic="true"/, 'The announcement region is polite and atomic')
assert.doesNotMatch(liveRegion, /v-if|v-show|v-for/, 'The announcement region is always present, never gated')
assert.match(shellSource, /<view class="sr-only"[^>]*>\{\{ store\.announcement \}\}<\/view>/, 'The region renders the store announcement')
assert.match(shellSource, /class="messages-scroll"[^>]*:aria-busy="store\.streamActive \? 'true' : 'false'"/, 'The transcript marks itself busy while a stream is open')
// 所有已有的 status/alert 节点都带上对应的 aria-live
for (const file of readdirSync(new URL('components/', src)).filter((name) => name.endsWith('.vue'))) {
  const source = h5(readFileSync(new URL(`components/${file}`, src), 'utf8'))
  for (const node of source.match(/<[a-z-]+[^>]*role="(?:status|alert)"[^>]*>/g) ?? []) {
    const ready = node.includes('role="alert"') ? /aria-live="assertive"/ : /aria-live="polite"/
    assert.match(node, ready, `${file}: ${node.trim()} must declare its aria-live`)
  }
}
assert.equal(shellSource.match(/role="heading" aria-level="1"/g).length, 2, 'Each view title is a level-one heading')
for (const view of ['QLiveArchive', 'QLivePlans', 'QDailyReport']) {
  assert.match(h5(readFileSync(new URL(`components/${view}.vue`, src), 'utf8')), /class="live-title" role="heading" aria-level="1"/, `${view} marks its title as a level-one heading`)
}
assert.match(h5(readFileSync(new URL('pages/privacy/index.vue', src), 'utf8')), /class="live-title" role="heading" aria-level="1"/, 'The policy page marks its title as a level-one heading')
const shellStubs = {}
for (const name of ['QIcon', 'QBrandMark', 'QComposer', 'QHealthArchive', 'QHealthPlans', 'QDailyReport', 'QAccountPanel', 'QEpisodeReview', 'QSystemEvaluation', 'QConsultationFlow', 'QMessageTransition']) shellStubs[`@/components/${name}.vue`] = { default: { render: () => null } }
const shellView = (patch) => vue.reactive({ screen: 'landing', activeTab: 'chat', auth: { isLoggedIn: false, user: null }, draft: '', messages: [], pending: false, error: '', saved: false, activeConversation: null, recentConversations: [], accountOpen: false, stage: '', result: null, detail: null, followUpReminder: null, noConclusionText: '', announcement: '', streamActive: false, carryCases: true, caseReceipt: [], ...patch })
const renderShell = (patch) => renderComponent('QWorkspace', {}, { ...shellStubs, pinia: { ...pinia, storeToRefs: vue.toRefs }, '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => shellView(patch) } })
const landingGuest = await renderShell({ screen: 'landing' })
assert.equal(landingGuest.match(/role="main"/g).length, 1, 'The landing view renders a single main landmark')
assert.equal(landingGuest.match(/role="navigation"/g)?.length ?? 0, 0, 'The landing view has no navigation landmark')
assert.equal(landingGuest.match(/aria-level="1"/g).length, 1, 'The landing view has one level-one heading')
assert.match(landingGuest, /登录后可保存咨询记录/, 'A guest is told the conversation is not saved yet')
assert.doesNotMatch(await renderShell({ screen: 'landing', auth: { isLoggedIn: true, user: { id: 1 } } }), /登录后可保存咨询记录/, 'A signed-in account is not told to log in')
const workspaceChat = await renderShell({ screen: 'workspace', activeTab: 'chat', auth: { isLoggedIn: true, user: { id: 1 } } })
assert.equal(workspaceChat.match(/role="main"/g).length, 1, 'The workspace renders a single main landmark')
assert.equal(workspaceChat.match(/role="navigation"/g).length, 2, 'The workspace offers the sidebar and the mobile bar')
assert.equal(workspaceChat.match(/aria-level="1"/g).length, 1, 'The workspace has one level-one heading')
assert.doesNotMatch(workspaceChat, /你好，我是/, 'The landing copy never renders next to the workspace')
const syntheticThread = [{ id: 1, role: 'user', content: 'SYNTHETIC THREAD' }]
const idleShell = await renderShell({ screen: 'workspace', activeTab: 'chat', auth: { isLoggedIn: true, user: { id: 1 } }, messages: syntheticThread, announcement: 'SYNTHETIC ANNOUNCEMENT' })
assert.match(idleShell, /class="sr-only" aria-live="polite" aria-atomic="true">SYNTHETIC ANNOUNCEMENT</, 'The rendered shell publishes the announcement text')
assert.match(idleShell, /aria-busy="false"/, 'An idle transcript is not busy')
assert.match(await renderShell({ screen: 'landing', announcement: 'SYNTHETIC ANNOUNCEMENT' }), /class="sr-only" aria-live="polite" aria-atomic="true">SYNTHETIC ANNOUNCEMENT</, 'The landing view keeps the same always-on region')
assert.match(await renderShell({ screen: 'workspace', activeTab: 'chat', auth: { isLoggedIn: true, user: { id: 1 } }, messages: syntheticThread, streamActive: true }), /aria-busy="true"/, 'An open stream marks the transcript busy')

// 城市入口进 Tab 序列；生日/性别由 uni 的 picker 包住，触发 view 用同一手法（既往/过敏仍按现状，见批次报告）
assert.match(citySource, /<view class="live-select" tabindex="0" role="button" aria-haspopup="listbox" @keydown="activateButton">/, 'The city trigger is a focusable button that opens a listbox')
assert.match(accountSource, /<picker mode="date"[^>]*><view class="live-select" tabindex="0" role="button" aria-haspopup="listbox" :aria-label="`出生日期：/, 'The birthday trigger is a focusable button named by its field')
assert.match(accountSource, /<picker :range="sexLabels"[^>]*><view class="live-select" tabindex="0" role="button" aria-haspopup="listbox" :aria-label="`性别：/, 'The sex trigger is a focusable button named by its field')
// 趋势三段平铺没有表头：每段自带类型词
assert.match(vitalSource, /<text>血压 \{\{ point\.systolic \}\}\/\{\{ point\.diastolic \}\} mmHg<\/text>/, 'The blood-pressure trend names its type')
assert.match(vitalSource, /<text>体重 \{\{ point\.weight_kg \}\} kg<\/text>/, 'The weight trend names its type')
assert.match(vitalSource, /<text>分诊 \{\{ triageLabel\(point\.triage\) \}\}<\/text>/, 'The triage trend names its type')
// 统计口径写在标签上：90 天计数含未完成问诊，趋势只画已归档问诊
assert.match(vitalSource, /<text class="live-muted">近 90 天问诊记录（含未完成）<\/text>/, 'The 90-day count says it includes unfinished records')
assert.match(vitalSource, /<text class="live-subtitle">近 \{\{ trendDays\[trendDayIndex\] \}\} 天已归档问诊<\/text>/, 'The trend title names archived visits only')
assert.match(vitalSource, /<view v-else-if="loading" class="live-muted" role="status" aria-live="polite">正在读取档案概要…<\/view>/, 'An empty overview while loading says it is reading instead of rendering a blank card')
// 按钮文字必须是被插入那句话的简称：用同一串字，标题承诺的动作不能超出“只填不发送”
const inOrder = (needle, haystack) => { let at = 0; for (const char of needle) { at = haystack.indexOf(char, at); if (at < 0) return false; at += 1 } return true }
const promptChips = [...shellSource.matchAll(/\{ title: '([^']+)', content: '([^']+)' \}/g)]
assert.equal(promptChips.length, 3, 'The empty chat still offers three starting sentences')
for (const [, title, content] of promptChips) assert.ok(inOrder(title, content), `The chip "${title}" is worded from the sentence it inserts`)
// 离开输入区时，字数提示不该留到档案页/计划页上
const noticeNav = setup('pages/index/index')
await noticeNav.store.initialize()
noticeNav.store.draft = 'A'.repeat(501)
assert.equal(noticeNav.store.sendMessage(), false, 'An over-long draft is refused')
assert.equal(noticeNav.store.error, '请将内容缩短到 500 字以内。')
noticeNav.store.openWorkspace('archive')
assert.equal(noticeNav.store.error, '', 'Switching panes clears the input-length hint')
noticeNav.stop()

const maskMatch = accountSource.match(/auth\.user\.phone\.replace\((\/\^.*?\/), '([^']+)'\)/)
assert.ok(maskMatch, 'The account header masks the phone number in the template')
assert.equal('13800000091'.replace(new RegExp(maskMatch[1].slice(1, -1)), maskMatch[2]), '138****0091', 'A stored phone renders as 138****0091')
assert.match(accountSource, /<label id="account-phone-label" class="live-label" for="account-phone">手机号<\/label>/, 'The phone label carries the id the control will point at')
assert.match(accountSource, /<label id="account-password-label" class="live-label password-label" for="account-password">密码<\/label>/, 'The password label carries the id the control will point at')
assert.match(accountSource, /setAttribute\('aria-labelledby', `\$\{wrapper\.id\}-label`\)/, 'H5 injects the label name onto the inner control')

// ---- 携带病例胶囊（issue #108）：默认开，开=省略 case_ids 让后端自动取，关=空列表明确不带 ----
// 原先独立的开关组件已并进 composer；源码里不能再有它的任何引用
const componentFiles = readdirSync(new URL('components/', src)).filter((name) => name.endsWith('.vue'))
assert.ok(!componentFiles.includes('QCaseSwitch.vue'), 'The standalone carry switch component is deleted')
for (const file of componentFiles) assert.doesNotMatch(h5(readFileSync(new URL(`components/${file}`, src), 'utf8')), /QCaseSwitch|case-switch/, `${file} still references the deleted carry switch`)
assert.match(workspaceSource, /const carryPillVisible = computed\(\(\) => store\.carryCasesAvailable && \(!store\.episodeId \|\| store\.editingReplacement\)\)/, 'The pill shows only before the episode exists, or while a replacement complaint is being written')
assert.match(workspaceSource, /:carry-cases-available="carryPillVisible"/, 'The workspace composers gate the pill on that condition')
assert.doesNotMatch(workspaceSource, /:carry-cases-available="store\.carryCasesAvailable"/, 'No workspace composer renders the pill off the raw availability flag')
const consultationFlowSource = h5(readFileSync(new URL('components/QConsultationFlow.vue', src), 'utf8'))
assert.match(consultationFlowSource, /:carry-cases="workspace\.carryCases"[^>]*:carry-cases-available="workspace\.carryCasesAvailable"[^>]*@toggle-carry-cases="workspace\.toggleCarryCases"/, 'The replacement composer always offers the pill')
assert.doesNotMatch(workspaceChat, /携带我的健康档案|携带我的病历数据/, 'The composed chat page keeps no old carry copy of its own')
// 后端没开启携带能力：胶囊根本不渲染，不摆一个开着却什么都不带的控件
const casePillHidden = await renderComponent('QComposer', { modelValue: '', carryCasesAvailable: false, carryCases: true })
assert.doesNotMatch(casePillHidden, /病历数据/, 'An unavailable deployment renders no carry pill at all')
assert.doesNotMatch(casePillHidden, /role="switch"/, 'No carry control is left behind without the capability')
// 可用且开着：读屏听到 checked，视觉靠高亮类名
const casePillOn = await renderComponent('QComposer', { modelValue: '', carryCasesAvailable: true, carryCases: true })
assert.match(casePillOn, /role="switch"[^>]*aria-checked="true"/, 'A carrying pill is announced as checked')
assert.match(casePillOn, /case-pill-on/, 'Carrying is visually highlighted')
assert.match(casePillOn, /aria-label="携带我的病历数据"/, 'The pill keeps the full switch name for assistive technology')
// 可用但关着：仅剩下白底静默态
const casePillOff = await renderComponent('QComposer', { modelValue: '', carryCasesAvailable: true, carryCases: false })
assert.match(casePillOff, /role="switch"[^>]*aria-checked="false"/, 'Turning carry off is announced as unchecked')
assert.doesNotMatch(casePillOff, /case-pill-on/, 'The unchecked pill drops the highlight class')
// 已建出问诊的对话里胶囊不渲染：那里 toggleCarryCases 只翻 ref，改不了这一次问诊
const realComposer = { default: compileComponent('QComposer') }
const renderChatShell = (patch) => renderComponent('QWorkspace', {}, {
  ...shellStubs,
  '@/components/QComposer.vue': realComposer,
  pinia: { ...pinia, storeToRefs: vue.toRefs },
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => shellView(patch) },
})
const chatBeforeEpisode = await renderChatShell({ screen: 'workspace', activeTab: 'chat', auth: { isLoggedIn: true, user: { id: 1 } }, carryCasesAvailable: true })
assert.match(chatBeforeEpisode, /case-pill/, 'A chat without an episode yet offers the pill')
const chatAfterEpisode = await renderChatShell({ screen: 'workspace', activeTab: 'chat', auth: { isLoggedIn: true, user: { id: 1 } }, carryCasesAvailable: true, episodeId: 501, messages: [{ id: 1, role: 'user', content: 'SYNTHETIC COMPLAINT' }] })
assert.match(chatAfterEpisode, /conversation-composer[\s\S]*composer-wrap/, 'The existing conversation still renders its reply composer')
assert.doesNotMatch(chatAfterEpisode, /case-pill/, 'An existing conversation hides the pill')
const replacementFlow = await renderComponent('QConsultationFlow', {}, {
  '@/components/QComposer.vue': realComposer,
  '@/stores/liveWorkspace': { useLiveWorkspaceStore: () => shellView({ editingReplacement: true, carryCases: true, carryCasesAvailable: true, replacementDraft: '' }) },
})
assert.match(replacementFlow, /case-pill/, 'Writing a replacement complaint offers the pill again')
// 落地页是很多人的第一次输入：同样给胶囊，否则默认携带就成了替用户做的决定
assert.match(workspaceSource, /class="landing-composer"[\s\S]{0,400}?:carry-cases-available="carryPillVisible"/, 'The landing composer gates the pill on the same condition')
const landingCarry = await renderChatShell({ screen: 'landing', auth: { isLoggedIn: true, user: { id: 1 } }, carryCasesAvailable: true })
assert.match(landingCarry, /class="landing-composer"[\s\S]*?case-pill/, 'The landing composer offers the pill')
const landingNoCarry = await renderChatShell({ screen: 'landing', auth: { isLoggedIn: true, user: { id: 1 } }, carryCasesAvailable: false })
assert.doesNotMatch(landingNoCarry, /case-pill/, 'The landing composer drops the pill when the deployment disables carrying')

// 请求体：undefined 省略 case_ids，空数组是「明确不带」（docs/api.md 2.9）
const streamedBodies = []
const caseApi = loader({
  '@/request': { request: async () => ({}) },
  '@/request/sse': { streamSse: async (options, onEvent) => { streamedBodies.push(options); onEvent({ event: 'done', data: {} }) } },
})('@/api/episodes')
await caseApi.createEpisodeStream('SYNTHETIC COMPLAINT', () => {}, '110000', 'SYNTHETIC-KEY', undefined)
assert.equal('case_ids' in streamedBodies[0].data, false, 'Carrying keeps the create body free of case_ids so the backend picks the records')
assert.equal(streamedBodies[0].header['Idempotency-Key'], 'SYNTHETIC-KEY', 'The create call still carries the caller key')
await caseApi.createEpisodeStream('SYNTHETIC COMPLAINT', () => {}, '110000', 'SYNTHETIC-KEY', [])
assert.deepEqual([...streamedBodies[1].data.case_ids], [], 'Turning carry off sends an explicit empty list')

const caseSend = setup()
await caseSend.store.initialize()
assert.equal(caseSend.store.carryCases, true, 'A new conversation carries cases by default')
caseSend.store.draft = 'SYNTHETIC COMPLAINT WITH CASES'
assert.equal(caseSend.store.sendMessage(), true)
await settle()
assert.equal('caseIds' in caseSend.creations[0], false, 'The default create request omits case_ids')
caseSend.stop()

const caseOff = setup()
await caseOff.store.initialize()
caseOff.store.toggleCarryCases()
assert.equal(caseOff.store.carryCases, false, 'The switch can be turned off before sending')
caseOff.store.draft = 'SYNTHETIC COMPLAINT WITHOUT CASES'
caseOff.setFail(true)
caseOff.store.sendMessage()
await settle()
assert.deepEqual([...caseOff.creations[0].caseIds], [], 'The off switch reaches the create request as an empty list')
assert.equal(caseOff.store.carryCases, false, 'The switch stays where the user left it after sending')
await caseOff.store.retry()
await settle()
assert.equal(caseOff.creations[1].key, caseOff.creations[0].key, 'The retry reuses the create idempotency key')
assert.deepEqual([...caseOff.creations[1].caseIds], [], 'The retry keeps the switch choice frozen at send time')
// 失败后改开关再重试：请求体变了，幂等键也要换，不会命中关着时发出的旧问诊
caseOff.setFail(false)
caseOff.store.toggleCarryCases()
assert.equal(caseOff.store.carryCases, true)
await caseOff.store.retry()
await settle()
assert.equal('caseIds' in caseOff.creations[2], false, 'The retry follows the switch as it stands now')
assert.notEqual(caseOff.creations[2].key, caseOff.creations[0].key, 'A different switch choice starts a new fingerprint instead of replaying the old request')
assert.ok(caseOff.store.episodeId, 'The changed retry starts the consultation')
caseOff.store.toggleCarryCases()
caseOff.store.newConversation()
assert.equal(caseOff.store.carryCases, true, 'A new conversation turns carrying back on')
caseOff.stop()

const caseReceipt = setup()
await caseReceipt.store.initialize()
caseReceipt.store.draft = 'SYNTHETIC RECEIPT COMPLAINT'
caseReceipt.store.sendMessage()
await settle()
const withReceipt = (receipt) => { caseReceipt.store.detail = { ...caseReceipt.store.detail, gate: { ...caseReceipt.store.detail.gate, clinical_records: receipt } } }
withReceipt({ count: 3, case_ids: [73, 74, 75], skipped: [], digest: 'SYNTHETIC' })
assert.equal(caseReceipt.store.caseReceipt.join('|'), '已带上 3 份病历', 'The receipt states how many records actually went out')
for (const [reason, copy] of Object.entries({ no_visit_date: '没有就诊日期，未带上', out_of_window: '超过 12 个月，未带上', budget: '内容过长，未带上', not_found: '已被删除，未带上' })) {
  withReceipt({ count: 0, case_ids: [], skipped: [{ id: 73, reason }], digest: 'SYNTHETIC' })
  assert.equal(caseReceipt.store.caseReceipt.join('|'), `1 份病历${copy}`, `The ${reason} skip is explained in plain words`)
}
withReceipt({ count: 0, case_ids: [], skipped: [{ id: 73, reason: 'budget' }, { id: 74, reason: 'budget' }], digest: 'SYNTHETIC' })
assert.equal(caseReceipt.store.caseReceipt.join('|'), '2 份病历内容过长，未带上', 'Repeated skip reasons are counted once instead of repeated')
withReceipt({ count: 0, case_ids: [], skipped: [], digest: 'SYNTHETIC' })
assert.equal(caseReceipt.store.caseReceipt.length, 0, 'A switched-on request that carried nothing claims nothing')
withReceipt(null)
assert.equal(caseReceipt.store.caseReceipt.length, 0, 'Without a receipt the chat makes no claim about cases')
caseReceipt.stop()

// 病例开关的可见性由后端披露（/meta/privacy 的 carry_cases）：出厂默认不带就不摆开关
const caseHidden = setup('pages/index/index', { carryCases: false })
await caseHidden.store.initialize()
await settle()
assert.equal(caseHidden.store.carryCasesAvailable, false, 'A deployment that cannot carry cases hides the switch')
assert.equal(caseHidden.privacyMetaCalls.length, 1, 'The availability comes from the single disclosure call')
caseHidden.stop()

const caseMetaDown = setup('pages/chat/index', { privacyMetaFails: true })
await caseMetaDown.store.initialize()
await settle()
assert.equal(caseMetaDown.store.carryCasesAvailable, false, 'A failed disclosure reads as unavailable instead of showing the switch')
caseMetaDown.stop()

const caseShown = setup('pages/index/index')
await caseShown.store.initialize()
await settle()
assert.equal(caseShown.store.carryCasesAvailable, true, 'A deployment that can carry cases shows the switch')
assert.equal(caseShown.store.carryCases, true, 'The switch starts on once it is shown')
assert.equal(caseShown.privacyMetaCalls.length, 1, 'Opening the chat asks for the disclosure')
caseShown.store.draft = 'SYNTHETIC COMPLAINT WITH CASES'
caseShown.store.sendMessage()
await settle()
caseShown.store.newConversation()
await settle()
assert.equal(caseShown.privacyMetaCalls.length, 1, 'Sending and reopening the chat reuse the cached disclosure')
caseShown.stop()

// 建流前 404：只有服务端说资源不存在时才会走到，文案不再点名病例、也不指人关开关
const caseMissing = setup('pages/index/index', { missingResource: true })
await caseMissing.store.initialize()
caseMissing.store.draft = 'SYNTHETIC COMPLAINT WITH MISSING RESOURCE'
caseMissing.store.sendMessage()
await settle()
assert.equal(caseMissing.creations.length, 1, 'The 404 ends the create instead of silently retrying without the request')
assert.equal(caseMissing.store.error, '请求的内容已不存在，请重新发起。', 'A 404 on create is reported generically, without naming cases or the switch')
assert.equal(caseMissing.store.carryCases, true, 'The switch is left out of the 404 story')
assert.equal(caseMissing.store.draft, 'SYNTHETIC COMPLAINT WITH MISSING RESOURCE', 'The typed description survives so it can be resent')
assert.equal(caseMissing.store.episodeId, null, 'A 404 never starts a consultation')
caseMissing.stop()

assert.match(privacySource, /问诊时可以开启“携带我的病历数据”/, 'The sensitive-data section discloses the carry switch')
assert.match(privacySource, /智能处理（包含开启“携带我的病历数据”时带上的病历）可能使用第三方工作流服务/, 'The third-party note covers the carried cases')
assert.match(privacySource, /问诊智能处理（包含开启“携带我的病历数据”时带上的病历）使用第三方工作流服务/, 'The overview carries the same scope')

console.log('Live interaction checks passed: authentication, SSE, message flight, retries, the no-conclusion, supplement-failed and revision-updated cards, history turn replay, honest composer copy, code-point limits, failed-episode recovery, unrecorded answers, slow-stream late events, cleared-account rebuild, evidence sections and disclaimer page, draft-keeping login, archive filters and pagination, case forms and account isolation, case prefill merge and late-response isolation, reminder requests, medication status, review data and duration dedupe, daily report states and logout isolation, narrative lead voice and honest degrade, system evaluation toggle, landmarks, heading levels, the logged-out save hint, masked phone, keyboard-openable city, birthday and sex pickers, the type words on the trend rows, the one-time export notice and the mini-program copy path, the 90-day and archived-visit labels, the empty overview placeholder, the carry-case pill in the composer and its receipt words, the disclosed carry-case availability, the generic create-404 notice, and the always-on announcement region with its aria-busy transcript.')
