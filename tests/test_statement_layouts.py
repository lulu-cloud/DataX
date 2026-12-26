"""Competing column layouts, damaged rows and conservative paragraph boundaries."""

from datetime import date
from decimal import localcontext

import pytest

from datax.reports.finance import financials
from datax.reports.layout import structure
from datax.reports.query import _context
from datax.reports.source import Source
from datax.reports.statements import number


def source(period="2023FY"):
    return Source(
        symbol="609999.SH",
        company="示例公司",
        legal_name="示例公司股份有限公司",
        period=period,
        document="123",
        disclosed_on=date(2024, 4, 10),
        pdf_sha256="a" * 64,
        path="/never-read.pdf",
        pages=3,
        kind="全文",
        url="https://example.invalid/synthetic",
    )


def line(*fields):
    return [
        [i * 80 + 55, i * 80 + 120, text] for i, text in enumerate(fields) if text is not None
    ]


def page(*rows, n=1):
    return {
        "page": n,
        "size": [595, 842],
        "quality": "valid",
        "rows": [(80 + 16 * i, r) for i, r in enumerate(rows)],
    }


def metrics(*pages, period="2023FY"):
    data = financials(source(period), list(pages))
    return {f["metric"]: f["value"] for f in data["facts"]}, data


def test_bank_mixed_consolidated_and_parent_columns_and_unlabelled_statement():
    group = page(
        line("合并及公司利润表"),
        line("2023年度"),
        line("（金额单位均为人民币百万元）"),
        line(None, "本集团", None, "本行"),
        line(None, "2023年", "2022年", "2023年", "2022年"),
        line("利息净收入", "33", "23", "22", "17"),
        line("营业收入", "1,200", "1,000", "60", "50"),
        line("净利润", "15", "10", "100", "85"),
        line("净利润归属于："),
        line("母公司股东", "12", "9"),
        line("未经审计利润表"),
        line("净利润", "99", "66", "55", "33"),
    )
    m, d = metrics(group)
    assert m["revenue"] == "1200000000" and m["revenue_yoy"] == "20.000000"
    assert m["profit"] == "12000000" and m["net_profit"] == "15000000"
    assert m["net_interest_income"] == "33000000"
    assert "gross_margin" not in m and d["issues"]["gross_margin"] == "missing_inputs"


@pytest.mark.parametrize(
    "headers,amounts",
    [
        (
            [
                line(None, "2023年", "2023年", "2022年", "2022年"),
                line(None, "7至9月", "1至9月", "7至9月", "1至9月"),
            ],
            ["150", "600", "130", "480"],
        ),
        (
            [
                line("项目", "1-9月期间", None, "7-9月期间"),
                line(None, "2023年", "2022年", "2023年", "2022年"),
            ],
            ["600", "480", "150", "130"],
        ),
    ],
)
def test_q3_ytd_in_two_distinct_column_orders(headers, amounts):
    m, d = metrics(
        page(line("合并利润表"), line("单位：元"), *headers, line("营业收入合计", *amounts)),
        period="2023Q3",
    )
    assert m == {"revenue": "600", "revenue_yoy": "25.000000"}
    assert [c["raw"] for c in d["cells"]["revenue"]] == ["600", "480"]


@pytest.mark.parametrize(
    "title,unit,dates,period",
    [
        ("母公司利润表", "单位：元", ["2023年度", "2022年度"], "2023FY"),
        ("合并利润表", "单位：美元", ["2023年度", "2022年度"], "2023FY"),
        ("合并利润表", "单位：元 币种：港元", ["2023年度", "2022年度"], "2023FY"),
        ("合并利润表", "单位：亿元", ["2022年度", "2023年度"], "2023FY"),
        ("合并利润表", "单位：亿元", ["2023年度", "2021年度"], "2023FY"),
        ("合并利润表", "无标识", ["2023年度", "2022年度"], "2023FY"),
        ("合并利润表", "单位：元", ["2023年第三季度", "2022年第三季度"], "2023Q3"),
        ("合并利润表", "单位：元", ["2023年1-3月", "2022年1-3月"], "2023H1"),
        ("合并利润表", "单位：元", ["本期发生额", "上期发生额"], "2023Q3"),
        ("合并利润表", "单位：元", ["2023年度", "2022年度调整前"], "2023FY"),
        ("合并资产负债表", "单位：元", ["2023年9月30日", "2022年9月30日"], "2023Q3"),
    ],
)
def test_unproved_headers_produce_no_values(title, unit, dates, period):
    label = "存货" if "资产" in title else "营业收入"
    m, _ = metrics(
        page(line(title), line(unit), line("项目", *dates), line(label, "15", "12")),
        period=period,
    )
    assert not m


@pytest.mark.parametrize(
    "bad", ["100,00.5", "--", "—", "1 2", "4%", "1e3", "(1.23", "NaN", "-"]
)
def test_reject_ambiguous_amounts(bad):
    assert number(bad) is None


def test_incomplete_or_conflicting_cell_and_raw_negative():
    with localcontext() as ctx:
        ctx.prec = 3
        m, d = metrics(
            page(
                line("合并利润表"),
                line("单位：万元"),
                line("项目", "附注", "2023年度", "2022年度"),
                line("营业收入", "20", "1,333.83", "740"),
                line("营业成本", "13", None, "200"),
                line("研发费用", None, "199", "104"),
                line("研发费用", None, "190", "104"),
                line("净利润", None, "15", "(20)"),
            )
        )
        assert m["revenue"] == "13338300.00"
        assert m["revenue_yoy"] == "80.247297"
        assert d["cells"]["net_profit"][1]["amount"] == "-200000"
        assert d["issues"]["net_profit_yoy"] == "nonpositive_base"
        assert "cost" not in m and "rd" not in m
        assert d["issues"]["rd"] == "conflicting_cells"


def test_opening_balance_not_relabelled_prior_year_end_and_cash_crosses_page():
    m, d = metrics(
        page(
            line("合并资产负债表"),
            line("单位：元"),
            line("项目", "期末余额", "期初余额"),
            line("应收账款", "60", "50"),
            line("存货", "5", "0"),
            line("合并现金流量表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
        ),
        page(
            line("经营活动产生的现金流"),
            line(None, "32", "20"),
            line("量净额"),
            line("购建固定资产、无形资产和其他长期资产"),
            line("支付的现金", "(18)", "(11)"),
            n=2,
        ),
    )
    assert m["receivables_change"] == "20.000000"
    assert "较期初" in next(
        f["label"] for f in d["facts"] if f["metric"] == "receivables_change"
    )
    assert m["inventory"] == "5" and "inventory_change" not in m
    assert m["operating_cash_flow"] == "32" and m["capex"] == "18"
    assert d["cells"]["capex"][0]["raw"] == "(18)"
    assert d["cells"]["capex"][0]["page"] == 2


def test_q3_adjusted_profit_must_match_cumulative_column_and_neighbor_label():
    m, _ = metrics(
        page(
            line("单位：元"),
            line("项目", "本报告期", "变动", "年初至报告期末", "变动"),
            line("归属于上市公司股东的净利润", "50", "20", "150", "30"),
            line("归属于上市公司股东的扣除非经常性损益的净利润", "48", "18", "111", "10"),
            line("合并年初到报告期末利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        ),
        period="2023Q3",
    )
    assert m["adjusted_profit"] == "111" and "adjusted_profit_yoy" not in m


def test_chinese_year_and_traditional_code():
    p = page(
        line("股票代碼：609999 股票简称：示例公司"),
        line("示例公司股份有限公司"),
        line("二○二三年第一季度报告"),
    )
    assert set(source("2023Q1").identity([p]).values()) == {1}
    assert source("2023Q3").identity([p])["period"] is None


def test_broken_sentence_across_page_and_omitted_margins():
    a = page(line("第三节 经营情况"), line("报告期内新客户订单增长，产能利用率较"))
    a["rows"].append((784, line("1 / 2")))
    b = page(line("高。现有设备有待升级。"), line("相关订单交期另有约定。"), n=2)
    b["rows"].insert(0, (53, line("示例公司股份有限公司2023年年度报告")))
    pages = [a, b]
    _, passages = structure(source(), [], pages)
    assert passages[1]["quality"] == passages[4]["quality"] == "insufficient"
    assert passages[5]["quality"] == "valid"
    context = _context({"pages": pages, "passages": passages}, passages[4]["ref"], 1)
    assert context[0]["text"].endswith("较") and context[1]["text"].startswith("高。")
    assert context[0]["page"] == 1 and context[1]["page"] == 2


def test_right_column_explanation_does_not_mix_neighboring_row_numbers():
    p = page(
        line("项目", "变动比例", None, None, "主要原因"),
        line("营业收入", "28.9", None, None, "主要系部分产品"),
        line("净利润", "45.2", None, None, "原材料价格变化所致。"),
    )
    _, passages = structure(source("2023Q3"), [], [p])
    chosen = [q for q in passages if q["quality"] == "valid"]
    assert len(chosen) == 1 and chosen[0]["text"] == "主要系部分产品原材料价格变化所致。"
    assert p["segments"][chosen[0]["paragraph"] - 1]["origin_cells"] == [[2, 3], [3, 3]]


@pytest.mark.parametrize("extra", ["同比变动（%）", "增减额", "其他金额"])
def test_unbound_extra_columns_rejected(extra):
    m, d = metrics(
        page(
            line("合并利润表"),
            line("单位：万元"),
            line("项目", "2023年度", "2022年度", extra),
            line("营业收入", "120", "100", "20"),
        )
    )
    assert "revenue" not in m and "ambiguous_headers" in d["issues"].values()


def test_verified_column_positions_do_not_slide_when_row_has_extra_fields():
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：万元"),
            line("项目", "2023年度", "2022年度"),
            line("营业收入", "120", "100", "20"),
        )
    )
    assert m == {"revenue": "1200000", "revenue_yoy": "20.000000"}


@pytest.mark.parametrize(
    "extra",
    [
        "2022年度",
        "2023年1月至3月",
        "2023年1月—6月",
        "2023年1月至2023年9月",
        "2023年半年度",
        "2023年6月30日",
        "2024年度",
        "2023年7-12月",
        "币种：日元",
        "币种：英镑",
        "币种：USD",
        "币种：未知",
    ],
)
def test_relative_headers_do_not_override_period_or_currency(extra):
    m, d = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line(extra),
            line("项目", "本期发生额", "上期发生额"),
            line("营业收入", "120", "100"),
        )
    )
    assert not m and "ambiguous_headers" in d["issues"].values()


@pytest.mark.parametrize(
    "label", ["单位：元 币种：日元", "单位：元 币种：英镑", "单位：元|币种：USD"]
)
def test_foreign_currency_next_to_unit(label):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line(label),
            line("项目", "2023年度", "2022年度"),
            line("营业收入", "120", "100"),
        )
    )
    assert not m


@pytest.mark.parametrize(
    "boundary",
    [
        [
            line("母公司利润表（未经审计）"),
            line("单位：万元"),
            line("项目", "2023年度", "2022年度"),
        ],
        [line("母公司利润表（未经审计）")],
        [line("单位：万元")],
        [line("项目", "2023年度", "2021年度")],
        [line("2022年度")],
        [line("币种：美元")],
        [line("项目", "本期金额", "上期金额")],
        [line("调整前"), line("调整后")],
    ],
)
def test_new_headers_break_previous_table(boundary):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("营业收入", "120", "100"),
        ),
        page(*boundary, line("营业成本", "800", "700"), n=2),
    )
    assert m == {"revenue": "120", "revenue_yoy": "20.000000"}


@pytest.mark.parametrize(
    "damaged",
    [
        {"page": 2, "rows": [], "quality": "insufficient"},
        page(line("信息不足"), n=2) | {"quality": "insufficient"},
    ],
)
def test_missing_or_bad_middle_page_breaks_inheritance(damaged):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("营业收入", "120", "100"),
        ),
        damaged,
        page(line("营业成本", "800", "700"), n=3),
    )
    assert "revenue" in m and "cost" not in m


def test_actual_label_positions_exclude_preceding_tail_and_intervening_note():
    _, d = metrics(
        page(
            line("单位：元", "2023年", "2022年"),
            line("归属于上市公司股"),
            line(None, "123", "100"),
            line("东的净利润"),
            line("归属于上市公司股"),
            line("（2）"),
            line("东的扣除非经常性", "107", "94"),
            line("损益的净利润"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("归属于母公司股东的净利润", "123", "100"),
        )
    )
    item = d["cells"]["adjusted_profit"][0]
    prefix = "123.pdf#page=1&row="
    assert item["label_at"] == prefix + "5"
    assert item["label_rows"] == [prefix + str(i) for i in (5, 7, 8)]
    assert item["locator"] == prefix + "7&column=2"
    assert item["headers"][0] == prefix + "3"


def test_footnote_not_joined_to_amount_or_allowed_to_end_main_sentence():
    a = page(
        line("期末示例公司虚拟订单累计金额为123.45"),
        line("2说明该笔费用的计算方法。"),
        line("3另一条表下注释。"),
    )
    a["rows"] = [(758, a["rows"][0][1]), (784, a["rows"][1][1]), (795, a["rows"][2][1])]
    b = page(line("亿元，较上年末增长若干。"), line("致。"), line("这是另一个完整句子。"), n=2)
    pages = [a, b]
    _, ps = structure(source(), [], pages)
    assert ps[0]["text"].endswith("123.45")
    assert [s["kind"] for s in a["segments"]] == ["text", "footnote", "footnote"]
    assert all(p["quality"] == "insufficient" for p in ps[:5])
    assert ps[5]["quality"] == "valid"
    context = _context({"pages": pages, "passages": ps}, ps[3]["ref"], 1)
    assert context[0]["ref"] == ps[0]["ref"]


@pytest.mark.parametrize(
    "anchor",
    [
        line("归属于上市公司股东的净利润", "150", "20", None, "30"),
        line("营业收入", "50", "20", "150", "30"),
    ],
)
def test_adjusted_rejects_wrong_metric_and_missing_ytd_anchor(anchor):
    m, d = metrics(
        page(
            line("单位：元"),
            line("项目", "本报告期", "变动", "年初至报告期末", "变动"),
            anchor,
            line("归属于上市公司股东的扣除非经常性损益的净利润", "48", "18", "111", "10"),
            line("合并年初到报告期末利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        ),
        period="2023Q3",
    )
    assert m["profit"] == "150" and "adjusted_profit" not in m
    assert "adjusted_profit" in d["issues"]


def test_identity_cannot_be_reconstructed_from_a_historical_mention():
    cover = page(line("示例公司股份有限公司"), line("2023年半年度报告"))
    profile = page(
        line("股票简称", "示例公司", "股票代码", "609999"),
        line("参见本公司的2023年年度报告"),
        n=2,
    )
    assert all(source("2023H1").identity([cover, profile]).values())
    assert not source().identity([cover, profile])["period"]


def test_shareholder_name_or_summary_title_do_not_establish_issuer_identity():
    cover = page(
        line("企业样本股份有限公司"),
        line("2023年年度报告"),
        line("证券代码：609999 证券简称：企业样本"),
    )
    holder = page(line("十大股东"), line("示例公司股份有限公司"), n=2)
    identity = source().identity([cover, holder])
    assert not identity["legal_name"] and not identity["company"]
    summary = page(
        line("示例公司股份有限公司"),
        line("2023年年度报告摘要"),
        line("证券代码：609999 证券简称：示例公司"),
    )
    assert not source().identity([summary])["period"]


def test_repeated_header_requires_consistent_geometry():
    head = line("项目", "2023年度", "2022年度")
    first = page(line("合并利润表"), line("单位：元"), head, line("营业收入", "120", "100"))
    m, _ = metrics(first, page(head, line("营业成本", "70", "60"), n=2))
    assert m["cost"] == "70"
    shifted = [[x + 90, y + 90, value] for x, y, value in head]
    m, _ = metrics(first, page(shifted, line("营业成本", "70", "60"), n=2))
    assert "cost" not in m


@pytest.mark.parametrize(
    "declaration",
    [
        "以美元列示",
        "第一季度",
        "2023年第1季度",
        "本表改用其他口径",
        "单位：元（币种另见说明）",
        "按港币列示",
        "截至六月末",
        "财务结果重列",
    ],
)
def test_unrecognized_preamble_is_not_silently_skipped(declaration):
    m, d = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line(declaration),
            line("项目", "本期发生额", "上期发生额"),
            line("营业收入", "120", "100"),
        )
    )
    assert not m and "ambiguous_headers" in d["issues"].values()


@pytest.mark.parametrize("declaration", ["截至6月30日", "截至2023年6月30日", "截至本年六月底"])
def test_balance_date_must_be_report_end_even_for_relative_columns(declaration):
    m, d = metrics(
        page(
            line("合并资产负债表"),
            line("单位：元"),
            line(declaration),
            line("项目", "期末余额", "期初余额"),
            line("存货", "120", "100"),
        )
    )
    assert not m and "ambiguous_headers" in d["issues"].values()


@pytest.mark.parametrize(
    "period,current,prior",
    [
        ("2023FY", "2023年度", "2022年度"),
        ("2023FY", "本报告期", "上期"),
        ("2023H1", "2023年1-6月", "2022年1-6月"),
        ("2023Q1", "本报告期", "上年同期"),
    ],
)
@pytest.mark.parametrize("first,second", [(None, "150"), ("170", "150"), ("150", "110")])
def test_profit_anchor_must_be_current_column(period, current, prior, first, second):
    m, d = metrics(
        page(
            line("单位：元"),
            line("项目", current, prior),
            line("归属于上市公司股东的净利润", first, second),
            line("归属于上市公司股东的扣除非经常性损益的净利润", "111", "48"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        ),
        period=period,
    )
    assert m["profit"] == "150"
    if first == "150":
        assert m["adjusted_profit"] == "111"
        assert "123.pdf#page=1&row=2" in d["cells"]["adjusted_profit"][0]["headers"]
    else:
        assert "adjusted_profit" not in m


def test_missing_summary_headers_never_infer_the_period_by_amount_only():
    m, _ = metrics(
        page(
            line("单位：元"),
            line("归属于上市公司股东的净利润", "150", "100"),
            line("归属于上市公司股东的扣除非经常性损益的净利润", "111", "48"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        )
    )
    assert m["profit"] == "150" and "adjusted_profit" not in m


def test_superscript_and_heading_adjacent_to_year_are_not_quotable_amounts():
    p = page(
        line("期末事项已在董事会表决生效。1"),
        line("2023年4月，下一项工作开始。"),
        line("3.11项目进展"),
        line("3.11.12023年度研究进展"),
        line("本年完成了一次实际的产品交付。"),
    )
    p["superscript_rows"] = [1, 4]
    outline, passages = structure(source(), [], [p])
    assert p["segments"][0]["kind"] == "note_marker"
    assert passages[0]["quality"] == "insufficient"
    assert passages[1]["text"].startswith("2023年4月")
    assert any(h["section"] == "3.11.1 2023年度研究进展" for h in outline)
    assert all("12023" not in part["text"] for part in passages if part["quality"] == "valid")
    assert passages[-1]["text"] == "本年完成了一次实际的产品交付。"
    assert passages[-1]["quality"] == "valid"


def test_candidate_overlapping_explanation_is_context_only():
    p = page(
        line("项目", "变动比例", None, None, "主要原因"),
        line(None, None, None, None, "主要系示例产品销量增加，"),
        line("营业收入", "25%"),
        line(None, None, None, None, "其他业务的收入略有减少。"),
    )
    p["rows"] = [(80 + 14 * i, r) for i, (_, r) in enumerate(p["rows"])]
    _, passages = structure(source("2023Q3"), [], [p])
    valid = [item["text"] for item in passages if item["quality"] == "valid"]
    assert valid == ["主要系示例产品销量增加，其他业务的收入略有减少。"]
    assert any(s.get("covered_by_explanation") for s in p["segments"])
    assert any(s["text"] == "其他业务的收入略有减少。" for s in p["segments"])


@pytest.mark.parametrize("period", ["2023FY", "2023H1", "2023Q3"])
@pytest.mark.parametrize("intervening", [1, 3])
@pytest.mark.parametrize("prefix", ["主要系预收", "报告期新增订单，提前收取客户"])
@pytest.mark.parametrize("column", [0, 4])
def test_interleaved_column_tail_is_context_only(period, intervening, prefix, column):
    head = line(*([None] * column), prefix)
    numbers = line(None, None, "120", "100")
    end = line(*([None] * column), "款项增加所致。")
    end[0][0] += 7
    p = page(head, *([numbers] * intervening), end, line("下一段披露了完整的独立信息。"))
    _, ps = structure(source(period), [], [p])
    assert ps[-2]["quality"] == "insufficient"
    assert ps[-1]["quality"] == "valid"
    assert p["segments"][-2]["continuation"]
    assert p["segments"][-2]["first"] == intervening + 2
    assert ps[-2]["text"] == "款项增加所致。"
    assert _context({"pages": [p], "passages": ps}, ps[-2]["ref"], 4)[0]["text"] == prefix


@pytest.mark.parametrize("new_page", [False, True])
@pytest.mark.parametrize("extra", [0, 2])
def test_unfinished_last_cell_does_not_end_at_page_footer_or_numeric_rows(new_page, extra):
    rows = [line("收入", "25", None, None, "主要系产品交付")]
    rows.extend([line("其他", "18", "12")] * extra)
    tail = line(None, None, None, None, "进度与预期不同所致。")
    if new_page:
        a = page(*rows, line("1 / 3"))
        a["rows"][-1] = (805, a["rows"][-1][1])
        b = page(line("示例报告"), tail, n=2)
        b["rows"][0] = (35, b["rows"][0][1])
        pages = [a, b]
    else:
        pages = [page(*rows, tail)]
    _, ps = structure(source("2023H1"), [], pages)
    assert ps[-1]["quality"] == "insufficient"
    assert ps[-1]["page"] == 1 + int(new_page)
    assert ps[-1]["text"] == tail[0][2]


def test_left_label_tail_does_not_validate_after_merging_with_body():
    p = page(
        line("其他业务（原料"),
        line(None, None, "10", "20"),
        line("回收收入）"),
        line("报告期内，研发活动按计划进行。"),
    )
    _, ps = structure(source(), [], [p])
    assert ps[-1]["text"].startswith("回收收入）")
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("boundary", ["punctuation", "heading", "different column", "gap"])
def test_complete_prose_not_blocked_by_unrelated_table(boundary):
    prefix = "原因已列明。" if boundary == "punctuation" else "主要系成本"
    rows = [line(None, None, None, None, prefix), line("材料", "60", "50")]
    if boundary == "heading":
        rows.append(line("管理层讨论与分析"))
    body = "报告期内，产品研发按计划进行。"
    rows.append(
        line(body) if boundary == "different column" else line(None, None, None, None, body)
    )
    p = page(*rows)
    if boundary == "gap":
        p["rows"][-1] = (230, p["rows"][-1][1])
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize(
    "entry", [("1.", "结算说明"), ("(a)", "营业收入"), ("√适用", "□不适用")]
)
def test_split_list_heading_is_not_an_open_explanation(entry):
    p = page(line(*entry), line(None, "本期业务按合同约定定期结算。"))
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize("head_cells", [1, 3])
@pytest.mark.parametrize("prefix", ["本期交", "本期委托代销产品的实际交"])
@pytest.mark.parametrize("between", ["label", "amount", "sentence", "mixed"])
@pytest.mark.parametrize("turn", [0, 1, 2])
def test_one_cell_in_another_column_does_not_end_a_sentence(head_cells, prefix, between, turn):
    cols = [None, None] if head_cells == 1 else ["项目", "20"]
    labels = {"label": "成本", "amount": "25%", "sentence": "另见附注。", "mixed": "材料"}
    rows = [line(*cols, None, None, prefix), line(labels[between])]
    if between == "mixed":
        rows.extend([line("采购", "10"), line(None, "运输")])
    tail = line(None, None, None, None, "付进度与计划一致。")
    tail[0][0] += 10
    rows.append(tail)
    pages = [page(*rows)] if not turn else [page(*rows[:turn]), page(*rows[turn:], n=2)]
    _, ps = structure(source(), [], pages)
    assert ps[-1]["quality"] == "insufficient"
    assert pages[-1]["segments"][-1]["continuation"]
    assert ps[-1]["text"] == tail[0][2]


@pytest.mark.parametrize("columns", [("20", "10"), ("1", "项目")])
def test_disjoint_left_cells_do_not_clear_the_right_column(columns):
    p = page(
        line(None, None, None, None, "实际交付"),
        line(*columns),
        line(None, None, None, None, "进度与计划一致。"),
    )
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"


def test_alternating_single_cell_columns_keep_both_open_prefixes():
    p = page(
        line("主要系材"),
        line(None, None, None, "主要系供"),
        line("料采购成本上升。"),
        line(None, None, None, "应商结算周期变化。"),
    )
    _, ps = structure(source(), [], [p])
    assert [e["quality"] for e in ps[-2:]] == ["insufficient"] * 2


@pytest.mark.parametrize("turn", [0, 1, 2])
def test_period_in_right_column_does_not_close_the_left_column(turn):
    rows = [
        line("其中某项产品的销售"),
        line(None, None, None, "已经完成审计。"),
        line("收入为若干万元。"),
    ]
    pages = [page(*rows)] if not turn else [page(*rows[:turn]), page(*rows[turn:], n=2)]
    _, ps = structure(source(), [], pages)
    assert ps[-1]["quality"] == "insufficient"
    assert ps[1]["quality"] == "valid"


def test_total_row_before_right_stub_does_not_block_new_body_on_the_left():
    p = page(
        line("合计", "25", "20"),
        line(None, None, None, "个百分点"),
        line("主营业务的分类说明"),
        line("本公司的业务目前有两类。"),
    )
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize("marker", ["1、", "1.", "(a)", "（二）"])
def test_short_split_title_stops_lookback_before_complete_paragraph(marker):
    p = page(
        [[125, 155, "收入"]],
        [[125, 140, marker], [153, 320, "合同履约及收入计量"]],
        [[153, 498, "本期业务按合同约定定期结算。"]],
    )
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize(
    "runs",
    [
        [[56, 516, "本公司新设分公司的初始登记年份为"], [521, 538, "2023"]],
        [
            [56, 372, "本公司新设分公司的初始登记年份为"],
            [378, 430, "2023年"],
            [436, 539, "注册资本为"],
        ],
    ],
)
@pytest.mark.parametrize("terminated", [False, True])
def test_tightly_spaced_full_width_prose_split_into_cells(runs, terminated):
    row = [cell[:] for cell in runs]
    if terminated:
        row[-1][-1] += "。"
    p = page(row, line("项目的执行时间另行确定。" if terminated else "年内完成备案登记。"))
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == ("valid" if terminated else "insufficient")


@pytest.mark.parametrize("col", [0, 2])
@pytest.mark.parametrize("delta", [5, 8, 10, 12, 14])
@pytest.mark.parametrize("side", ["label", "heading", "number"])
def test_tightly_interleaved_text_in_any_cell_needs_the_missing_prefix(col, delta, side):
    prefix = line(*([None] * col), "本期出租的设备通过租", "150", "120")
    intervening = line(
        *([None] * (4 if col == 0 else 0)),
        {"label": "其他", "heading": "3、日常业务", "number": "5"}[side],
    )
    tail = line(*([None] * col), "赁渠道取得。")
    tail[0][0] += 3
    p = page(prefix, intervening, tail)
    p["rows"] = [(80 + delta * i, cells) for i, (_, cells) in enumerate(p["rows"])]
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"
    assert p["segments"][-1]["continuation"]
    assert ps[-1]["text"] == "赁渠道取得。"
    if side == "heading":
        assert p["segments"][-2]["kind"] == "heading"


@pytest.mark.parametrize("heading_first", [False, True])
def test_offset_heading_inside_wrapped_column_does_not_erase_the_start(heading_first):
    head = "2、归还本期到期的债" if heading_first else "在建项目未"
    middle = "金额" if heading_first else "2、归还借款"
    tail = "券本息及相关费用。" if heading_first else "投入使用所致。"
    p = page(line(None, None, head), line(middle), line(None, None, tail))
    p["rows"] = [(80 + 7 * i, c) for i, (_, c) in enumerate(p["rows"])]
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("gap", [7, 22])
def test_interleaved_statement_total_ending_or_separated_from_fresh_text(gap):
    head = "本项已经结清。" if gap == 7 else "本期合计"
    p = page(line(head, "125", "100"), line(None, None, "万元"), line("营业成本的明细如下。"))
    p["rows"] = [(y, c) for y, (_, c) in zip([80, 86, 86 + gap], p["rows"], strict=True)]
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize(
    "start,amount",
    [
        ("若指定利率改变，本期利润将减少", "增加约一百万元。"),
        ("如果其他条件保持不变，本公司按约定的", "费率计提。"),
        ("下属公司按报价支付的价款折合", "五百万元）。"),
    ],
)
@pytest.mark.parametrize("width", [215, 310, 348])
def test_split_prose_preserves_hypothetical_and_unclosed_bracket(start, amount, width):
    second = "外币（人民币：" if "）" in amount else ("10%或" if "增加" in amount else "10%")
    row = [[150, 150 + width - 65, start], [150 + width - 59, 150 + width, second]]
    p = page(row, [[150, 300, amount]])
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("prefix", ["上期余额", "上年同日余额"])
@pytest.mark.parametrize("turn", [False, True])
def test_comparison_amount_after_colon_must_retain_opening_parenthesis(prefix, turn):
    first = line(f"本期余额为120万元（{prefix}：")
    second = line("人民币100万元）。本期金额另列。")
    first_page = page(first)
    pages = [first_page, page(second, n=2)] if turn else [page(first, second)]
    _, ps = structure(source(), [], pages)
    assert ps[-1]["quality"] == "insufficient"
    assert ps[0]["quality"] == "insufficient" and pages[0]["segments"][0]["incomplete"]
    assert ps[-1]["text"].startswith("人民币100万元）")


@pytest.mark.parametrize("title", ["示例公司股份有限公司", "示例年度报告（合并）"])
@pytest.mark.parametrize("reverse", [False, True])
def test_footer_with_code_and_title_cannot_end_an_open_sentence(title, reverse):
    footer = line("12", title) if reverse else line(title, "12")
    a = page(line("本期产品出口金额较上年同期增加了"), footer)
    a["rows"][-1] = (790, footer)
    b = page(line("25%；主要原材料成本同步上涨。"), n=2)
    _, ps = structure(source(), [], [a, b])
    assert ps[-1]["quality"] == "insufficient"
    assert a["segments"][-1]["kind"] == "margin"
    assert len(_context({"pages": [a, b], "passages": ps}, ps[-1]["ref"], 2)) == 2


def test_complete_amount_with_balanced_brackets_keeps_its_own_scope():
    p = page(line("以下结果按元展示："), line("本期为120（上期为100）。"))
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize("spacing", [11, 16, 20, 25])
def test_description_before_other_columns_and_separate_summary_below(position, spacing):
    begin = line(*([None] * position), "报告期内公司主要为其他企业提", "120", "240")
    tail = "供技术咨询服务。" if spacing <= 20 else "行业情况说明如下。"
    end = line(*([None] * position), tail)
    p = page(begin, end)
    p["rows"][1] = (80 + spacing, end)
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == ("insufficient" if spacing <= 20 else "valid")


def test_numbered_long_clause_is_not_a_boundary_when_sentence_wraps():
    p = page(line("3、风险应对措施：报告期内加强成本控"), line("制并限制敞口。"))
    _, ps = structure(source(), [], [p])
    assert p["segments"][0]["kind"] == "heading"
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("label", ["销售净额", "1."])
def test_complete_text_after_short_table_label_or_numbered_title(label):
    head = [[55, 82, label], [89, 250, "以实际履约进度确认的收入金额"]]
    p = page(head, [[55, 498, "本公司主要从事材料生产和销售。"]])
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize(
    "title",
    [
        "示例公司股份有限公司2023年度报告（A 股）",
        "示例公司2023年半年度报告摘要",
        "2023年第三季度报告全文",
        "示例公司股份有限公司",
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_report_title_and_printed_folio_skip_the_margin(title, reverse):
    footer = line("2", title) if reverse else line(title, "2")
    a = page(line("本期合同金额较上年同期减少了"), footer)
    a["rows"][-1] = (790, footer)
    b = page(line("五十万元，数据未经审计。"), n=2)
    _, ps = structure(source(), [], [a, b])
    assert a["segments"][-1]["kind"] == "margin"
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize(
    "body",
    [
        "本报告中的数据均不含利息。",
        "统计剔除信用报告类投诉。",
        "以上为本公司股份有限公司业务数据。",
        "见示例公司2023年度报告第十节。",
    ],
)
def test_report_mention_in_numbered_footnote_is_not_a_title(body):
    p = page(line("这是正文内容。"), line("12", body))
    p["rows"][-1] = (785, p["rows"][-1][1])
    _, ps = structure(source(), [], [p])
    assert p["segments"][-1]["kind"] == "footnote"
    assert ps[-1]["text"] == "12 " + body
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("amount", ["0", "15", "100.25"])
@pytest.mark.parametrize("marker", ["（个）", "(万元)"])
def test_body_with_amount_and_unit_at_bottom_is_not_a_page_number(amount, marker):
    label = "报告期内新增项目" + marker
    p = page(line("（4）统计口径见附表。"), [[60, 208, label], [480, 538, amount]])
    p["rows"] = [(750 + 14 * i, row) for i, (_, row) in enumerate(p["rows"])]
    _, ps = structure(source(), [], [p])
    assert p["segments"][-1]["kind"] == "row"
    assert ps[-1]["quality"] == "insufficient"
    assert ps[-1]["text"] == label + " " + amount


@pytest.mark.parametrize(
    "label", ["报告期新增项目", "其他公司股份有限公司", "年度报告制作费用"]
)
def test_two_cell_row_mentioning_a_report_or_another_company_is_not_a_footer(label):
    p = page(line("说明结束。"), line(label, "12"))
    p["rows"][-1] = (789, p["rows"][-1][1])
    structure(source(), [], [p])
    assert p["segments"][-1]["kind"] == "row"


def test_an_indented_paragraph_can_follow_a_short_line_with_a_period():
    p = page(
        [[80, 540, "本公司成立以来每年持续进行设备折"]],
        [[60, 80, "旧。"]],
        [[80, 540, "本期按照合同规定结算款项。"]],
    )
    p["rows"] = [(80 + 14 * i, row) for i, (_, row) in enumerate(p["rows"])]
    _, ps = structure(source(), [], [p])
    assert len(ps) == 2 and ps[-1]["quality"] == "valid"


def test_repeated_grid_preserves_two_independent_columns_despite_narrow_gap():
    p = page(
        [[54, 303, "左栏列举范围包括"], [313, 510, "右侧由另一单位负责。"]],
        [[54, 303, "本次检查的范围包括但不局限于下列"], [313, 510, "相关事宜尚待批准。"]],
        [[54, 215, "事项及其后续进展。"]],
    )
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"


@pytest.mark.parametrize("gap", [16, 23, 30])
def test_inline_raised_marker_explains_a_gap_inside_prose(gap):
    p = page(
        [[260, 280, "（注2）"]],
        [[55, 259, "报告期内产品零售数量同比减少15%"], [281, 524, "。全行业呈现较"]],
        [[55, 431, "为显著的结构性变化。"]],
    )
    p["rows"] = [(y, c) for y, (_, c) in zip([80, 86, 86 + gap], p["rows"], strict=True)]
    p["superscript_rows"] = [1]
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "insufficient"
    assert ps[-1]["text"] == "为显著的结构性变化。"


@pytest.mark.parametrize("amount", ["3.5%；", "150万元。", "20％", "1,200元"])
def test_value_then_another_label_cannot_be_detached_from_preceding_label(amount):
    p = page(line("第一项业务口径："), line(amount), line("第二项业务口径："), line("15%"))
    _, ps = structure(source(), [], [p])
    assert not any(i["quality"] == "valid" for i in ps)
    assert p["segments"][0]["incomplete"]


def test_percentage_and_the_first_character_of_a_second_label_share_a_row():
    p = page(line("第一项存款利率："), line("0.3%；第"), line("二项存款利率："), line("0.8%；"))
    _, ps = structure(source(), [], [p])
    assert p["segments"][0]["incomplete"] and p["segments"][1]["continuation"]
    assert not any(i["quality"] == "valid" for i in ps)


def test_comparative_year_after_colon_is_still_a_complete_statement():
    p = page(line("发展计划如下："), line("2023年新增两条产线。"))
    _, ps = structure(source(), [], [p])
    assert ps[-1]["quality"] == "valid"


@pytest.mark.parametrize("conflict", ["以美元列示", "第一季度", "截至6月30日", "1-3月"])
def test_contradictions_after_header_stop_inheritance(conflict):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line(conflict),
            line("营业收入", "120", "100"),
        )
    )
    assert "revenue" not in m


@pytest.mark.parametrize(
    "declaration,subhead",
    [
        ("单位：元 币种：美元", line("其他")),
        ("单位：元", line("以美元列示")),
        ("单位：元", line(None, "1-3月", "1-3月")),
        ("单位：元", line("第一季度")),
        ("单位：元", line("项目", "2022年度", "2021年度")),
    ],
)
def test_summary_scope_cannot_conflict_with_primary_facts(declaration, subhead):
    m, _ = metrics(
        page(
            line(declaration),
            line("项目", "2023年", "2022年"),
            subhead,
            line("归属于上市公司股东的净利润", "150", "100"),
            line("归属于上市公司股东的扣除非经常性损益的净利润", "111", "48"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        )
    )
    assert m["profit"] == "150" and "adjusted_profit" not in m


@pytest.mark.parametrize(
    "period,headers",
    [
        ("2023H1", [line(None, "本报告期"), line("项目", None, "上年同期")]),
        ("2023Q1", [line(None, "2023年", "2022年"), line(None, "1-3月", "1-3月")]),
    ],
)
def test_summary_can_use_staggered_headers(period, headers):
    m, d = metrics(
        page(
            line("单位：元"),
            *headers,
            line("归属于上市公司股东的净利润", "150", "100"),
            line("归属于上市公司股东的扣除非经常性损益的净利润", "111", "48"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        ),
        period=period,
    )
    assert m["adjusted_profit"] == "111"
    assert len(d["cells"]["adjusted_profit"][0]["headers"]) >= 4


@pytest.mark.parametrize(
    "before,expected",
    [
        ("本期新增业务的营业收入1占总收", "insufficient"),
        ("本期新增业务的营业收入1", "insufficient"),
        ("本期新增业务的营业收入1。", "valid"),
        ("本期新增业务的营业收入。1", "valid"),
    ],
)
def test_footnote_mid_sentence_requires_context(before, expected):
    p = page(line(before), line("后续部分仍需查明。"))
    p["superscript_rows"] = [1]
    _, fragments = structure(source(), [], [p])
    assert fragments[0]["quality"] == "insufficient"
    assert fragments[1]["quality"] == expected


@pytest.mark.parametrize("marker", [2, 3, 4])
def test_ambiguous_digit_in_summary_is_not_a_financial_fact(marker):
    p = page(
        line("单位：元"),
        line("项目", "2023年度", "2022年度"),
        line("归属于上市公司股东的净利润", "120", "110"),
        line("归属于上市公司股东的扣除非经常性损益的净利润", "911", "80"),
        line("合并利润表"),
        line("单位：元"),
        line("项目", "2023年度", "2022年度"),
        line("归属于母公司股东的净利润", "120", "110"),
    )
    p["superscript_rows"] = [marker]
    m, _ = metrics(p)
    assert m["profit"] == "120" and "adjusted_profit" not in m


@pytest.mark.parametrize("text", ["83.48%。", "0.0001%；", "(21.234)%；", "2,456.32。"])
def test_numeric_only_fragment_is_not_prose(text):
    _, fragments = structure(source(), [], [page(line(text))])
    assert fragments[0]["quality"] == "insufficient"


@pytest.mark.parametrize(
    "name,label",
    [
        ("利润", "归属于母公司股东的净利润"),
        ("利润", "净利润"),
        ("利润", "本行股东的净利润"),
        ("现金流量", "经营活动产生的现金流量净额"),
        ("现金流量", "购建固定资产、无形资产和其他长期资产支付的现金"),
    ],
)
@pytest.mark.parametrize("suffix", ["同比增长率", "（万元）", "（美元）", "（%）", "(千元)"])
def test_statement_label_is_never_just_a_prefix(name, label, suffix):
    m, _ = metrics(
        page(
            line("合并" + name + "表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line(label + suffix, "120", "100"),
        )
    )
    assert not m


@pytest.mark.parametrize(
    "name,label,end,key",
    [
        ("利润", "五、净利润（净亏损以“-”号填", "列）", "net_profit"),
        ("利润", "1.归属于母公司股东的净利润", "（净亏损以“－”号填列）", "profit"),
        ("现金流量", "经营活动产生的现金流", "量净额", "operating_cash_flow"),
    ],
)
@pytest.mark.parametrize("suffix", ["", "（美元）", "同比增长率"])
def test_wrapped_statement_label_must_match_in_full(name, label, end, key, suffix):
    m, _ = metrics(
        page(
            line("合并" + name + "表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line(label),
            line(None, "120", "100"),
            line(end + suffix),
        )
    )
    if suffix:
        assert key not in m
    else:
        assert m[key] == "120"


def test_unrecognized_unit_cell_next_to_financial_label():
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "附注", "2023年度", "2022年度"),
            line("净利润", "（万元）", "120", "100"),
            line("归属于母公司股东的净利润", "5", "100", "50"),
        )
    )
    assert "net_profit" not in m and m["profit"] == "100"


@pytest.mark.parametrize(
    "where,conflict",
    [
        ("pre", "2022年第一季度"),
        ("pre", "2022年度"),
        ("pre", "第一季度"),
        ("pre", "单位：千元"),
        ("pre", "以美元列示"),
        ("pre", "币种：港币"),
        ("pre", "单位：元（除特别注明外）"),
        ("header", "单位：万元"),
        ("header", "2022年第一季度"),
        ("header", "2023年1-3月"),
        ("between", "单位：万元"),
        ("between", "以美元列示"),
        ("between", "第一季度"),
        ("between", "以当地币种列报"),
        ("end", "（万元）"),
        ("end", "（美元）"),
        ("end", "（千元）"),
        ("end", "（%）"),
        ("end", "（元）（元）"),
        ("end", "同比增长率"),
        ("note", "（美元）"),
        ("note", "（千元）"),
        ("note", "（万元）"),
        ("post", "（美元）"),
        ("post", "（千元）"),
        ("post", "（万元）"),
    ],
)
def test_summary_scope_includes_every_label_and_declaration(where, conflict):
    def extra(key):
        return [line(conflict)] if where == key else []

    label = "归属于上市公司股东的扣除非经常性损益的净利润"
    m, _ = metrics(
        page(
            *extra("pre"),
            line("单位：元"),
            line("项目", "本报告期", "上期"),
            *extra("header"),
            line("归属于上市公司股东的净利润", "150", "100"),
            *extra("between"),
            line(
                label + (conflict if where == "end" else ""),
                "111",
                "48",
                *([conflict] if where == "note" else []),
            ),
            *extra("post"),
            line("合并利润表"),
            line("单位：元"),
            line("项目", "本期发生额", "上期发生额"),
            line("归属于母公司股东的净利润", "150", "100"),
        )
    )
    assert m["profit"] == "150" and "adjusted_profit" not in m


@pytest.mark.parametrize("unit_tail", ["（元）", "（万元）", "（美元）", "利润增长率"])
def test_summary_unit_after_wrapped_numeric_label_is_part_of_scope(unit_tail):
    p = page(
        line("项目", "2023年", "2022年"),
        line("营业收入（元）", "700", "450"),
        line("归属于上市公司股东的净利"),
        line(None, "150", "100"),
        line("润（元）"),
        line("归属于上市公司股东的扣除"),
        line("非经常性损益的净利润", "111", "48"),
        line(unit_tail),
        line("经营活动产生的现金流量净额（元）", "80", "50"),
        line("合并利润表"),
        line("单位：元"),
        line("项目", "本期发生额", "上期发生额"),
        line("归属于母公司股东的净利润", "150", "100"),
    )
    m, d = metrics(p)
    if unit_tail == "（元）":
        assert m["adjusted_profit"] == "111"
        assert "123.pdf#page=1&row=8" in d["cells"]["adjusted_profit"][0]["headers"]
    else:
        assert "adjusted_profit" not in m


@pytest.mark.parametrize("inline", [False, True])
def test_standalone_note_without_amount_is_not_part_of_label(inline):
    p = page(
        line("单位：元"),
        line("项目", "2023年", "2022年"),
        line("归属于上市公司股东的净利润", "150", "100"),
        line("归属于上市公司股东的扣除"),
        line("（2）", "111", "48") if inline else line("（2）"),
        line("非经常性损益的净利润", "111", "48"),
        line("合并利润表"),
        line("单位：元"),
        line("项目", "本期发生额", "上期发生额"),
        line("归属于母公司股东的净利润", "150", "100"),
    )
    p["superscript_rows"] = [5]
    m, d = metrics(p)
    if inline:
        assert "adjusted_profit" not in m
    else:
        assert m["adjusted_profit"] == "111"
        assert d["cells"]["adjusted_profit"][0]["label_rows"] == [
            "123.pdf#page=1&row=4",
            "123.pdf#page=1&row=6",
        ]


@pytest.mark.parametrize("head", ["0.79个百分点；该业务量1与营业收入", "3.10.6主要合营企业1"])
def test_ordinal_lookalikes_do_not_clear_footnote_continuation(head):
    p = page(line(head), line("的比重较上年末上升。"))
    p["superscript_rows"] = [1]
    _, fragments = structure(source(), [], [p])
    assert all(f["quality"] == "insufficient" for f in fragments)


@pytest.mark.parametrize(
    "label,sheet,metric",
    [
        ("归属于母公司股东的净利润", "利润", "profit"),
        ("净利润", "利润", "net_profit"),
        ("营业收入", "利润", "revenue"),
        ("经营活动产生的现金流量净额", "现金流量", "operating_cash_flow"),
        ("购建固定资产和其他资产支付的现金", "现金流量", "capex"),
        ("存货", "资产负债", "inventory"),
    ],
)
@pytest.mark.parametrize(
    "suffix",
    ["（万元）", "（美元）", "（%）", "同比增长率", "单位：千元", "(USD)", "比上年同期增减"],
)
def test_trailing_label_in_same_physical_column_not_a_supported_amount(
    label, sheet, metric, suffix
):
    dates = (
        ("2023年12月31日", "2022年12月31日")
        if sheet == "资产负债"
        else ("2023年度", "2022年度")
    )
    m, d = metrics(
        page(
            line("合并" + sheet + "表"),
            line("单位：元"),
            line("项目", *dates),
            line(label, "150", "100"),
            line(suffix),
        )
    )
    assert metric not in m
    assert d["issues"]["123.pdf#page=1&row=5"] == "ambiguous_label_continuation"


@pytest.mark.parametrize(
    "sibling",
    [
        "利息收入",
        "利息支出",
        "（一）按经营持续性分类",
        "营业成本",
        "销售费用",
        "净利润归属于：",
    ],
)
def test_recognized_next_account_does_not_poison_complete_previous_row(sibling):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("归属于母公司股东的净利润", "150", "100"),
            line(sibling),
            line("营业成本", "90", "70"),
        )
    )
    assert m["profit"] == "150" and m["cost"] == "90"


@pytest.mark.parametrize(
    "tail",
    [
        [line("（万元）", "1")],
        [line("（万", "元）")],
        [line("（净亏损以“-”号填列）"), line("（万元）")],
        [line("（净亏损以“-”号填列）"), line("增长率")],
    ],
)
def test_unit_or_ratio_cannot_hide_beside_note_or_below_loss_convention(tail):
    m, _ = metrics(
        page(
            line("合并利润表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("归属于母公司股东的净利润", "150", "100"),
            *tail,
            line("营业成本", "90", "70"),
        )
    )
    assert "profit" not in m and m["cost"] == "90"


def test_unit_on_extra_line_after_wrapped_label():
    m, _ = metrics(
        page(
            line("合并现金流量表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("经营活动产生的现金流"),
            line(None, "32", "20"),
            line("量净额"),
            line("（千元）"),
        )
    )
    assert "operating_cash_flow" not in m


def test_numbered_financial_heading_is_a_new_item():
    m, _ = metrics(
        page(
            line("合并现金流量表"),
            line("单位：元"),
            line("项目", "2023年度", "2022年度"),
            line("经营活动产生的现金流量净额", "32", "20"),
            line("2.", "现金及现金等价物净变动情况："),
            line("现金期末余额", "70", "80"),
        )
    )
    assert m["operating_cash_flow"] == "32"
