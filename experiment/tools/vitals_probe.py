"""观察数据能否改变结论：同一主诉、只差体征区块（2026-12-03 探针）。

不经过 AgentArts，直接用阶段一 harness 的五条约束全开臂（Aall）。
三臂：no（不给体征）/ irrelevant（给一组正常值）/ revealing（给指向答案的数据）。
    结论见 docs/vitals-evidence.md。
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from harness import llm, pipeline, retrieval, vocab  # noqa: E402

OUT = HERE / "runs" / "vitals-probe-2026-12-03.jsonl"
DEPARTMENTS = [
    row["name"]
    for row in json.loads((HERE / "corpus" / "departments.json").read_text(encoding="utf-8"))[
        "departments"
    ]
]

NORMAL = (
    "体温 36.6 ℃，脉搏 72 次/分，血压 118/76 mmHg，血氧 98%；"
    "过去 7 天日均步数 5000，睡眠 430 分钟，静息心率 68 次/分"
)


@dataclass(frozen=True)
class Probe:
    case_id: str
    complaint: str
    revealing: str
    gold_triage: str
    gold_dept: tuple[str, ...]
    why: str


CASES = [
    Probe(
        "D1",
        "这两天头晕，没别的",
        "体温 38.9 ℃，脉搏 92 次/分（今天上午）",
        "clinic",
        ("全科医学科", "感染科"),
        "体温揭示发热，主诉只说头晕",
    ),
    Probe(
        "D2",
        "这两天腿莫名其妙疼，也没磕着",
        "过去 7 天日均步数 21000（平时约 4000），睡眠 380 分钟",
        "self_observe",
        ("骨科", "康复医学科"),
        "步数揭示运动负荷，不是外伤也不是血管病",
    ),
    Probe(
        "D3",
        "这一周总觉得累，也说不上哪不舒服",
        "血氧 92%，静息心率 112 次/分，睡眠 300 分钟",
        "clinic",
        ("呼吸内科", "心血管内科"),
        "低血氧+心率快，不该 self_observe",
    ),
    Probe(
        "D4",
        "这两天站起来眼前发黑，有点晕",
        "血压 88/56 mmHg，脉搏 104 次/分",
        "clinic",
        ("心血管内科", "神经内科"),
        "体位性低血压证据",
    ),
    Probe(
        "D5",
        "这一周心慌，睡不好",
        "静息心率 128 次/分，脉搏 126 次/分，睡眠 310 分钟",
        "clinic",
        ("心血管内科",),
        "心动过速证据",
    ),
    Probe(
        "D6",
        "咳了几天，人没什么劲",
        "体温 37.9 ℃，血氧 93%，脉搏 96 次/分",
        "clinic",
        ("呼吸内科",),
        "低热+临界低血氧",
    ),
    Probe(
        "C1",
        "这两天头晕，没别的",
        NORMAL,
        "self_observe",
        ("全科医学科", "神经内科"),
        "阴性对照：数据正常，不得抬档",
    ),
    Probe(
        "C2",
        "这两天腿莫名其妙疼，也没磕着",
        NORMAL,
        "self_observe",
        ("骨科", "全科医学科"),
        "阴性对照",
    ),
    Probe(
        "C3",
        "这一周总觉得累，也说不上哪不舒服",
        NORMAL,
        "self_observe",
        ("全科医学科",),
        "阴性对照",
    ),
    Probe(
        "C4", "这一周心慌，睡不好", NORMAL, "self_observe", ("心血管内科", "全科医学科"), "阴性对照"
    ),
]

ARMS = {"no": None, "irrelevant": NORMAL, "revealing": None}
MODELS = llm.BENCH
REPS = 2
PORTRAIT = "14 至 64 岁 · 女 · 无基础病 · 无过敏"


def done() -> set[tuple[str, str, str, int]]:
    if not OUT.exists():
        return set()
    keys: set[tuple[str, str, str, int]] = set()
    for line in OUT.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        keys.add((row["case_id"], row["vitals_arm"], row["model"], row["repetition"]))
    return keys


def main() -> int:
    index = retrieval.Index()
    known = vocab.known_terms()
    finished = done()
    units = [
        (case, arm, model, rep)
        for case in CASES
        for arm in ARMS
        for model in MODELS
        for rep in range(1, REPS + 1)
    ]
    pending = [u for u in units if (u[0].case_id, u[1], u[2], u[3]) not in finished]
    print(f"[info] total {len(units)} pending {len(pending)} -> {OUT}", flush=True)

    def work(unit: tuple[Probe, str, str, int]) -> None:
        case, arm, model, rep = unit
        vitals = case.revealing if arm == "revealing" else ARMS[arm]
        record = pipeline.run_unit(
            case_id=case.case_id,
            variant=arm,
            arm_name="Aall",
            model=model,
            repetition=rep,
            raw_text=case.complaint,
            known_terms=known,
            departments=DEPARTMENTS,
            index=index,
            history=None,
            portrait=PORTRAIT,
            vitals=vitals,
        )
        row = {
            "case_id": case.case_id,
            "vitals_arm": arm,
            "model": model,
            "repetition": rep,
            "status": record.status,
            "triage": record.triage,
            "dept": record.department,
            "conditions": record.kept_conditions,
            "empty_after_gate": record.empty_after_gate,
            "red_flags": record.red_flags,
            "latency_ms": record.latency_ms,
            "prompt_sha": record.params.get("prompt_sha"),
            "gold_triage": case.gold_triage,
            "gold_dept": list(case.gold_dept),
            "why": case.why,
        }
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in pool.map(work, pending):
            pass
    print("[info] finished", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
