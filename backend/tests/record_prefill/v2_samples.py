"""2026-12-06 平台预填 record-prefill.5（schema v2）两次真实响应的脱敏副本。

正文是合成文本，payload 是响应 `responseContent` 原样落下来的 JSON：没有认证头、
endpoint、trace/session/execution id。value 被平台改写/纠错/归一化是 v2 的正常行为
（`original_diagnosis` 把「咽严」纠成「咽炎」），锚点仍指向原文里切得出来的片段。
"""

RECORD_TEXT_1 = (
    "合成接口测试病历：2026年12月1日就诊于"
    "合成医院内科。主诉：咽痛3天。无呼吸困难。原诊断：上呼吸道感染。原处理：休息并复诊。"
)

RECORD_TEXT_2 = (
    "合成接口测试，嗯，就是嗓子疼了有三四天了吧，还有点低烧，没有喘不过气"
    "。后来去市一看的，大夫说是急性咽严，叫我多休息，没让我自己加药。"
)

PAYLOAD_1 = """{
  "schema_version": "clear-complaint.record-prefill.workflow.v2",
  "workflow_version": "2026-12-06.record-prefill.5",
  "status": "prefill_ready",
  "fields": {
    "visit_date": {
      "value": "2026-12-01",
      "evidence": [
        {
          "quote": "2026年12月1日就诊于合成医院内科",
          "start": 9,
          "end": 28
        }
      ]
    },
    "medical_institution": {
      "value": "合成医院",
      "evidence": [
        {
          "quote": "合成医院",
          "start": 22,
          "end": 26
        }
      ]
    },
    "department": {
      "value": "内科",
      "evidence": [
        {
          "quote": "内科",
          "start": 26,
          "end": 28
        }
      ]
    },
    "chief_complaint": {
      "value": "咽痛3天。",
      "evidence": [
        {
          "quote": "主诉：咽痛3天",
          "start": 29,
          "end": 36
        }
      ]
    },
    "medical_history": {
      "value": "咽痛3天，无呼吸困难。",
      "evidence": [
        {
          "quote": "主诉：咽痛3天。无呼吸困难",
          "start": 29,
          "end": 42
        }
      ]
    },
    "examinations": {
      "value": null,
      "evidence": []
    },
    "original_diagnosis": {
      "value": "上呼吸道感染。",
      "evidence": [
        {
          "quote": "原诊断：上呼吸道感染",
          "start": 43,
          "end": 53
        }
      ]
    },
    "original_treatment": {
      "value": "休息并复诊。",
      "evidence": [
        {
          "quote": "原处理：休息并复诊",
          "start": 54,
          "end": 63
        }
      ]
    }
  },
  "backend_validation_required": true,
  "persisted": false,
  "error_code": "",
  "error": null
}"""

PAYLOAD_2 = """{
  "schema_version": "clear-complaint.record-prefill.workflow.v2",
  "workflow_version": "2026-12-06.record-prefill.5",
  "status": "prefill_ready",
  "fields": {
    "visit_date": {
      "value": null,
      "evidence": []
    },
    "medical_institution": {
      "value": "市一",
      "evidence": [
        {
          "quote": "后来去市一看的",
          "start": 35,
          "end": 42
        }
      ]
    },
    "department": {
      "value": null,
      "evidence": []
    },
    "chief_complaint": {
      "value": "咽痛3～4天，伴低热，无呼吸困难。",
      "evidence": [
        {
          "quote": "嗓子疼了有三四天了吧，还有点低烧，没有喘不过气",
          "start": 11,
          "end": 34
        }
      ]
    },
    "medical_history": {
      "value": "咽痛3～4天，伴低热，无呼吸困难。",
      "evidence": [
        {
          "quote": "嗓子疼了有三四天了吧，还有点低烧，没有喘不过气",
          "start": 11,
          "end": 34
        }
      ]
    },
    "examinations": {
      "value": null,
      "evidence": []
    },
    "original_diagnosis": {
      "value": "急性咽炎",
      "evidence": [
        {
          "quote": "大夫说是急性咽严",
          "start": 43,
          "end": 51
        }
      ]
    },
    "original_treatment": {
      "value": "嘱多休息，未嘱自行加药。",
      "evidence": [
        {
          "quote": "叫我多休息，没让我自己加药",
          "start": 52,
          "end": 65
        }
      ]
    }
  },
  "backend_validation_required": true,
  "persisted": false,
  "error_code": "",
  "error": null
}"""
