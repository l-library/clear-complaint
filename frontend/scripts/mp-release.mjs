// 无微信开发者工具的预览/上传入口。用法见 package.json 的 mp:preview / mp:upload。
// appid 从 src/manifest.json 读取，上传密钥默认取 ~/Downloads/private.<appid>.key，
// 也可以用 MP_PRIVATE_KEY 覆盖。
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import ci from 'miniprogram-ci'

const command = process.argv[2]
if (command !== 'preview' && command !== 'upload') {
  console.error('用法: node scripts/mp-release.mjs <preview|upload>')
  process.exit(1)
}

const frontendRoot = fileURLToPath(new URL('..', import.meta.url))
const projectPath = join(frontendRoot, 'dist/build/mp-weixin')
const builtConfigPath = join(projectPath, 'project.config.json')

function fail(message) {
  console.error(`\n${message}\n`)
  process.exit(1)
}

if (!existsSync(builtConfigPath)) {
  fail('未找到 dist/build/mp-weixin。请先运行 pnpm mp:preview 或 pnpm mp:upload（它们会先构建）。')
}

const manifest = JSON.parse(readFileSync(join(frontendRoot, 'src/manifest.json'), 'utf8'))
const appid = manifest['mp-weixin']?.appid || ''
if (!appid || appid === 'touristappid') {
  fail('缺少 appid：把正式 appid 填进 src/manifest.json 的 mp-weixin.appid。')
}

const builtAppid = JSON.parse(readFileSync(builtConfigPath, 'utf8')).appid
if (builtAppid !== appid) {
  fail(`构建产物的 appid 是 ${builtAppid}，与配置的 ${appid} 不一致。填好 manifest 后重新构建。`)
}

const keyPath = process.env.MP_PRIVATE_KEY
  ? resolve(process.cwd(), process.env.MP_PRIVATE_KEY)
  : join(homedir(), 'Downloads', `private.${appid}.key`)
if (!existsSync(keyPath)) {
  fail(
    `未找到上传密钥 ${keyPath}。\n` +
      '从小程序后台「开发管理 → 开发设置 → 小程序代码上传」生成并下载，或用 MP_PRIVATE_KEY 指定路径。',
  )
}

// 真机访问不到 localhost，构建时漏配 VITE_API_BASE 时在这里拦下来。
if (process.env.MP_ALLOW_LOCALHOST !== '1') {
  const hit = readdirSync(projectPath, { recursive: true })
    .filter((file) => /\.(js|json)$/.test(file))
    .find((file) => /(localhost|127\.0\.0\.1):8000/.test(readFileSync(join(projectPath, file), 'utf8')))
  if (hit) {
    fail(
      `构建产物 ${hit} 里仍是 localhost:8000，真机访问不到。\n` +
        '在 frontend/.env.production.local 写入 VITE_API_BASE=https://你的域名/api 后重新构建；\n' +
        '只在开发者工具模拟器里调试时，可设 MP_ALLOW_LOCALHOST=1 跳过此检查。',
    )
  }
}

// es6: false —— 关掉微信侧的「ES6 转 ES5」。uni-app 的构建已经把可选链、空值合并等降级，
// 只剩 async/await（基础库 2.20.2 起原生支持）。开着 es6 时微信的转换会注入
// require('@babel/runtime/helpers/regeneratorValues')，而预览包不打包 node_modules，
// 真机直接报 module 'stores/@babel/runtime/helpers/regeneratorValues.js' is not defined。
const setting = { es6: false, minify: true, urlCheck: false }
const onProgressUpdate = (task) => console.log(task)

try {
  const project = new ci.Project({
    appid,
    type: 'miniProgram',
    projectPath,
    privateKeyPath: keyPath,
  })

  if (command === 'preview') {
    const qrcodeOutputDest = join(frontendRoot, 'dist/preview.png')
    console.log(`正在为 ${appid} 生成预览二维码…`)
    await ci.preview({
      project,
      desc: process.env.MP_DESC || 'preview',
      setting,
      qrcodeFormat: 'image',
      qrcodeOutputDest,
      onProgressUpdate,
    })
    console.log(`二维码已写入 ${qrcodeOutputDest}，用微信扫码打开。`)
    console.log('手机打不开接口时，在预览页右上角菜单开启「开发调试」。')
  } else {
    const version = process.env.MP_VERSION || '0.1.0'
    if (!/^\d+\.\d+\.\d+$/.test(version)) {
      fail(`MP_VERSION=${version} 不是 x.y.z 格式。`)
    }
    const robot = Number(process.env.MP_ROBOT || 1)
    if (!Number.isInteger(robot) || robot < 1 || robot > 30) {
      fail('MP_ROBOT 必须是 1 到 30 之间的整数。')
    }
    console.log(`正在上传 ${appid} ${version}…`)
    await ci.upload({
      project,
      version,
      desc: process.env.MP_DESC || version,
      robot,
      setting,
      onProgressUpdate,
    })
    console.log('已上传为开发版本。到 mp.weixin.qq.com「版本管理」设为体验版，并添加体验成员。')
  }
} catch (error) {
  console.error(`\n${command} 失败: ${error?.message || error}`)
  console.error('常见原因：本机出口 IP 不在小程序后台的 IP 白名单、密钥与 appid 不匹配、密钥没有预览/上传权限。')
  process.exit(1)
}
