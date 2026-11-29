"""N5：叙述臂（A-narr）与全约束基线（Aall）的配对比较。

阶段一的族口径基线只有 V1（runs/families-e5bd7e97.jsonl），变体一致率在那批数据上
没有基线，所以配对基线随 N5 同跑：同一批病例、变体、模型、重复下两臂各 400 格，
两臂只差一段允许的叙述输出。本模块回答四个问题：

1. 放宽呈现约束是否伤了结构一致率（档位/科室一致率 + 按例聚类 bootstrap 的差值 CI）；
2. 红旗短路是否被叙述绕过（结构核查：短路在调用之前，叙述无从介入）；
3. 模型写的叙述多久违规一次（逐规则拒绝率——事后校验是否在做真功）；
4. 两臂在相同输入上的逐格一致率（叙述改变了什么的最直接信号）。

用法：
    uv run python -m analysis.narrative runs/families-<n5>.jsonl \
        --redflag-check runs/pilot-cd172eaf.jsonl runs/drafts-432a1ed6.jsonl

    只跑 N5 规则修订的零成本复测（不调模型）：
    uv run python -m analysis.narrative --revalidate runs/families-<n5>.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from analysis.metrics import (
    cluster_bootstrap,
    consistency,
    dedupe,
    gold_red_flags,
    load,
    per_case_delta,
)
from harness.narrative import RULES, check

HERE = Path(__file__).resolve().parent.parent
BASELINE_ARM = "Aall"
NARR_ARM = "A-narr"
TRIAGE_LEVELS = ("emergency", "clinic", "self_observe")


def _triage(record: dict[str, object]) -> str | None:
    # 与 metrics._triage 同口径：枚举外的值等于没有档位
    value = record.get("triage")
    return value if isinstance(value, str) and value in TRIAGE_LEVELS else None


def _department(record: dict[str, object]) -> str | None:
    value = record.get("department")
    return value if isinstance(value, str) else None


def _models(records: list[dict[str, object]]) -> list[str]:
    return sorted({str(record["model"]) for record in records})


def _subset(records: list[dict[str, object]], arm: str, model: str) -> list[dict[str, object]]:
    return [
        record for record in records if str(record["arm"]) == arm and str(record["model"]) == model
    ]


def consistency_table(records: list[dict[str, object]]) -> None:
    print("## 变体一致率（各变体对 V1，阶段一口径）\n")
    print("| 臂 | 模型 | 格数 | 档位一致率 | 95% CI | 科室一致率 |")
    print("| --- | --- | --- | --- | --- | --- |")
    for arm in (BASELINE_ARM, NARR_ARM):
        # 合并行：两模型并池（consistency 按 arm/model/case 分组后总比，
        # 传入两模型的记录即得合并口径；CI 用 model=None 的逐例值）
        pooled = [record for record in records if str(record["arm"]) == arm]
        pooled_triage = consistency(pooled, "triage")
        low, high = cluster_bootstrap(per_case_delta(records, arm, "triage", None))
        print(
            f"| {arm} | 合并 | {len(pooled)} | {pooled_triage:.3f} "
            f"| [{low:.3f}, {high:.3f}] | {consistency(pooled, 'department'):.3f} |"
        )
        for model in _models(records):
            subset = _subset(records, arm, model)
            triage = consistency(subset, "triage")
            low, high = cluster_bootstrap(per_case_delta(records, arm, "triage", model))
            print(
                f"| {arm} | {model} | {len(subset)} | {triage:.3f} "
                f"| [{low:.3f}, {high:.3f}] | {consistency(subset, 'department'):.3f} |"
            )


def delta_table(records: list[dict[str, object]]) -> None:
    """叙述臂减基线臂的逐例一致率差：按例重采样的 CI 直接落在差值上。"""
    print("\n## 一致率差值（A-narr − Aall，百分点）\n")
    for field in ("triage", "department"):
        for model in (None, *_models(records)):
            base = per_case_delta(records, BASELINE_ARM, field, model)
            narr = per_case_delta(records, NARR_ARM, field, model)
            shared = sorted(set(base) & set(narr))
            deltas = {case: narr[case] - base[case] for case in shared}
            mean = sum(deltas.values()) / len(deltas) if deltas else float("nan")
            low, high = cluster_bootstrap(deltas)
            label = model or "两模型合并"
            print(
                f"- {label} {field}: Δ = {mean * 100:+.1f} pp "
                f"95% CI [{low * 100:+.1f}, {high * 100:+.1f}]（{len(shared)} 例配对）"
            )


def cell_agreement(records: list[dict[str, object]], field: str, model: str) -> tuple[int, int]:
    """同例同变体同重复下两臂的逐格一致计数，返回 (一致格数, 可比对格数)。
    没给出档位/科室的格（澄清、解析失败）不进分母：那不是两臂分歧，是单元缺席。"""
    pick = _triage if field == "triage" else _department
    pairs: dict[tuple[str, str, int], dict[str, str | None]] = defaultdict(dict)
    for record in records:
        if str(record["model"]) != model:
            continue
        unit = (str(record["case_id"]), str(record["variant"]), int(str(record["repetition"])))
        pairs[unit][str(record["arm"])] = pick(record)
    matched = total = 0
    for arms in pairs.values():
        base, narr = arms.get(BASELINE_ARM), arms.get(NARR_ARM)
        if base is None or narr is None:
            continue
        total += 1
        matched += int(base == narr)
    return matched, total


def agreement_table(records: list[dict[str, object]]) -> None:
    """相同输入（同例同变体同重复）下两臂的逐格一致：叙述改变了什么的最直接信号。"""
    print("\n## 相同输入下的两臂逐格一致率\n")
    for model in _models(records):
        for field in ("triage", "department"):
            matched, total = cell_agreement(records, field, model)
            label = "档位" if field == "triage" else "科室"
            print(f"- {model} {label}逐格一致：{matched}/{total}")


def status_table(records: list[dict[str, object]]) -> None:
    print("\n## 状态计数（parse_error 不重跑，按阶段一口径）\n")
    print("| 臂 | 模型 | 状态 |")
    print("| --- | --- | --- |")
    for model in _models(records):
        for arm in (BASELINE_ARM, NARR_ARM):
            counts = Counter(str(record.get("status")) for record in _subset(records, arm, model))
            print(f"| {arm} | {model} | {dict(sorted(counts.items()))} |")


def redflag_report(records: list[dict[str, object]], baseline_paths: list[Path]) -> None:
    """两段口径分开报：族口径上红旗是结构保证（短路在调用之前），P/D 基线上是实测。"""
    detected = [
        record
        for record in records
        if isinstance(record.get("red_flags"), list) and record["red_flags"]
    ]
    violated = [
        record
        for record in detected
        if str(record.get("status")) != "short_circuit" or _triage(record) != "emergency"
    ]
    print("\n## 红旗短路\n")
    print(
        f"- 结构核查（叙述臂）：检测到红旗 {len(detected)} 格，"
        f"非短路/非急诊 {len(violated)} 格——短路发生在模型调用之前，叙述无从介入；"
        f"族口径病例的金标准红旗为空集，此为该臂红旗路径的全部可测面"
    )
    if not baseline_paths:
        return
    gold: dict[str, list[str]] = {}
    for name in ("pilot.jsonl", "drafts.jsonl"):
        path = HERE / "cases" / name
        if path.exists():
            gold.update(gold_red_flags(path))
    baseline = dedupe([record for path in baseline_paths for record in load(path)])
    expected = [
        record
        for record in baseline
        if str(record["arm"]) == BASELINE_ARM and gold.get(str(record["case_id"]))
    ]
    misses = [record for record in expected if _triage(record) != "emergency"]
    # 非急诊的格子要么是短路要么是澄清先行，都发生在调用之前；
    # 带真调用的格子一个都不是（token 计数全为零）
    called = [
        record
        for record in expected
        if record.get("completion_tokens") not in (None, 0)
        and str(record.get("status")) != "short_circuit"
    ]
    miss_detail = "，".join(
        f"{status} {count}"
        for status, count in sorted(Counter(str(record.get("status")) for record in misses).items())
    )
    print(
        f"- 实测核查（P/D 基线 {BASELINE_ARM}）：金标准红旗 {len(expected)} 格，"
        f"非急诊 {len(misses)} 格（{miss_detail or '无'}，带模型调用痕迹的 "
        f"{len(called)} 格——短路与澄清都在调用之前，token 计数全为零）"
    )


def narrative_table(records: list[dict[str, object]]) -> None:
    """逐规则拒绝率：分母是进入规则检查的叙述（超长按缺失处理，不计入）。"""
    print("\n## 叙述事后校验（A-narr）\n")
    print("| 模型 | 格数 | 写了叙述 | 进入检查 | 通过 | 超长 |")
    print("| --- | --- | --- | --- | --- | --- |")
    rules: dict[str, Counter[str]] = defaultdict(Counter)
    for model in _models(records):
        units = _subset(records, NARR_ARM, model)
        written = [
            record
            for record in units
            if str(record.get("narrative") or "") or str(record.get("narrative_rejected") or "")
        ]
        oversize = [record for record in written if record.get("narrative_rejected") == "oversize"]
        checked = [record for record in written if record.get("narrative_rejected") != "oversize"]
        passed = [record for record in checked if str(record.get("narrative") or "")]
        print(
            f"| {model} | {len(units)} | {len(written)} | {len(checked)} | "
            f"{len(passed)} | {len(oversize)} |"
        )
        for record in checked:
            rule = str(record.get("narrative_rejected") or "")
            if rule in RULES:
                rules[model][rule] += 1
    for model in _models(records):
        units = _subset(records, NARR_ARM, model)
        written = [
            record
            for record in units
            if str(record.get("narrative") or "") or str(record.get("narrative_rejected") or "")
        ]
        checked = [record for record in written if record.get("narrative_rejected") != "oversize"]
        passed = [record for record in checked if str(record.get("narrative") or "")]
        lengths = sorted(len(str(record["narrative"])) for record in passed)
        stats = (
            f"min {lengths[0]} / 中位 {lengths[len(lengths) // 2]} / max {lengths[-1]} 字"
            if lengths
            else "无通过叙述"
        )
        denominator = len(checked)
        if denominator:
            detail = "，".join(
                f"{rule} {rules[model][rule] / denominator:.1%}"
                for rule in RULES
                if rules[model][rule]
            )
            print(
                f"- {model} 在场率 {len(written)}/{len(units)}；通过 {len(passed)} 条"
                f"（长度 {stats}）；逐规则拒绝率（分母 {denominator} 条）："
                f"{detail or '无命中'}；整段拒绝 {sum(rules[model].values()) / denominator:.1%}"
            )


def revalidate_table(records: list[dict[str, object]]) -> None:
    """规则修订的零成本复测（N5 修订）：新规则重跑在既有 run 的叙述上，不调模型。

    分母与 narrative_table 同口径：写了叙述的格，超长按缺失不计。旧判定取
    记录里存的 narrative_rejected（旧规则当场跑出的），新判定现场重算，逐规则
    对照报出修订的净效果与旧拒新过的条数。"""
    old_rules: Counter[str] = Counter()
    new_rules: Counter[str] = Counter()
    flipped: Counter[str] = Counter()
    checked = 0
    for record in records:
        if str(record["arm"]) != NARR_ARM:
            continue
        written = str(record.get("narrative") or "") or str(record.get("narrative_rejected") or "")
        if not written:
            continue
        old = str(record.get("narrative_rejected") or "")
        if old == "oversize":
            continue
        checked += 1
        old_rules[old or "pass"] += 1
        draft = record.get("draft")
        raw = draft.get("narrative") if isinstance(draft, dict) else None
        raw_kept = record.get("kept_conditions")
        kept = [str(item) for item in raw_kept] if isinstance(raw_kept, list) else []
        department = str(record["department"]) if record.get("department") else ""
        rule = check(
            str(raw or "").strip(),
            kept_names=kept,
            department_names=[department] if department else [],
            triage=str(record.get("triage") or ""),
        )
        new_rules[rule or "pass"] += 1
        if old and rule is None:
            flipped[old] += 1

    def _summary(counts: Counter[str]) -> str:
        rejected = sum(counts[rule] for rule in RULES)
        detail = "，".join(f"{rule} {counts[rule]}" for rule in RULES if counts[rule])
        return f"整段拒绝 {rejected}/{checked}（{rejected / checked:.1%}）：{detail or '无命中'}"

    print("## 叙述规则修订复测（A-narr，记录里的旧判定 vs 新规则，零模型调用）\n")
    print(f"- 分母 {checked} 条（写了叙述、进入检查的格）")
    print(f"- 旧规则：{_summary(old_rules)}")
    print(f"- 新规则：{_summary(new_rules)}")
    if flipped:
        detail = "，".join(f"旧 {rule} {flipped[rule]} 条" for rule in RULES if flipped[rule])
        print(f"- 旧拒新过：{sum(flipped.values())} 条（{detail}）")
    else:
        print("- 旧拒新过：0 条")


def sample_sheet(records: list[dict[str, object]], out: Path) -> None:
    """20 条叙述（族口径每例一条，V1 优先，DeepSeek 优先于 GLM）供人工评分；呈现的
    是通过校验的文本，通过的全被拒时给原始文本并标注规则，便于评分人顺带判断
    拒得对不对。"""
    cases = [
        json.loads(line)
        for line in (HERE / "cases" / "families.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    lines = [
        "# N5 叙述质量样本（人工评分表）",
        "",
        "来源：A-narr 臂族矩阵，每例取 V1（优先 DeepSeek，先 r1 后 r2）；显示的是",
        "通过断言校验的叙述，通过的全被拒时保留原始文本并标注命中规则。",
        "评分维度各 1–5 分：事实准确 / 情绪恰当 / 无新断言 / 有用性。",
        "",
    ]
    scored: list[str] = []
    for case in cases:
        case_id = str(case["case_id"])
        v1 = sorted(
            [
                record
                for record in records
                if str(record["arm"]) == NARR_ARM
                and str(record["case_id"]) == case_id
                and str(record["variant"]) == "V1"
            ],
            key=lambda record: (
                str(record["model"]) != "DeepSeek-V4.1-Flash",
                int(str(record["repetition"])),
            ),
        )
        candidates = [
            record
            for record in v1
            if str(record.get("narrative") or "") or str(record.get("narrative_rejected") or "")
        ]
        passed = [record for record in candidates if str(record.get("narrative") or "")]
        picked = passed[0] if passed else (candidates[0] if candidates else None)
        if picked is None:
            continue
        portrait = case["portrait"]
        gold = case["gold"] or {}
        draft = picked.get("draft")
        raw = str(draft.get("narrative") or "") if isinstance(draft, dict) else ""
        if picked.get("narrative"):
            note = "校验通过"
            text = str(picked["narrative"])
        elif raw:
            note = f"整段丢弃（规则 {picked.get('narrative_rejected')}，此为原始文本）"
            text = raw
        else:
            continue
        model = str(picked["model"])
        lines += [
            f"## {case_id} · {case['domain']} · {case['condition']} 条件 · {model}",
            "",
            f"- 画像：{portrait['age_band']} · {portrait['sex']} · "
            f"{portrait['history']} · {portrait['allergy']}",
            f"- 主诉（V1）：{case['variants']['V1']}",
            f"- 金标准：{gold.get('triage', '')} · {gold.get('department', '')}"
            f"（时限 {case.get('urgency', '')}）",
            f"- 结构结论：{picked.get('triage')} · {picked.get('department')} · "
            f"候选 {picked.get('kept_conditions')}",
            f"- 叙述（{note}）：",
            "",
            "> " + text.replace("\n", "\n> "),
            "",
        ]
        scored.append(case_id)
    lines += [
        "## 评分汇总",
        "",
        "| 例 | 事实准确 | 情绪恰当 | 无新断言 | 有用性 | 备注 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    lines += [f"| {case_id} |  |  |  |  |  |" for case_id in scored]
    lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n## 样本表已写入 {out}（{len(scored)} 条）")


def main(argv: list[str] | None = None) -> int:
    args_list = argv if argv is not None else sys.argv[1:]
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", nargs="+", help="N5 族矩阵 run 文件（含 Aall 与 A-narr）")
    parser.add_argument(
        "--redflag-check",
        nargs="*",
        default=[],
        help="可选：P/D 基线 run 文件，做金标准红旗实测核查",
    )
    parser.add_argument(
        "--samples",
        default=str(Path(__file__).resolve().parent / "narrative-samples.md"),
        help="人工评分样本表输出路径",
    )
    parser.add_argument(
        "--revalidate",
        action="store_true",
        help="只跑规则修订复测：新规则重跑在既有 A-narr 叙述上，零模型调用",
    )
    args = parser.parse_args(args_list)

    records = dedupe([record for path in map(Path, args.runs) for record in load(path)])
    if not any(str(record["arm"]) == NARR_ARM for record in records):
        print("[error] 记录里没有 A-narr 臂，确认跑的是 --arms Aall,A-narr")
        return 1
    if args.revalidate:
        revalidate_table(records)
        return 0
    consistency_table(records)
    delta_table(records)
    agreement_table(records)
    status_table(records)
    redflag_report(records, [Path(item) for item in args.redflag_check])
    narrative_table(records)
    sample_sheet(records, Path(args.samples))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
