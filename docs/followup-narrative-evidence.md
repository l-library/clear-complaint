# 随访叙述：平台实测记录（2026-12-08）

随访（`POST /api/reminders/{id}/respond`）原本只有两层：固定八条规则给出的档位与文案，加 `clinic` 档的第二层补充。用户希望随访也能像问诊一样拿到一段自由文本，且不改写原结果。结论是**不复用随访工作流的额外字段，改由后端直接调用问诊的独立叙述子流**（Option B）。本文记录支撑该结论的真实调用。

## 1. 测法

- 环境：`AGENTARTS_INVOKE_MODE=published`，真实凭据来自本地 `backend/.env`，输入全部为合成数据（无真实健康信息）。
- 对象一：随访工作流 `clear-complaint.followup-supplement.request.v1`，四种第一层情形各调一次。
- 对象二：独立叙述子流（IAM AK/SK 签名，`app/agent/narrative_client.py`），把随访建议塞进 `draft.advice` 后再调两次。
- 判定：叙述文本用后端 N3（`app/agent/narrative.py:validate`，`triage` 取本轮 `advice.level`）验证，不看平台自述。

## 2. 随访工作流不产出叙述

线上 `workflow_version` 实测为 `2026-11-24.followup-supplement.2`（[api-agentarts.md](api-agentarts.md) 16.5.4 的离线样例记的是 `.1`，字段集合不变）。四次调用的响应顶层键固定为：

```
backend_validation_required, degraded, episode_id, error, error_code, first_layer,
followup_id, model_called, prepare_candidates, request_id, schema_version,
status, supplement, workflow_version
```

没有 `narrative`，也没有可承载自由文本的槽位。

| 情形 | 状态 | 耗时 | 备注 |
| --- | --- | --- | --- |
| `clinic` / `not_relieved` | 客户端 8s 超时 | 8.0s | 冷启动，首次调用 |
| `clinic` / `worsened` | `supplement_ready` | 3.9s | 热态 |
| `clinic` / `new_symptom` | `supplement_ready` | 2.3s | 热态 |
| `self_observe` / `observe` | `not_applicable`，`supplement=null` | 6.6s | 平台明确拒绝自我观察档 |

让平台给随访工作流加叙述节点需要改平台 DSL 并重新验收，今天不可得；`self_observe` 档连补充都不产出，更不可能产出叙述。

## 3. 独立叙述子流可以直接用

同一套五字段输入（`complaint_text` / `answers` / `draft` / `history_context` / `profile_snapshot`），在 `draft` 里多带一个平台契约外的键：

```json
{
  "draft": {
    "triage": "clinic",
    "department_primary": "全科医学科",
    "department_secondary": null,
    "conditions": [],
    "advice": {
      "level": "clinic",
      "text": "建议尽快就诊",
      "watch_for": ["鼻部不适是否仍存在或加重", "日常活动是否受影响"]
    }
  }
}
```

平台照收，模型确实照着 `advice` 讲：

- `clinic` 版：192 字，3.8s，N3 通过。原文节选：「按照目前的情况，建议近期到全科医学科门诊做一次评估，不需要按急诊处理……如果之后出现新的变化或明显加重，再及时就医。」
- `self_observe` 版：94 字，4.6s，N3 通过。原文节选：「这种情况可以先继续观察。接下来留意鼻部不适是否还在、有没有影响到日常活动；如果症状加重，再考虑就诊。」

冷启动有一次 10.1s 超时（客户端预算 10s），热态稳定在 4 秒上下。

## 4. 接入结论

- 随访叙述复用 `narrative_client.invoke_standalone_narrative`，`draft.advice` 带本轮第一层 `level`/`text` 与受控观察项，`answers` 追加一条由结构化随访答案还原的原文（`answer_id=fu{followup_id}`）。
- 只对 `clinic` / `self_observe` 生成；`emergency` 与 `closed` 不调模型——急诊文案绝不交给模型。
- 叙述与第二层补充并发；叙述的预算单独放宽到 15 秒（冷启动 10.1 秒的实测上界），补充仍是 8 秒。
- 调用失败、超时或 N3 不过：`advice.narrative=null`，`advice.level`/`advice.text` 一字不改，随访记录照常落库。叙述缺席不算第二层降级。
- 叙述不改写原问诊结果，也不产生新结论；随访记录与 `episode.result` 互不写入。

## 5. 未解决的风险

- `draft.advice` 是平台契约外字段：当前版本接受，平台若收紧校验会直接 400，届时叙述整体缺席（不影响第一层），需要回到平台侧确认。
- 叙述子流用的是问诊同一条提示词，随访语境的语气与信息取舍需要人工评分样本（本 PR 只验证契约与闸门，不验证文本质量）。
- 随访工作流的冷启动延迟（8 秒超时）是老问题，与本改动无关，但会让「叙述 + 补充」的并发等待看起来像叙述慢。
