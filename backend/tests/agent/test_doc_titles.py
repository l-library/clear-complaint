"""doc_titles 冻结表：文件名式来源换人文标题，表外原文过确定性清洗。

夹具全部取自平台实测透传值（/tmp/issue56-5619-live 线上测量与 bugrepro
平台原始帧，2026-12-01 issue56.19），不发明未采集到的形态。
"""

from app.agent import doc_titles


def test_known_filename_maps_to_human_title() -> None:
    assert doc_titles.display_name("1645425822651_51288.pdf") == "常见动物致伤诊疗规范"


def test_2025_platform_titles_hit_table_exactly() -> None:
    # 用户实际见到的「…共识（2025版）.pdf」及同批 2025 版采集值，表内精确命中
    assert (
        doc_titles.display_name("常见轻微病症健康管理专家共识（2025版）.pdf")
        == "常见轻微病症健康管理专家共识（2025版）"
    )
    assert (
        doc_titles.display_name("基孔肯雅热诊疗方案（2025年版）.txt")
        == "基孔肯雅热诊疗方案（2025年版）"
    )
    assert (
        doc_titles.display_name("诺如病毒胃肠炎诊疗方案（2025年版）.txt")
        == "诺如病毒胃肠炎诊疗方案（2025年版）"
    )
    assert (
        doc_titles.display_name("流行性感冒诊疗方案（2025年版）.txt")
        == "流行性感冒诊疗方案（2025年版）"
    )


def test_table_miss_strips_file_extension() -> None:
    # 采集值：文件名式来源，表外走清洗去扩展名
    assert (
        doc_titles.display_name("新型冠状病毒感染诊疗方案（试行第十版）.txt")
        == "新型冠状病毒感染诊疗方案（试行第十版）"
    )
    assert doc_titles.display_name("水痘诊疗方案.txt") == "水痘诊疗方案"


def test_table_miss_keeps_year_parentheses() -> None:
    # 采集值以 4 位年份括号结尾：清洗只删 1-2 位分片序号，年份必须保留
    assert (
        doc_titles.display_name("新型冠状病毒肺炎诊疗方案（试行第九版）（2022）.pdf")
        == "新型冠状病毒肺炎诊疗方案（试行第九版）（2022）"
    )
    assert (
        doc_titles.display_name("高血压患者药物治疗管理路径专家共识（2022）.pdf")
        == "高血压患者药物治疗管理路径专家共识（2022）"
    )


def test_human_title_passes_through_unchanged() -> None:
    assert doc_titles.display_name("普通感冒规范诊治的专家共识") == "普通感冒规范诊治的专家共识"
    assert doc_titles.display_name("") == ""


def test_scrub_strips_trailing_chunk_label() -> None:
    # 采集值：平台分片把序号标签拼在栏目末尾（用户见到的「常(1)」形态）
    assert (
        doc_titles.scrub(
            "常见轻微病症健康管理专家共识（2025版）\n二、常见轻微病症的症状识别、健康管理和常(5)"
        )
        == "常见轻微病症健康管理专家共识（2025版）\n二、常见轻微病症的症状识别、健康管理和常"
    )
    # 采集值：序号前带空格的变体
    assert (
        doc_titles.scrub("新型冠状病毒肺炎防控方案（第九版）\n一、入境人员管理 (2)")
        == "新型冠状病毒肺炎防控方案（第九版）\n一、入境人员管理"
    )
    # 采集值：两位数序号
    assert (
        doc_titles.scrub("常见动物致伤诊疗规范（2021年版）\n十五、石头鱼刺伤诊疗规范(14)")
        == "常见动物致伤诊疗规范（2021年版）\n十五、石头鱼刺伤诊疗规范"
    )


def test_scrub_keeps_clean_section_untouched() -> None:
    # 采集值：无标签无扩展名的干净 section，原样保留
    assert doc_titles.scrub("水痘诊疗方案") == "水痘诊疗方案"
    assert (
        doc_titles.scrub("人偏肺病毒感染诊疗方案（2023年版）\n三、临床表现")
        == "人偏肺病毒感染诊疗方案（2023年版）\n三、临床表现"
    )
