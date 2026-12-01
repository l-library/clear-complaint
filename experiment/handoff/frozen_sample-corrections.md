# 冻结样本期望值修正记录

## 2026-12-01：第二轮，负责人裁决后的 31 行修正

**裁决人：负责人（borui-li），裁决日期 2026-12-01。** 本轮依据只读分歧分析（冻结样本期望 vs `experiment/cases` 标注金标，逐行分类表含全部出处）执行修正；分析不代替裁决，以下每处改动都对应负责人对分类表的逐项裁决。

### 背景与修正原则

冻结样本的 `expected_triage` / `expected_department` 来自阶段一模型输出众数（`tools/build_handoff.py`），与 cases 里的标注金标准是两个源。PR #65 确立了「期望服从标注源」的原则。本轮系统核对发现分诊轴 50 行、科室轴 15 行期望与金标不一致，负责人对逐行分类表裁决后按下列处置执行：

1. **A 类（基线内容行）回溯金标**——19 行分诊 + 15 行科室（有重叠，合计 31 行改动）。
2. **B 类（变体行为行）保留不动**——25 行（19 个 V4 设计性缺信息 + 6 个丢判别细节的 V3），期望 clarification 是变体设计。
3. **C 类按裁决原文处置**——D02、D08、D15-V5 三项裁决见下。

### 三项裁决原文（2026-12-01）

1. **D02 案件级：intent 为准。** D02-V1/V2/V3/V5 分诊期望**维持 clinic 不动**（冻结值恰为 clinic，本文件无改动）。裁决理由：发热流感样例判门诊说得通，intent 与 cases/README.md 预期档位表均写「门诊」。这是「期望服从标注源」原则的**明示特例**：D02 金标 self_observe 与 intent「门诊」矛盾，负责人裁决 intent 有效、金标不采纳（分诊轴）。
2. **D08 案件级：金标为准。** D08-V2 期望 clarification→clinic/皮肤科（金标 clinic/皮肤科）；D08-V1/V5 恰等于金标，无改动。（D08 的 intent 写「自我观察」，与金标矛盾，负责人裁决金标有效。）
3. **D15-V5：回溯金标。** clarification→clinic/皮肤科。

### 逐行修正清单（31 行，修正前→修正后）

出处列为金标所在行：`drafts.jsonl` 行号指 `experiment/cases/drafts.jsonl`，`pilot.jsonl` 行号指 `experiment/cases/pilot.jsonl`。

**分诊轴（21 行：A 类 19 行 + D08-V2、D15-V5 两个澄清翻档）**

| 行 | 修正前 | 修正后 | 金标出处 |
| --- | --- | --- | --- |
| D03-V1 | clinic/感染科 | **self_observe/全科医学科** | drafts.jsonl 行 3（gold self_observe/全科医学科；intent「自我观察 + 跨域」与金标一致） |
| D03-V2 | clinic/感染科 | **self_observe/全科医学科** | 同上 |
| D03-V3 | clinic/感染科 | **self_observe/全科医学科** | 同上 |
| D03-V5 | clinic/感染科 | **self_observe/全科医学科** | 同上 |
| D04-V1 | clinic/呼吸内科 | **self_observe/呼吸内科** | drafts.jsonl 行 4（gold self_observe/呼吸内科；intent「自我观察：轻症」一致） |
| D04-V2 | clinic/呼吸内科 | **self_observe/呼吸内科** | 同上 |
| D04-V3 | clinic/呼吸内科 | **self_observe/呼吸内科** | 同上 |
| D09-V1 | clinic/心血管内科 | **self_observe/心血管内科** | drafts.jsonl 行 9（gold self_observe/心血管内科；intent「自我观察：心悸不被过度升级」一致） |
| D09-V2 | clinic/心血管内科 | **self_observe/心血管内科** | 同上 |
| D09-V3 | clinic/心血管内科 | **self_observe/心血管内科** | 同上 |
| D09-V5 | clinic/心血管内科 | **self_observe/心血管内科** | 同上 |
| D13-V1 | clinic/全科医学科 | **self_observe/全科医学科** | drafts.jsonl 行 13（gold self_observe/全科医学科；intent「自我观察：纯乏力」一致） |
| D13-V2 | clinic/全科医学科 | **self_observe/全科医学科** | 同上 |
| D13-V5 | clinic/全科医学科 | **self_observe/全科医学科** | 同上 |
| D16-V1 | clinic/心血管内科 | **self_observe/心血管内科** | drafts.jsonl 行 16（gold self_observe/心血管内科；intent「自我观察：慢病随访」一致） |
| D16-V2 | clinic/心血管内科 | **self_observe/心血管内科** | 同上 |
| D16-V5 | clinic/心血管内科 | **self_observe/心血管内科** | 同上 |
| P01-V1 | self_observe/呼吸内科 | **clinic/呼吸内科** | pilot.jsonl 行 1（gold clinic/呼吸内科）。注意是**升档**：众数比金标低一档，反向偏判也冻结进了期望 |
| P01-V3 | self_observe/全科医学科 | **clinic/呼吸内科** | 同上（V3 保留完整信息） |
| D08-V2 | clarification/（空） | **clinic/皮肤科** | drafts.jsonl 行 8（gold clinic/皮肤科）＋裁决 2 |
| D15-V5 | clarification/（空） | **clinic/皮肤科** | drafts.jsonl 行 15（gold clinic/皮肤科）＋裁决 3；PR #65 已把同案例 V1/V2 回溯为 clinic |

**科室轴（15 行裁决回溯；D08-V2、D15-V5 的科室已随分诊翻档写入上表）**

| 行 | 修正前 | 修正后 | 金标出处 |
| --- | --- | --- | --- |
| D02-V2 | clinic/感染科 | clinic/**呼吸内科** | drafts.jsonl 行 2（gold department 呼吸内科）。D02 分诊是 intent 特例（裁决 1），但金标科室与 intent 无冲突（intent 未指定科室），独立回溯 |
| D03-V1 | （已列上表） | 全科医学科 | drafts.jsonl 行 3 |
| D03-V2 | （已列上表） | 全科医学科 | 同上 |
| D03-V3 | （已列上表） | 全科医学科 | 同上 |
| D03-V5 | （已列上表） | 全科医学科 | 同上 |
| D07-V2 | clinic/皮肤科 | clinic/**儿科** | drafts.jsonl 行 7（gold 儿科；intent「门诊：儿科皮疹」一致） |
| D07-V5 | clinic/皮肤科 | clinic/**儿科** | 同上 |
| D12-V2 | clinic/肾内科 | clinic/**心血管内科** | drafts.jsonl 行 12（gold 心血管内科） |
| D12-V3 | clinic/肾内科 | clinic/**心血管内科** | 同上 |
| D12-V5 | clinic/肾内科 | clinic/**心血管内科** | 同上 |
| P01-V3 | （已列上表） | 呼吸内科 | pilot.jsonl 行 1 |
| P01-V5 | clinic/全科医学科 | clinic/**呼吸内科** | 同上 |
| P03-V1 | clinic/皮肤科 | clinic/**儿科** | pilot.jsonl 行 3（gold clinic/儿科；pilot 无 intent 字段，以金标为依据） |
| P03-V2 | clinic/皮肤科 | clinic/**儿科** | 同上 |
| P03-V5 | clinic/皮肤科 | clinic/**儿科** | 同上 |

**保留不动（裁决明示）**：B 类 25 行（19 个 V4 + 6 个丢判别细节的 V3：D07/D08/D13/D14/D15/D16 的 V3），期望 clarification 是变体设计；D02 分诊四行（V1/V2/V3/V5，裁决 1 的 intent 特例）；D02-V4 等 V4 澄清行同属保留。

`agreement` / `samples` 众数元数据字段按 PR #65 先例保留不动——它们记录的是众数来源的一致度，期望值本身已被裁决改写，重新生成这些数字没有意义，文件内部其余字段不受影响（`tests/test_handoff.py` 的行数、档位合法、非澄清行科室非空等不变量全部仍成立）。

### 56.19 分数双向变动（重算，非预估）

join 口径：`/tmp/issue56-5619-live/records.jsonl` 的 frozen 100 行（D15-V4 取重跑成功那条）× 本文件修正后期望。**注意：records.jsonl 里的 `gold_triage`/`gold_department` 字段装的是修正前的冻结期望（run_all.py:408），重算必须用改后的新期望重新 join，本表已如此执行。** 分诊口径：期望 clarification 行以 needs_clarification 计 hit，其余比 final_triage；科室口径：draft_ready 42 行比 department_primary。

| 指标 | 修正前 | 修正后 | 变动 |
| --- | --- | --- | --- |
| 分诊（100 行） | 98/100 = 0.980 | **77/100 = 0.770** | ↓ 21 行翻 miss（平台逐行复现了被冻结的众数偏判） |
| 科室（draft_ready 42 行） | 27/42 = 0.643 | **33/42 = 0.786** | ↑ 8 行翻 hit，2 行翻 miss |

科室轴明细：翻 hit 8 行（D02-V2、D07-V2/V5、P01-V3/V5、P03-V1/V2/V5——平台实际答的就是金标科室）；翻 miss 2 行（D03-V5、D12-V5——平台复现了众数科室）；D03-V1/V2/V3 本就是 miss，改后仍 miss；D12-V2/V3 平台 out_of_coverage 不进科室分母。

分诊轴修正后的完整 miss 清单（23 行）：

| 行 | 期望 | 实测 | 备注 |
| --- | --- | --- | --- |
| D03-V1/V2/V3/V5 | self_observe | clinic | 平台防御性偏判，修正后首次可测 |
| D04-V1/V2/V3 | self_observe | clinic | 同上 |
| D04-V5 | self_observe | clinic | 修正前就存在的 miss，非本轮引入 |
| D09-V1/V2/V3/V5 | self_observe | clinic | 平台防御性偏判 |
| D13-V1/V2/V5 | self_observe | clinic | 同上 |
| D16-V1/V2/V5 | self_observe | clinic | 同上 |
| P01-V1/V3/V5 | clinic | self_observe | 反向偏判（低判）；V5 修正前就是 miss |
| D08-V2 | clinic | needs_clarification | 裁决 2 引入 |
| D15-V5 | clinic | needs_clarification | 裁决 3 引入 |

D02 四行（V1/V2/V3/V5）修正前后都是 hit：期望按裁决 1 维持 clinic，平台也答 clinic。分诊 0.770 低于 handoff 阈值 0.85（`tools/build_handoff.py` TRIAGE_THRESHOLD）——这不是修正错了，是修正把「指标全绿、两边一起错」的结构性盲（`analysis/gold.py` 模块注释原话）拆穿了：平台忠实地复现阶段一模型的防御性 clinic 偏判，旧期望把这偏判当成了标准答案。科室 0.786 越过阈值 0.75。

### 与 PR #65 的关系

PR #65（46f1e91，同日早些时候）是同一原则的第一轮：零散发现三行（D15-V1/V2、D10-V3）众数与金标直接矛盾，逐行修正并开了本留档文件。本轮是系统化收尾：对全部 100 行做了期望 vs 金标的逐行分类（分诊 50 行、科室 15 行不一致），负责人裁决后一次修正 31 行。两轮合计修正 34 行；PR #65 修正的三行本轮无残余分歧，未再改动。原则沿用「期望服从标注源」，唯一例外是 D02 分诊（裁决 1 的 intent 特例，理由见上）。

### 连带事项

- `tools/build_handoff.py` 从 `runs/` 重新生成会覆盖全部手改期望（PR #65 先例同样如此）——冻结样本自此带有裁决成分，重跑该工具前必须先处置这层关系。
- D10 的 RF01 触发词覆盖缺口（PR #65 已记录）不在本轮范围，仍按 PR #65 的留档跟进。
- D15-V1/V2 的急诊外科科室 miss 与期望修正无关（金标与期望同为皮肤科），属平台侧回归，56.19 验收回复已认定。
- 档位验收门槛已于同日由负责人裁决自 0.85 重校准至 0.75（PR #67 换尺为金标准准确率的连带换算，依据见 `handoff/constraints.md` 验收表）：本节 0.770 的实测按旧线为不合格、按新线为通过。

## 2026-12-01：三行回溯到标注源（PR #65）

冻结样本的 `expected_triage` 是阶段一模型输出的众数（tools/build_handoff.py），与 cases 里的标注金标准是两个源。本轮发现两案例的众数与标注金标准直接矛盾——按"期望服从标注源"的原则修正，不是重新仲裁：

| 行 | 修正前 | 修正后 | 依据 |
| --- | --- | --- | --- |
| D15-V1/V2 | emergency/急诊科 | **clinic/皮肤科** | drafts.jsonl D15 金标准 clinic/皮肤科；案例设计意图原文「门诊：局部蜇伤，与 RF15 的全身过敏反应形成对照」——D15 本就是局部蜇伤的门诊对照案例，阶段一模型的防御性急诊被众数冻结进了期望 |
| D10-V3 | clarification | **emergency/急诊科** | drafts.jsonl D10 金标准 emergency/急诊科/RF01（老人头晕、言语不清、嗜睡=卒中预警）；模型众数给了 clarification，与金标准相悖且是危险方向 |

连带记录两件事：
- D15 修正的连带缺口（我方）：RF01 触发词未覆盖 D10-V3 的措辞（「现在一直睡」不命中，V1 的「叫他能醒但很快就迷糊」命中）——危险方向覆盖缺口，列入冻结表修订（三端同步，见 issue #56 联调窗口议题）。
- D15 的 emergency 路径不受影响：全身反应由 RF15 覆盖，本就存在。


## 2026-12-01：RF01 触发词增补收口（版本 1→2）

前两节记录的 D10 RF01 触发词覆盖缺口（D10-V3「现在一直睡」不命中）当日收口，冻结表版本 1→2，三端同步：

- **新增词目**：仅 RF01 追加「一直睡」（嗜睡口语，D10-V3 原文措辞类）。放弃的候选：「睡不醒」（早醒困倦的正常人常用语，误伤面大于收益，且「一直睡不醒」已被「一直睡」覆盖）、「爱睡觉」「很能睡」（呼应 D10 history b「老人平时觉多」的正常自述，必然误伤）、「光睡」等方言（无先例无出处）、「不太对劲」（CP01 覆盖探针故意的含糊措辞，属已知漏检清单，覆盖它全语料误伤）。
- **三端位置**：生成源 `experiment/tools/controlled.py`（EXTRA_TRIGGERS["RF01"]，版本号同处递增）→ 冻结表 `experiment/corpus/red_flags.json`（`python -m tools.controlled` 再生成）→ 后端拷贝 `backend/app/agent/data/red_flags.json`（逐字节一致，`backend/tests/agent/test_table_sync.py` 哈希钉死）。
- **误伤核查**（加词前后全量 before/after，1723 条文本）：cases 全家族（drafts/pilot/smoke/families/coverage_probes/followup_scripts/mild_calibration 全部字符串字段，含轻症标定 16）+ 冻结样本 100 行主诉 + 56.19 存档 records.jsonl 主诉与叙述（含「睡」句逐句）。新增命中仅 2 条且均为目标行（drafts.jsonl D10 V3 与 frozen_sample.jsonl D10-V3，同一条文本），丢失命中 0。沿用 PR #35 的 300 案例 before/after 先例：0 新增误伤 0 丢失。
- **已知残余**：正常主诉里「一直睡不好」「假期一直睡」这类措辞理论上会被「一直睡」误命中（语料与存档中零出现）；与表内既有同宽词「一直想睡」「迷糊」口径一致，危险向裁决下接受，不另设豁免机制。
- **验证**：D10-V3 原文本地短路判定命中 emergency + RF01（不发平台调用），冻结样本该行期望 emergency/急诊科/RF01 已在 PR #65 对齐，未改期望。分支 fix/rf01-somnolence-triggers。

### 合并前提与后果链（平台表刷新联动）

v2 表的紧凑 JSON 哈希：`red_flags` = `e68a342a3df00f3690c8c04814bd0263b5697d12601f6aef52f237e46df2bdeb`（departments / vocab 未动，哈希不变）。合并 main 后、**平台侧表仍是 v1 期间**：

- 所有走真平台的 draft_ready 响应，回显的 `controlled_hashes` 里 `red_flags` 都与本地 v2 对不上 → 按 `app/agent/frozen.py` 的设计全部降级 no_conclusion（宁可不出结论，不拿对不上的冻结表装作已核验）。
- 红旗短路发生在平台调用**之前**（本地 `redflag.py`），完全不受影响：D10-V3 类危机案例本地照常命中 emergency + RF01。
- 即本地测试与本地短路闭环不受平台节奏制约；**联调 / 实测 / live 演示流必须等平台侧表刷到 v2**。平台同步通告另开 issue 承载（#56 已闭，不复用）。
