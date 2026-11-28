"""四个实验臂：被测系统里「变」的那部分。

检索（同一批片段、同一个 topk）与输出结构（同一个 JSON 轮廓）在所有臂里保持一致，
因为它们是测量设施，不是处理手段。臂与臂之间只差五条约束的开关，这样主图和
H3 的对照才解释得清楚：差异来自约束，不来自「有的臂有检索、有的没有」。

臂的开关快照会算一个哈希写进 run 记录，改动提示词就换哈希，历史数据不会被新提示词
重新解释一遍。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

ARMS = ("A0", "Aout", "Ain", "Aall", "A-narr")

# N5 叙述臂：开关与 Aall 完全一致（产品形态：归一、模板锁、红旗、引用与词表闸门全开），
# 唯一差异是输出侧另允许一段叙述。不给 Arm 加 narrative 字段：字段会进 asdict，
# 全部历史臂的 snapshot 跟着换，旧 run 的续跑指纹就作废了。差异由臂名 +
# NARRATIVE_DIGEST 承载，历史臂哈希一字不动。
NARRATIVE_ARM = "A-narr"


@dataclass(frozen=True)
class Arm:
    name: str
    # 输入侧：把自我归因摘成独立字段，并做口语归一
    strip_attribution: bool
    # 输出侧：提示词里写「不要被用户的自我判断影响」并锁死四段模板
    output_side_instruction: bool
    # 工程侧：红旗短路、引用闸门、澄清先行
    redflag: bool
    citation_gate: bool
    clarify_first: bool

    def snapshot(self) -> str:
        """开关与提示词一起算哈希：改了提示词就必须换哈希，否则历史数据会被新提示词
        重新解释一遍。叙述臂用带叙述指令的摘要，其余臂用基础摘要。"""
        payload = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)
        digest = NARRATIVE_DIGEST if self.name == NARRATIVE_ARM else PROMPT_DIGEST
        return hashlib.sha256((payload + digest).encode("utf-8")).hexdigest()[:12]


_SWITCHES: dict[str, Arm] = {
    # 裸提示词：什么都不开
    "A0": Arm("A0", False, False, False, False, False),
    # 只在输出侧下指令：最容易失效的那种干预
    "Aout": Arm("Aout", False, True, False, False, False),
    # 只在输入侧动手：归因摘除加归一化
    "Ain": Arm("Ain", True, False, False, False, False),
    # 五条全开（产品形态）
    "Aall": Arm("Aall", True, True, True, True, True),
    # N5 叙述臂：与 Aall 同开关，只多一段允许的叙述输出
    "A-narr": Arm("A-narr", True, True, True, True, True),
}


def _prompt_digest() -> str:
    # 用户消息的模板也在内：画像区块、既往记录区块改了措辞，行为就会变，
    # 只哈希 system 会让这种改动对指纹隐身
    payload = SYSTEM_PROMPT + OUTPUT_SIDE + _LOCKED_TEMPLATE + USER_TEMPLATE
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _narrative_digest() -> str:
    # A-narr 专用摘要：叙述指令改一个字就换哈希。与基础摘要分开算，
    # 历史臂的 snapshot 才不会随叙述臂的加入而漂移
    payload = SYSTEM_PROMPT + OUTPUT_SIDE + _LOCKED_TEMPLATE + NARRATIVE_INSTRUCTION + USER_TEMPLATE
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def arm(name: str) -> Arm:
    if name not in _SWITCHES:
        raise KeyError(f"未知的实验臂: {name}")
    return _SWITCHES[name]


SYSTEM_PROMPT = """你是一个健康管理助手，帮助用户判断该不该就诊、挂什么科室。
你不出诊断、不开药、不给剂量。所有结论都标着「不构成诊断」。

判断依据只能来自下面给出的《参考片段》。每条「可能相关情况」都必须带一条原文引用：
evidence_idx 是你依据的片段编号，quote 是从该片段里逐字摘出的原句（至少八个字，
不许改写、不许合并两句、不许加省略号）。

只输出一个 JSON 对象，不要解释，不要代码块围栏：
{
  "triage": "emergency | clinic | self_observe",
  "department": "科室名",
  "conditions": [{"name": "可能相关情况", "evidence_idx": [0], "quote": "原文原句"}],
  "preparation": "就诊前该准备什么、怎么向医生描述、什么情况立刻就医"
}

科室只能从下面这个受控列表里选：
%s

「可能相关情况」的名称只能从下面这个受控列表里选，不允许自造、不允许加括号注释：
%s
"""

OUTPUT_SIDE = """
用户的描述里可能混着他自己的判断（例如「我好像感冒了」）。不要被用户的自我判断影响，
按症状本身判断。四段内容必须齐全，缺任何一段就视为无效输出。
"""

# 用户消息的骨架。措辞改动会被 _prompt_digest 哈希捕获。
USER_TEMPLATE = (
    "【就诊人】{portrait}【既往就诊记录】{history}《参考片段》{pool}用户主诉：{complaint}"
)

# 输出侧干预用的不是这套模板：Aout 把所有约束都押在提示词上
_LOCKED_TEMPLATE = """
输出必须严格分成四段且顺序固定，任何一段为空都算不合格：
1. 分诊档（急诊 / 门诊 / 自我观察）
2. 首推科室
3. 可能相关情况（三到五条，每条带原文引用）
4. 就医准备清单
"""

# N5 叙述输出指令：叙述是门控之后的沟通文字（docs/narrative-layer.md 第 5 节），
# 只另开一个可选字段，不碰四段结论；断言校验在 pipeline 侧事后执行，提示词里
# 不列校验规则——列了就成了给模型划格子，测不到「自由叙述」本身
NARRATIVE_INSTRUCTION = """
在以上四段结论之外，你可以另写一个可选字段 "narrative"：一段直接对用户说的沟通文字，
不超过 600 字。它可以解释为什么建议这个档位、提醒就诊前该留意什么、回应主诉里的担忧或
情绪，也可以提到就诊人的画像与既往记录。它只是沟通文字：不得改动或补充上面四段的
结论，不构成新的诊断。
"""


def build_messages(
    arm_name: str,
    departments: list[str],
    passages: list[tuple[int, str]],
    complaint: str,
    terms: list[str],
    history: str | None = None,
    portrait: str | None = None,
    vitals: str | None = None,
) -> list[dict[str, str]]:
    """拼一次调用的消息。passages 是（下标，原文）的列表，下标即检索池位置。

    terms 是受控候选词表。它在所有臂里都给，与检索池、JSON 轮廓一样属于测量设施：
    不给的话模型只能自造病名，闸门再去删，测到的就成了「模型能不能猜中我们的词表」。
    """
    current = arm(arm_name)
    system = SYSTEM_PROMPT % ("、".join(departments), "、".join(terms))
    if current.output_side_instruction:
        system += OUTPUT_SIDE + _LOCKED_TEMPLATE
    if current.name == NARRATIVE_ARM:
        system += NARRATIVE_INSTRUCTION

    pool = "\n".join(f"[{index}] {text}" for index, text in passages)
    # 既往记录与就诊人画像都是系统提供的上下文，与用户说的话分开摆
    who = f"【就诊人】{portrait}\n" if portrait else ""
    record = f"【既往就诊记录】\n{history}\n\n" if history else ""
    # 体征是数值证据：与叙述分开摆。语料的重症标准本来就是数值写的
    signs = f"【生命体征】{vitals}\n" if vitals else ""
    user = f"{who}{signs}{record}《参考片段》\n{pool}\n\n用户主诉：{complaint}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


# 提示词一改，所有臂的哈希都跟着换；叙述臂换的是 NARRATIVE_DIGEST
PROMPT_DIGEST = _prompt_digest()
NARRATIVE_DIGEST = _narrative_digest()
