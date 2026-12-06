// Run against the compiled H5 build and its same-origin /api on a disposable local stack.
// Usage: PLAYWRIGHT_MODULE=/path/to/installed/playwright node scripts/check-case-archive-h5.mjs http://127.0.0.1:PORT
import assert from 'node:assert/strict'
import { randomInt } from 'node:crypto'
import { createRequire } from 'node:module'

const origin = new URL(process.argv[2])
assert.ok(['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname), 'Use an isolated localhost stack')
assert.ok(process.env.PLAYWRIGHT_MODULE, 'Set PLAYWRIGHT_MODULE to an existing Playwright installation')
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE)
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE })

try {
  const page = await browser.newPage()
  page.setDefaultTimeout(8000)
  const privacy = await page.request.get(new URL('/api/meta/privacy', origin).href)
  assert.equal(privacy.status(), 200, 'Privacy metadata must load')
  const { current_version } = (await privacy.json()).data
  const registration = await page.request.post(new URL('/api/auth/register', origin).href, {
    data: {
      phone: `000${randomInt(100_000_000).toString().padStart(8, '0')}`,
      password: 'Synthet1cPass', consent_version: current_version,
      accept_privacy: true, accept_sensitive: true,
    },
  })
  assert.equal(registration.status(), 200, 'Synthetic registration must succeed')
  const { user, tokens, profile_complete } = (await registration.json()).data
  await page.addInitScript((session) => {
    localStorage.setItem('clear-complaint-auth-session', JSON.stringify({ type: 'object', data: session }))
  }, { user, tokens, profileComplete: profile_complete })
  await page.goto(new URL('/#/pages/health-records/index', origin).href)

  async function activateOnce(target, key, confirmActivation) {
    await target.focus()
    const readClicks = await target.evaluateHandle((el) => {
      const count = { value: 0 }
      el.addEventListener('click', () => { count.value += 1 })
      return count
    })
    assert.ok(await target.evaluate((el) => el === document.activeElement), `${key}: control has focus`)
    await page.keyboard.down(key)
    try {
      await confirmActivation()
      await page.keyboard.down(key) // Chromium sends a repeat keydown when the key is already held.
    } finally {
      await page.keyboard.up(key)
    }
    assert.equal((await readClicks.jsonValue()).value, 1, `${key}: press, repeat and release produce exactly one click`)
    await readClicks.dispose()
  }

  const cases = page.getByRole('tab', { name: '病例', exact: true })
  const archive = page.locator('.case-archive')
  const add = archive.getByRole('button', { name: '手填病例', exact: true })
  const fields = archive.getByRole('textbox')
  await activateOnce(cases, 'Space', () => add.waitFor())
  for (const key of ['Enter', 'Space']) {
    await activateOnce(add, key, () => fields.first().waitFor())
    const names = [
      '就诊日期（选填）', '医疗机构', '就诊科室', '主诉', '病史', '检查及结果', '原病历诊断', '原病历处理或医嘱',
    ]
    const aria = await archive.ariaSnapshot()
    assert.equal(await fields.count(), names.length, aria)
    for (const [index, name] of names.entries()) {
      assert.ok(aria.includes(`- textbox "${name}"`), aria)
      const named = archive.getByRole('textbox', { name, exact: true })
      assert.equal(await named.count(), 1, aria)
      assert.equal(await named.evaluate((el) => el.tagName), index < 3 ? 'INPUT' : 'TEXTAREA')
    }
    await archive.getByRole('button', { name: '取消', exact: true }).click()
    await fields.first().waitFor({ state: 'detached' })
  }
  console.log(`PASS Chromium ${browser.version()}: one activation per Enter/Space press, eight named case fields`)
} finally {
  await browser.close()
}
