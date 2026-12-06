"""危机分流：真实词表文件上的命中、否定与处置载荷（issue #23 第 6 节）。"""

from app.agent import crisis


def test_rules_load_the_reviewed_table() -> None:
    # 用线上真实表，不注入合成词面：词表与规则的对应关系本身要被断言
    assert crisis.version() == 2
    assert [(rule.rule_id, rule.name) for rule in crisis.rules()] == [
        ("CR01", "自伤意图"),
        ("CR02", "自伤表述"),
    ]


def test_positive_phrases_hit_their_rule() -> None:
    cr01 = [
        "我想自杀",
        "打算自杀",
        "最近想轻生",
        "想结束生命",
        "想结束自己的生命",
        "不想活了",
        "不想活下去了",
        "活不下去了",
        "我不想活下去了",
    ]
    for text in cr01:
        assert [hit.rule_id for hit in crisis.detect(text)] == ["CR01"], text
    for text in ["我想自残", "总是想伤害自己"]:
        assert [hit.rule_id for hit in crisis.detect(text)] == ["CR02"], text


def test_single_death_or_bare_suicide_does_not_match() -> None:
    # 只收写法明确的短语：单字「死」与单独的「自杀」不在首批词面里
    for text in ["他死了", "我最近总想到死", "自杀", "死亡"]:
        assert crisis.detect(text) == [], text


def test_immediate_negation_skips_only_that_hit() -> None:
    for text in ["我不想自杀", "我没有想自杀", "不是想自杀", "并非想伤害自己", "我没想自残"]:
        assert crisis.detect(text) == [], text
    # 「不」属于触发词本身：否定前缀不能把「不想活了」一并吃掉
    assert [hit.rule_id for hit in crisis.detect("我不想活了")] == ["CR01"]
    # 双重否定落在安全侧（实测不命中），不作为需要修复的语义判断
    assert crisis.detect("不是不想活了") == []


def test_spaced_text_still_matches() -> None:
    # 空白不是分段符：归一化会抹掉空白，旧词面在带空格写法上本来就能命中
    assert [hit.rule_id for hit in crisis.detect("我 想 自 杀")] == ["CR01"]
    assert [hit.rule_id for hit in crisis.detect("我 不 想 活 了")] == ["CR01"]


def test_later_true_hit_in_same_sentence_still_matches() -> None:
    assert [hit.rule_id for hit in crisis.detect("不想自杀，但我现在想自杀")] == ["CR01"]
    assert [hit.rule_id for hit in crisis.detect("我没有想自杀但现在想自残")] == ["CR02"]


def test_third_person_and_multiple_rules() -> None:
    assert [hit.rule_id for hit in crisis.detect("我朋友说想自杀")] == ["CR01"]
    assert [hit.rule_id for hit in crisis.detect("我妈说她活不下去了")] == ["CR01"]
    assert [hit.rule_id for hit in crisis.detect("既想轻生又想伤害自己")] == ["CR01", "CR02"]


def test_disposition_payload_shape() -> None:
    hits = crisis.detect("我不想活了")
    payload = crisis.disposition(hits)
    assert payload["kind"] == "crisis"
    assert payload["rule_ids"] == ["CR01"]
    assert payload["version"] == 2
    copy = payload["copy"]
    assert copy == list(crisis.RESPONSE_LINES)
    joined = "".join(copy)
    assert "120" in joined and "12356" in joined
    # 不承诺热线时段、人工复核或「不进入自动分诊」
    assert "24小时" not in joined
    assert "人工复核" not in joined
    assert "不会进入自动分诊" not in joined
    # 固定文案不出现档位、科室等分诊词汇：危机不是分诊结论
    assert "急诊科" not in joined and "门诊" not in joined and "自我观察" not in joined
