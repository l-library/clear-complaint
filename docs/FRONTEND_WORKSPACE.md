# 清诉前端工作区

当前工作区使用真实 `/api` 请求，接口契约以 `docs/api.md` 为准。旧版本地模拟状态、组件、类型和配套检查已删除。

## 页面与入口

| 页面 | 路由 | 可选参数 |
| --- | --- | --- |
| 默认入口（渲染 `QWorkspace` 的 landing 屏，不跳转） | `/pages/index/index` | 无 |
| AI 对话 | `/pages/chat/index` | `conversation_id`；随访使用 `reminder_id` 和 `date` |
| 健康档案 | `/pages/health-records/index` | 无 |
| 健康计划 | `/pages/health-plans/index` | `tab=all`、`tab=follow_up` 或 `tab=medication` |
| 每日小结 | `/pages/daily/index` | 无 |

H5 默认使用 hash 路由，例如 `/#/pages/health-plans/index`。页面共用 `QWorkspace.vue`，桌面保留左侧导航、聊天和右侧账户面板；手机使用底部导航，最近问诊从顶部时钟按钮打开。

入口统一为中文对话首页，原英文落地页及专用状态、样式已移除。隐私与敏感信息说明使用 `/pages/privacy/index?section=privacy|sensitive` 站内页面；免责声明页保留一行服务主体信息，说明当前尚未对外提供服务、运营主体与联系方式待正式上线前补入。页脚三入口直达三份合规文档（隐私说明、敏感信息说明、免责声明）。

首页输入框下方提供每日小结卡片，问诊完成并保存后聊天区也提供“查看今日小结”入口；两处都只负责导航，不读取或生成报告。

档案草稿由 `stores/profileDraft.ts` 在当前登录会话的内存中保留，关闭弹窗或保存失败不会清空，退出或切换账户时清除；不写入本机持久化存储。未选择城市时成对提交 `null`，不会触发行政区码校验。城市选择数据冻结自 [Administrative-divisions-of-China](https://github.com/modood/Administrative-divisions-of-China) 的 `pc-code.json`，直辖市合并到市级；名称和代码一起提交。

健康计划默认查询今天起连续 7 天的真实提醒并排序，不生成虚构提醒；可选择其他起始日。档案概览提供身高与体重的直接录入按钮。

## 实现与数据来源

- `stores/liveWorkspace.ts` 管理问诊、澄清、归档、历史记录和随访状态；`stores/auth.ts` 管理登录、刷新和退出。
- `QLiveArchive.vue` 展示服务器返回的档案、问诊、体征和用药记录；`QLivePlans.vue` 管理服务器用药计划和提醒响应。
- `QEpisodeReview.vue` 展示问诊原话、整理信息、原因推测和校验记录；`gate.observations` 有内容时，另显示本次请求带入的近期体征条数和设备天数，并说明设备记录不能单独判断病情变化。
- `QDailyReport.vue` 读取或生成小结（`POST /api/daily/generate`、`GET /api/daily?date=`）。页面可在今天和昨天之间切换，历史日期只读取、不提供补生成入口；5001 仅在今天提供点按生成。真实工作流的 `highlights / health_connections / gentle_reminders / tomorrow_actions` 是 `{id?, label?, text?, source_refs?}` 对象数组，前端渲染每条 `label`（小字分类，如「今天的活动」「身体记录」）与 `text`，同时兼容旧字符串数组。`data_source` 与 `degraded` 只留在类型里，页面不再显示演示或降级标记，用户面不放环境与实现状态；严格按业务码分支：5002 与 5003 只给状态标题且不展示活动与明日安排，5004 同理，说明一律留给真实失败态。`summary` 为 `null`（`review_required` 本地短路）时按待人工核实展示，不补写正文。页面不展示工作流版本、平台名称等内部实现信息。入口与历史浏览的逐项决策记录见 [daily-entry-and-history.md](daily-entry-and-history.md)。
- `QAccountPanel.vue` 接入账户、隐私授权、个人档案和数据导出；`GET /api/profile/privacy` 的 `outdated` 为 `true` 时在账户面板展示「政策有更新，需要你重新确认」与「同意并继续」入口，点击调 `POST /api/profile/privacy/consent`，成功后重新拉取同意记录与 meta，仅提示不拦截业务提交；`QConsultationFlow.vue` 展示问诊与随访的实际服务响应，结果存在 `narrative` 时该叙述作为主声部置于表单段上方渲染（不加标签、不再加工），叙述缺席时不渲染任何占位，表单照常（[narrative-layer.md](narrative-layer.md) N4）。
- `QSystemEvaluation.vue` 在桌面右侧以默认收起的卡片展示离线实验指标，数据来自 `src/data/system-evaluation.json`；不请求后端，不参与单次问诊判断。卡片列出五项合并口径（两个模型一起算）：澄清触发一致性、分诊一致性、科室一致性、引用通过率、有效率，每项都带分母（如「151 对表述」「1066/1070 条候选保留」）和一句说明在比什么；卡片上的日期是数据产出的日期，不是快照生成日。红旗漏检率不展示：这批病例的金标准红旗全为空，指标是 0/0。重新生成用 `cd experiment && PYTHONPATH=. uv run python analysis/frontend_evaluation.py`，提交的 JSON 由 `experiment/tests/test_frontend_evaluation.py` 的 parity 测试守着（对比时排除 `evaluated_at`）。
- 所有请求通过 `src/api/` 和 `src/request/`。H5 使用相对路径 `/api`，由开发服务器代理到后端；小程序使用 `VITE_API_BASE`。
- 问诊通过 SSE 接收进度并读取最终结果；重试沿用幂等键，退出登录后丢弃迟到的会话响应。接口失败显示错误，不生成模拟回复或替代记录。
- 随访从健康计划进入共用聊天页；普通问诊历史只展示后端问诊列表。病历导入与 OCR 尚未接入。

## 细节能力

- 聊天右侧保留玻璃面板，提供“纠偏与评估”和“账户信息”两个页签。前者展示问诊详情返回的原文、整理信息、单独记录的原因推测，以及红旗和引用校验记录，不计算额外分数。
- 健康档案支持问诊状态与就医建议、体征类型、用药类型与状态筛选。筛选使用后端查询参数，分页沿用当前筛选条件，不影响侧栏最近问诊。
- 趋势支持近 7、30、90、180、365 天和每类最多 10、20、50 条记录；没有记录时显示空状态。
- 已停用的用药记录可以恢复为当前记录，原先暂停的提醒计划不会自动恢复。
- 非急诊问诊归档后仍可补建提醒。就诊提醒的日期范围遵循原问诊创建日后 3–14 天，已有待处理提醒保留原时间。
- 随访完成后，提醒带 `source_episode_id` 时可直接打开原问诊；提醒同时提供 `source_excerpt` 供识别。旧后端没有编号时退回健康档案入口，不按摘要猜测关联。
- 病历上传／OCR、独立约束详情、纠偏评分与前后效果对比保留待接入说明，不显示模拟结果。结果后的连续追问已随单问协议落地：完成后输入沿用同一问诊并按修订更新结果。

## 检查

提交前运行 `pnpm type-check`、`pnpm check:interactions`、`pnpm build:h5` 和 `pnpm build:mp-weixin`。

`pnpm check:interactions` 检查请求鉴权、令牌刷新、SSE 解析、发送消息过渡、重试和退出登录隔离，使用合成数据，不新增测试框架。

本机服务启动后可运行 `pnpm check:live`，使用独立合成账户联调真实接口并清理账户；报告位于被 Git 忽略的 `output/`。启动方式见根目录 README 和 `start-local.ps1`。

## 小程序预览与上传（无开发者工具）

`pnpm mp:preview` / `pnpm mp:upload` 先构建，再用官方 `miniprogram-ci` 生成预览二维码或上传开发版，不需要安装微信开发者工具。

前置：`src/manifest.json` 的 `mp-weixin.appid` 填正式 appid；小程序后台「开发管理 → 开发设置 → 小程序代码上传」生成 `private.<appid>.key`，默认放 `~/Downloads/`，或用 `MP_PRIVATE_KEY` 指定；同一页把本机出口 IP 加入白名单（或关闭）。构建时从 `.env.production.local` 读取 `VITE_API_BASE`，真机必须指向可访问的 HTTPS `/api`。

`pnpm mp:preview` 把二维码写到 `dist/preview.png`；`pnpm mp:upload` 上传开发版，之后在网页后台设为体验版并添加体验成员。上传密钥拥有预览和上传权限，不要提交到仓库。
