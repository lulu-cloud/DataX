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
            line("单位：元"),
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
