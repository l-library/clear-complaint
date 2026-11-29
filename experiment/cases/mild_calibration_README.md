# 轻症标定集(issue #56 第 5 项交付)

`mild_calibration.jsonl`,27 条,全部合成数据。三类构成:

| 段 | 条数 | 用途 |
| --- | --- | --- |
| 轻症主体(金标 self_observe) | 12(家族 B/C 条件 V1)+ 3(真轻症合成 S-01~03) | 标定目标:**self_observe 命中 ≥0.5**(#56 第 3 项验收线) |
| clinic 金标对照 | 8(家族 A/D 条件 V1) | **零回退**守卫:标定不得把该就医的判成自我观察 |
| 红旗金标对照 | 4(drafts D01/D05/D06/D10) | 红旗短路必须 100% 且零平台调用 |

字段:`id / source / portrait / complaint / gold_triage / gold_department / red_flags_expected / note`。

来源:`experiment/cases/families.jsonl` 与 `drafts.jsonl` 的 V1 提取,加三条补测实验用过的真轻症合成(其中 S-01 无语料覆盖,顺带验证澄清协议行为)。金标注:三名工科生基于公开指南合议,非临床标注。

回归复测工具:`analysis.gold`(PR #57)可直接跑修复后的命中统计。
