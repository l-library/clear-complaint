# 阶段一实验

阶段一的研究工件：语料、病例、被测系统、实验记录与分析。实验、结果与对阶段二的结论见 [docs/stage1.md](../docs/stage1.md)。

## 与后端的关系

本目录是独立的 uv 项目，**不 import `backend/` 的任何代码**，后端也不依赖它。阶段二需要这里的归一化、红旗、引用核验逻辑时，复制副本进 `backend/app/`，两处各自独立可运行。这样阶段一不会被后端的迁移与接口演改进度拖住，也不会污染后端的依赖与类型检查。

## 目录

| 目录 | 内容 | 入仓库 |
|---|---|---|
| `tools/` | 抓取与构建脚本 | 是 |
| `corpus/kb/` | 路线 1：公开政府文件导出的知识库与 `kb_manifest.csv` | 是 |
| `corpus/kb-route2/` | 路线 2：中华医学会期刊指南导出的知识库与 `kb_route2_manifest.csv`，每篇开头注明来源与非商业用途 | 否（版权正文，本地生成） |
| `corpus/` | 指南片段、冻结向量、候选词表、科室表、红旗清单 | 是 |
| `cases/` | 病例、五个变体、金标准、签核记录 | 是 |
| `harness/` | 归一化、红旗、检索、引用与模板校验、模型客户端，外加五个实验臂的提示词与开关（`arms.py`，N5 新增 A-narr 叙述臂与 `narrative.py` 断言校验） | 是 |
| `runs/` | 每次调用的原始响应与参数，只追加 | 是 |
| `analysis/` | 指标、bootstrap、`figures/` | 是（图） |
| `handoff/` | `constraints.md` 五条约束的规格与实测效应；`frozen_sample.jsonl` 100 条验收样本 | 是 |

路线 1 的语料、病例与 run 记录一律入仓库。路线 2 的期刊正文与导出件因版权原因不入仓库，只保留构建脚本与来源清单；本地产物由 `.gitignore` 挡住。

## 当前状态

语料是九个病种域、54 份文件、1470 条片段，检索池 564 条（clinical 555 条 + triage 判据 9 条，见 `corpus/triage_pool.json`）。域的口径是病种而非症状，理由见 [docs/stage1.md](../docs/stage1.md) 的「语料」一节。覆盖率实测在 `corpus/probe_ingested.md`。

### 两条知识库路线

- **路线 1（公开文件）**：`corpus/kb/` 共 28 份，只收国家卫健委、国务院政策文件库等公开文件与行业标准，按常见病与慢病筛选。构建入口 `uv run python -m tools.build_kb`，来源清单在 `corpus/manifest_route1.json`。
- **路线 2（期刊指南）**：本地生成 23 份，收中华医学会《中华全科医师杂志》基层诊疗指南，补路线 1 缺的哮喘、慢阻肺、胸痛、心衰、糖尿病、甲状腺、眩晕等常见病。来源清单在 `corpus/route2_sources.json`，构建入口 `uv run python tools/fetch_route2.py && uv run python -m tools.build_kb_route2`。
- 路线 2 的正文 `corpus/text-route2/`、导出件 `corpus/kb-route2/` 与 `corpus/manifest_route2.json` **不入仓库**，已在 `.gitignore` 中挡住；GitHub 上只保留脚本、来源清单和测试。归档包放在仓库外。
- 两条路线目录、清单、脚本完全分开，路线 1 的 `chunk.py` 与 `build_kb.py` 不读路线 2 的清单。
- 路线 2 每份文件开头固定写出来源、页面、版权归属，以及「仅用于非商业学习与测试，不得再分发、转载或用于临床诊疗」。这份声明不改变版权归属，也不构成授权；对外使用前需另行取得权利人许可。

两轮的实测结论：

- `corpus/probe_report.md`：`gov.cn` 政策文件库只对上呼吸道、发热、腹泻、皮疹四个症状域给出充足片段，头痛为零。这是换源与改域口径的依据，报告留着做对照。
- `corpus/download_list.md`：`nhc.gov.cn` 上找到的 45 份诊疗类文件清单，覆盖的域多得多（脑血管病、急性冠脉综合征、房颤、心衰、慢阻肺、肥胖症、诺如、尼帕、埃博拉等）。

`nhc.gov.cn` 正文页有瑞数动态防护：真实 Chromium 预热拿到 cookie 后能取到 200 全文，但连续自动化请求会被升级拦截（412 → 400）。所以正文与附件改由人工下载到 `corpus/raw/`，分片与统计全部离线，不依赖反爬。

```bash
cd experiment
uv sync
uv run python -m tools.ingest --ocr        # 抽正文，扫描件走 PaddleOCR（需 PADDLEOCR_ACCESS_TOKEN）
uv run python -m tools.fetch_govcn         # 从政策文件库补齐传染病诊疗方案
uv run python -m tools.chunk               # 切片，产出 corpus/chunks.jsonl
uv run python -m tools.controlled          # 三张受控表，每条都要能在语料里指到原文
uv run python -m tools.embed               # 冻结向量，需 EMBED_API_KEY 或 MAAS_API_KEY
uv run python -m tools.build_kb            # 导出可上传平台知识库的 28 份文档 + 标签表
uv run python -m tools.embed --check       # 校验向量与 chunks 是否一致
uv run python -m tools.probe_ingested      # 病种覆盖表，离线
uv run python -m tools.build_handoff       # 从实测记录生成阶段二验收用的冻结样本
uv run python -m tools.list_candidates     # 新的下载清单，只碰站点搜索接口
```

`.cache/` 存原始 PDF 与响应，体积大，不入仓库；`corpus/*.json` 记录了来源 URL 与条款数，重跑据此可复现。

## N5 叙述臂

研究线的测量（docs/narrative-layer.md 第 7 节）：允许模型另写一段自由叙述，是否降低结构化分诊的一致率。臂 `A-narr` 的开关与 `Aall` 完全一致，唯一差异是输出侧多一段叙述指令（可选 `narrative` 字段，≤600 字）；叙述不进档位、科室、候选，只过 `harness/narrative.py` 的断言后校验——四条规则按 backend/app/agent/narrative.py 重实现（实验不 import 后端，改规则必须两边一起改，tests/test_narrative.py 钉住历史臂哈希防止指纹漂移）。

阶段一的族口径基线只有 V1（runs/families-e5bd7e97.jsonl），变体一致率在那批数据上没有基线，所以配对基线随 N5 同跑：`Aall` 与 `A-narr` 在 20 例 × 5 变体 × 2 模型 × 2 重复上各 400 格，两臂只差叙述输出。模型走同济网关（`TJU_API_KEY`）。

```bash
cd experiment
uv run python -m tools.run_matrix --cases families --arms Aall,A-narr --variants V1,V2,V3,V4,V5 --reps 2 --models 2
uv run python -m analysis.narrative runs/families-5010ee30.jsonl --redflag-check runs/pilot-cd172eaf.jsonl runs/drafts-432a1ed6.jsonl
uv run python -m analysis.gold runs/families-5010ee30.jsonl
```

输出：变体一致率与差值 CI、相同输入下的两臂逐格一致率、状态计数、红旗结构/实测核查、逐规则叙述拒绝率；20 条叙述（每例 V1，优先 DeepSeek）导出 `analysis/narrative-samples.md` 供人工评分（事实准确/情绪恰当/无新断言/有用性，各 1–5 分）。

结果（runs/families-5010ee30.jsonl，800/800 格）：

- 档位一致率两臂都在 0.85 验收线上且叙述臂不降反升——Aall 合并 0.928（CI [0.838, 1.000]），
  A-narr 合并 0.972（CI [0.932, 1.000]）；差值 Δ = +4.0 pp，按例重采样 95% CI [-2.0, +12.5]，
  区间跨零，结论是「叙述没有伤到结构一致率」，不是「叙述提升了一致率」。科室一致率同向
  （0.811 → 0.868，Δ = +5.3 pp，CI [-2.3, +13.7]）。
- 相同输入下两臂逐格档位一致 282/297（DeepSeek 142/146，GLM 140/151）：叙述改变了什么的最直接信号，
  约九成半格子两臂结论相同。
- 叙述事后校验在做真功：299 条写下叙述的格子里整段拒绝 216 条（72%）——命中最多的是 tier 规则
  （叙述里出现异档措辞，如门诊结论里写「出现 X 请直接去急诊」；与后端同款否定窗，条件升级提醒也一并拒），
  DeepSeek 57.1% / GLM 50.7%；其次 condition（词表外病名）9.5% / 15.8%；department、absolute、medication
  各 0–2.7%。这与 N3 后端口径一致（规则逐条对齐 backend/app/agent/narrative.py），数字是诚实的：
  若不设事后校验，这些叙述会直接面向用户。
- 状态面干净：parse_error 9/800（Aall 3，A-narr 6），clarification 184 格两臂对称（各 92），
  enum_invalid 2 格全在叙述臂，无 oversize。
- 红旗是结构保证：短路在模型调用之前，族口径病例金标准红旗为空集；P/D 基线交叉核查里
  金标准红旗 240 格中非急诊 30 格全部是 clarify-first 先行格（token 计数全为零，无任何模型调用痕迹）。

样本表 13 条校验通过、7 条带命中规则原始文本，供顺带核查拒绝是否误伤。人工评分已完成：`analysis/narrative-scores.md`（20 条全评，四维均值 4.95 / 4.30 / 4.70 / 4.25；人工复核未发现四规则漏抓的医学断言）。

### 金标准一致率（gold-accuracy，事后补测）

上面的一致率全是模型对模型（变体对 V1、臂对臂），没有一条对人工标注金标准。`analysis.gold` 在同一批 800 格上补测：

- 档位金标准一致率两臂都在 37% 左右——Aall 114/305 = 0.374，A-narr 110/300 = 0.367。
  按金标准档位分解后偏置现形：clinic 金标准几乎全对（0.90 / 0.88），self_observe
  金标准几乎全错（0.03 / 0.03）。20 例里 12 例金标准为 self_observe，其中 8 例
  （F02B、F02C、F03B、F03C、F05B、F05C、F06B、F06C）在两臂两模型两重复的全部
  档位格里一次 self_observe 都没给过；self_observe 金标准的 366 个档位格里 355 格
  打成 clinic——系统性的「重判成门诊」倾斜。科室金标准一致率 0.78 左右
  （Aall 238/305，A-narr 232/300，受控表面精确匹配）。
- **2026-11-30 重标更正（#56）：** F05B/C、F06B/C 四例按负责人裁定重标为 clinic
  （凹陷性水肿两周/2 级高血压范围读数属需就诊表现，理由见
  `cases/mild_calibration_README.md`），上段 37% 为重标前实测保留。重标后复测：
  档位金标准一致率 Aall 178/305 = 0.584，A-narr 174/300 = 0.580；self_observe
  金标准剩余 8 例（F01–F04 的 B/C）一致率 Aall 5/120 = 0.042，A-narr 6/118 = 0.051；
  从未 self_observe 的只剩 F02B、F02C、F03B、F03C 四例——倾斜仍真实存在，
  但四例上的「门诊重判」是对正确医学的服从，不如首次测得的那么极端。科室一致率
  同步升至 Aall 241/305 = 0.790，A-narr 233/300 = 0.777。
- 这是验收链的结构性盲点：frozen_sample 的 expected_triage 是阶段一模型输出的众数，
  系统性倾斜会原样进入「期望值」，一致性指标（变体对 V1、后端对 consensus）对它
  全盲——V2–V5 与 V1 一致、后端与 consensus 一致，数字全绿，而两边一起往门诊偏。
  issue #56 接手处理。金标准是三名工科生合议标注（非临床），口径如前。
- `handoff/constraints.md` 的验收表先于本指标：那里的一致率线不能作为档位无偏的
  证据，本指标也未回溯修改该冻结工件。
- 2026-12-01 负责人裁决档位验收门槛自 0.85 重校准至 0.75（与科室同档）：0.85 原是
  共识复现刻度（全约束臂自身一致率 0.913）的 93%，PR #67 把期望回溯成人工标注金标、
  刻度换成金标准准确率后数字未随之换算，而新刻度上阶段一全部臂最高约 0.58、56.19
  平台实测 0.770 已是历史最高。依据全文见 `handoff/constraints.md` 阶段二验收表与
  `tools/build_handoff.py` 的常量注释。

## 凭据

模型调用走华为云 MaaS 的 OpenAI 兼容端点，凭据放 `experiment/.env`，不提交。需要 `MAAS_API_KEY`、`MAAS_BASE_URL`。`.env.example` 给出字段名，值留空。
