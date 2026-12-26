"""All exchanges, payloads and statement amounts here are synthetic. No SDK installed."""

import json
import sys
from datetime import date
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from datax.reports.finance import derive
from datax.reports.source import Source

# The experiment intentionally lives outside the installed DataX package.
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from experiments.finance import archive, capture, compare, fields, replay, supplement

DAY = "2024-06-30"
WINDOW = ["2022-12-31", "2024-09-30"]
FAKE = "609999.SH"


def series(name, ds, data):
    s = archive.Series(name, ds, FAKE, "ok")
    s.insert(DAY, archive.Row({}, "/data", data))
    return {(name, ds): s}


@pytest.mark.parametrize(
    ("metric", "values", "answer"),
    [
        ("gross_margin_delta", [90, 120, 70, 100], "-5"),
        ("net_margin", [7, 120], "5.833333"),
        ("cash_profit_ratio", [-10, 5], "-2"),
        ("adjusted_profit_yoy", [15, 10], "50"),
        ("inventory_change", [40, 100], "-60"),
    ],
)
def test_equations(metric, values, answer):
    assert compare.calculate(metric, list(map(D, values))) == D(answer)
    assert compare.calculate(metric, [D(2), D(0)]) is None
    assert compare.calculate(metric, [D(2), D(-2)]) is None


def test_ordinary_income_is_not_total_income():
    cat = series("cn", "income", [{"index": "营业总收入", "2024": D("5.33")}])
    unmatched = fields.measure(cat, "cn", "revenue", DAY, False)
    assert unmatched["value"] == 53300
    result = compare.compare({"unit": "元", "value": "53300"}, unmatched)
    assert result["status"] == "metric_mismatch" and "delta" not in result
    assert fields.measure(cat, "cn", "revenue", DAY, True)["issue"] == "field_absent"
    cat = series("em", "income", {"TOTAL_OPERATE_COST": 500, "OPERATE_COST": 450})
    assert fields.measure(cat, "em", "cost", DAY, False)["value"] == 450


def test_industry_and_period_constraints():
    cat = series("em", "balance", {"CONTRACT_LIAB_YOY": 35})
    assert fields.measure(cat, "em", "cost", DAY, True)["issue"] == "NOT_APPLICABLE"
    assert fields.ratio(cat, "em", "gross_margin_delta", DAY, True)["issue"] == "NOT_APPLICABLE"
    assert fields.measure(cat, "em", "net_interest_income", DAY, False)["issue"] == (
        "NOT_APPLICABLE"
    )
    item = fields.measure(cat, "em", "contract_liabilities", DAY, True, growth=True)
    assert item["issue"] == "period_mismatch"
    assert compare.annual_reference(DAY, "contract_liabilities") == "2023-12-31"
    assert compare.annual_reference(DAY, "profit") == "2023-06-30"
    bank = series("em", "cash", {"CONSTRUCT_LONG_ASSET": -2200})
    assert fields.measure(bank, "em", "capex", DAY, True)["issue"] == "cash_direction"


@pytest.mark.parametrize(
    ("value", "outcome"),
    [(None, "upstream_null"), ("--", "upstream_null"), ("NaN", "invalid_number"), (0, "equal")],
)
def test_non_numbers_are_never_zero(value, outcome):
    cat = series("em", "cash", {"NETCASH_OPERATE": value})
    item = fields.measure(cat, "em", "operating_cash_flow", DAY, False)
    assert compare.compare({"unit": "元", "value": "0"}, item)["status"] == outcome
    cat["em", "cash"].outcome = "http_status"
    item = fields.measure(cat, "em", "operating_cash_flow", DAY, False)
    assert item["issue"] == "request_http_status"


def test_only_display_resolution_propagates():
    cat = series("cn", "income", [{"index": "营业收入", "2024": D("0.12")}])
    record = fields.measure(cat, "cn", "revenue", DAY, True)
    assert record["raw_unit"] == "万元" and record["value"] == D(1200)
    assert record["pointers"] == ["/data/0/2024"]
    for value, status in [(1150, "display_precision"), (1149, "unexplained"), (1200, "equal")]:
        result = compare.compare({"unit": "元", "value": value}, record)
        assert result["status"] == status
        assert result["relative_abs"] == abs(D(1200 - value) / value)
    left = record | {"slot": "revenue.current"}
    right = record | {"slot": "revenue.comparison", "value": D(1000)}
    result = compare.computed("revenue_yoy", [left, right], "%")
    assert result["value"] == 20 and result["range"] == [D("9.523810"), D("31.578947")]
    right["value"] = D(50)
    assert compare.computed("revenue_yoy", [left, right], "%")["issue"] == (
        "nonpositive_denominator"
    )


def test_sina_repeated_title_and_scope():
    term = dict(
        item_field="NPCUT",
        item_title="扣非净利润",
        item_source="ysb",
        item_value="30",
        item_tongbi=D("0.12"),
    )
    values = [term, term.copy()]
    cat = series("sina", "main", values)

    def growth():
        return fields.measure(cat, "sina", "adjusted_profit", DAY, False, growth=True)

    assert growth()["value"] == 12 and len(growth()["pointers"]) == 2
    values[1]["item_tongbi"] = D("0.11")
    assert growth()["issue"] == "multiple_values"
    values[1] = term | {"item_title": "净利润"}
    assert growth()["issue"] == "metric_mismatch"
    values[1] = term | {"item_source": "fzb"}
    assert growth()["issue"] == "metric_mismatch"
    values[1] = term | {"item_field": "OPNCFTONP"}
    assert fields.ratio(cat, "sina", "cash_profit_ratio", DAY, False)["issue"] == (
        "metric_mismatch"
    )


@pytest.mark.parametrize(
    ("report_fields", "error"),
    [
        ({"rCurrency": "USD"}, "unit_mismatch"),
        ({"rType": "母公司"}, "scope_mismatch"),
        ({"data_source": "预披露"}, "unconfirmed_statement"),
        ({}, None),
    ],
)
def test_sina_report_filters(report_fields, error):
    spec = {
        "url": capture.SINA,
        "params": dict(paperCode="sh609999", source="lrb", type="0", page="1", num="1000"),
    }
    data = {
        "report_date": [{"date_value": "20240630", "date_type": 2}],
        "report_list": {
            "20240630": dict(rCurrency="CNY", rType="合并期末", data_source="定期报告", data=[])
            | report_fields
        },
    }
    example = {"result": {"status": {"code": 0}, "data": data}}
    s = archive.Series("sina", "income", FAKE, "ok")
    archive._sina(s, spec, example, {}, WINDOW)
    assert s.rows[DAY].issue == error
    archive._sina(s, spec, example, {}, WINDOW)
    assert s.rows[DAY].issue == "multiple_versions"
    spec["params"]["paperCode"] = "sz609999"
    with pytest.raises(ValueError, match="Sina code"):
        archive._sina(s, spec, example, {}, WINDOW)


def test_em_catalogue_and_separate_quarter():
    s = archive.Series("em", "income", FAKE, "ok")
    url = archive.EM_BASE + "NewFinanceAnalysis/lrb"
    spec = {
        "url": url + "DateAjaxNew",
        "params": dict(reportDateType="0", code="SH609999", companyType="4"),
    }
    row = {
        "SECUCODE": FAKE,
        "SECURITY_CODE": FAKE[:6],
        "REPORT_DATE": DAY,
        "REPORT_TYPE": "中报",
        "CURRENCY": "CNY",
        "ORG_TYPE": "通用",
    }
    payload = {"data": [row]}
    archive._em(s, spec, payload, {}, False, WINDOW)
    assert s.history()["listed"]["count"] == 1 and s.history()["received"]["count"] == 0
    spec["url"] = url + "AjaxNew"
    spec["params"].update(dates=DAY, reportType="2")
    with pytest.raises(ValueError, match="cumulative"):
        archive._em(s, spec, payload, {}, False, WINDOW)
    spec["params"]["reportType"] = "1"
    archive._em(s, spec, payload, {}, False, WINDOW)
    assert s.history()["received"]["count"] == 1
    row["SECUCODE"] = FAKE.replace("SH", "SZ")
    with pytest.raises(ValueError, match="unexpected EM company"):
        archive._em(s, spec, payload, {}, False, WINDOW)


def test_cn_group_and_identity():
    s = archive.Series("cn", "income", FAKE, "ok")
    endpoint = capture.CN_TABLES["income"]
    args = {"scode": FAKE[:6], "sign": 1}
    spec = {"url": capture.CN + endpoint, "params": args}
    groups = dict(one=[], middle=[{"2024": 68, "index": "归属母公司净利润"}], three=[], year=[])
    record = dict(
        code=200,
        params={"dummy": args},
        path="/" + endpoint,
        data={"resultMsg": "success", "records": [groups]},
    )
    archive._cn(s, spec, record, {}, False, WINDOW)
    assert fields.field(s, DAY, "归属母公司净利润", "元")["value"] == 680000
    with pytest.raises(ValueError, match="unexpected CNINFO request"):
        archive._cn(s, spec, record, {}, True, WINDOW)


def test_capture_deduplicates_and_pauses_denied_host(monkeypatch, tmp_path):
    class Response:
        def json(self):
            return json.loads(self._content)

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(Response=Response))
    client = Mock()
    client.get.side_effect = [
        SimpleNamespace(status_code=200, content=b'{"ok": true}'),
        SimpleNamespace(status_code=429, content=b"{}"),
    ]
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)
    recorder = capture.Capture(tmp_path, client, 2023)
    for _ in range(2):
        assert recorder.get(capture.SINA, {"field": 1}).json() == {"ok": True}
    assert client.get.call_count == 1
    with pytest.raises(capture.StopAccess, match="http_status"):
        recorder.get(capture.SINA, {"field": 2})
    assert recorder.delay == 10
    restart = capture.Capture(tmp_path, client, 2023)
    with pytest.raises(capture.StopAccess, match="host_paused"):
        restart.get(capture.SINA, {"field": 3})
    with pytest.raises(ValueError, match="unexpected endpoint"):
        restart.get("https://example.invalid", {})
    assert client.get.call_count == 2
    key = recorder.requests[0]
    (tmp_path / "wire" / key / "body").write_bytes(b"edited")
    with pytest.raises(ValueError, match="body changed"):
        archive.packet(tmp_path, key, {})
    with pytest.raises(ValueError, match="damaged"):
        restart.get(capture.SINA, {"field": 1})


def test_supplement_dependent_locations():
    pages = [{"rows": [[10, [[1, 2, "4.56"]]]]}]
    sample = {"source": {"document": "991"}, "pages": pages}
    locator = "991.pdf#page=1&row=1&column=1"
    assert supplement.cell(sample, locator, "百万元")["value"] == 4560000
    with pytest.raises(ValueError, match="unbound"):
        supplement.cell(sample, locator.replace("991", "992"), "元")
    with pytest.raises(ValueError, match="duplicate"):
        archive.decode(b'{"value": 1, "value": 2}')


def report_fixture(tmp_path, period, document):
    original = tmp_path / f"{document}.pdf"
    original.write_bytes(b"%PDF-fixture")
    src = Source(
        symbol=FAKE,
        company="模拟制造",
        legal_name="模拟制造股份有限公司",
        document=document,
        period=period,
        kind="全文",
        pages=1,
        url="https://example.invalid/item",
        disclosed_on=date(2024, 10, 15),
        path=original,
        pdf_sha256=archive.digest(original.read_bytes()),
    )
    cells = {
        "revenue": [
            dict(
                raw=str(amount),
                unit="元",
                amount=str(amount),
                comparison="上年同期",
                section="合并利润表",
                page=1,
                locator=f"{src.locator(1)}&row=1&column={i}",
            )
            for i, amount in enumerate([1200, 1000], 1)
        ]
    }
    facts, _ = derive(src, cells, {})
    return src, {"identity": {"code": 1}, "cells": cells, "facts": facts}


def test_replay_is_append_only_and_counts_missing_requests(monkeypatch, tmp_path):
    network = tmp_path / "network"
    capture.Capture(network, None, 2023)
    (tmp_path / "manifest").write_bytes(b"synthetic")
    fixtures = [
        report_fixture(tmp_path, period, str(i))
        for i, period in enumerate(("2023FY", "2024Q1", "2024H1", "2024Q3"), 1)
    ]
    docs = {
        src.document: {"source": src.model_dump(mode="json"), "state": "primary"}
        for src, _ in fixtures
    }
    monkeypatch.setattr(replay, "manifest", lambda _: {"documents": docs})
    monkeypatch.setattr(replay, "load", lambda _, d: fixtures[int(d["source"]["document"]) - 1])
    out = tmp_path / "v1"
    sha = replay.replay(tmp_path, network, out, 2023, [])
    with localcontext() as ctx:
        ctx.prec = 3
        assert replay.replay(tmp_path, network, tmp_path / "v2", 2023, []) == sha
    summary = json.loads((out / "summary.json").read_text())
    for stats in summary["providers"].values():
        assert stats["raw"]["status"] == {"request_not_attempted": 8}
        assert stats["recomputed"]["status"] == {"request_not_attempted": 4}
    with pytest.raises(FileExistsError):
        replay.replay(tmp_path, network, out, 2023, [])
    with pytest.raises(ValueError, match="fingerprint changed"):
        replay.replay(tmp_path, network, tmp_path / "bad", 2023, [], trace="0" * 64)
    fixtures[0][1]["facts"][1]["value"] = "10"
    with pytest.raises(ValueError, match="PDF formula"):
        replay.replay(tmp_path, network, tmp_path / "bad", 2023, [])


def cn_history(dataset, rows, when="2024-06-29T17:00:00+00:00"):
    series = archive.Series("cn", dataset, FAKE, "ok")
    args = {"scode": FAKE[:6]}
    endpoint = capture.CN_TABLES[dataset]
    spec = {"url": capture.CN + endpoint, "params": args}
    payload = dict(
        code=200,
        path="/" + endpoint,
        params={"test": args},
        data={"resultMsg": "success", "records": rows},
    )
    archive._cn(series, spec, payload, {"observed_at": when}, False, WINDOW)
    return series.history()


def test_future_event_excluded_with_utc_offset():
    actual = cn_history("capital", [{"VARYDATE": day} for day in [DAY, DAY, "2024-07-01"]])
    assert "per_period" not in actual
    assert actual["received"] == {"count": 2, "first": DAY, "last": "2024-07-01"}
    assert actual["events"] == {
        "received": 3,
        "on_or_before_observation": 2,
        "after_observation": 1,
    }
    assert actual["data_to"] == DAY
    assert actual["future_dates_excluded"] == [
        {"date": "2024-07-01", "pointer": "/data/records/2"}
    ]


def test_holders_include_every_transmitted_quarter_and_profiles_have_no_periods():
    rows = [{"ENDDATE": f"{year}-{md}"} for year in range(2019, 2024) for md in archive.REPORT]
    history = cn_history("holders", rows)
    assert history["received"] == {"count": 20, "first": "2019-03-31", "last": "2023-12-31"}
    assert all(history["per_period"][md]["count"] == 5 for md in archive.REPORT)
    for dataset in ["profile", "identity"]:
        profile = cn_history(dataset, [{"SECCODE": FAKE[:6], "F002N": 1}])
        assert (
            profile["rows"] == 1 and "received" not in profile and "per_period" not in profile
        )


@pytest.mark.parametrize("dataset,rows", [("capital", [{}]), ("holders", [{"ENDDATE": None}])])
def test_cn_records_without_dates_must_not_disappear(dataset, rows):
    with pytest.raises(ValueError, match="missing CNINFO date"):
        cn_history(dataset, rows)


@pytest.mark.parametrize(
    ("key", "metric", "title", "wrong"),
    [
        ("SGPMARGIN", "gross_margin", "毛利率", "主营业务毛利率"),
        ("SNPMARGINCONMS", "net_margin", "销售净利率", "销售净利率（归母）"),
    ],
)
@pytest.mark.parametrize("duplicate", [True, False])
def test_numeric_agreement_cannot_override_changed_ratio_title(
    key, metric, title, wrong, duplicate
):
    field = dict(item_field=key, item_source="ysb", item_value="25.0", item_title=title)
    records = [field, field.copy()] if duplicate else [field]
    catalog = series("sina", "main", records)

    def result():
        value = fields.ratio(catalog, "sina", metric, DAY, False)
        return compare.compare({"unit": "%", "value": "25"}, value)

    assert result()["status"] == "equal"
    records[-1]["item_title"] = wrong
    assert result()["status"] == "metric_mismatch" and "delta" not in result()
    records[-1].pop("item_title")
    assert result()["status"] == "metric_mismatch"


def test_sina_dates_on_parent_amounts_on_nested_cells():
    spec = {
        "url": capture.SINA,
        "params": dict(paperCode="sh609999", source="lrb", type="0", page="1", num="1000"),
    }
    form = dict(
        rCurrency="CNY",
        rType="合并期末",
        data_source="定期报告",
        publish_date="20240715",
        update_time=123,
        data=[
            dict(
                item_field="BIZINCO", item_source="lrb", item_title="营业收入", item_value="500"
            )
        ],
    )
    data = {
        "report_date": [{"date_value": "20240630", "date_type": 2}],
        "report_list": {"20240630": form},
    }
    example = {"result": {"status": {"code": 0}, "data": data}}
    s = archive.Series("sina", "income", FAKE, "ok")
    archive._sina(s, spec, example, {}, WINDOW)
    catalog = {
        (name, ds): archive.Series(name, ds, FAKE, "not_attempted")
        for name, group in archive.ORDERS.items()
        for ds in group
    }
    catalog["sina", "income"] = s
    result = {"timing": [], "extras": [], "business": []}
    replay.supplemental(result, {"effective": DAY, "disclosed": "2024-07-15"}, catalog, False)
    item = next(r for r in result["timing"] if r.get("notice_matches"))
    assert item["pointer"] == "/result/data/report_list/20240630"
    assert item["updated"] == form["update_time"]
    linked = fields.measure(catalog, "sina", "revenue", DAY, False)
    assert linked["pointers"] == [item["pointer"] + "/data/0/item_value"]


def test_manual_annual_quarters_linked_to_current_report():
    src = SimpleNamespace(symbol=FAKE, period="2024Q3", document="992", pdf_sha256="sample")
    prior = {
        "source": {"document": "991", "period": "2023FY", "symbol": FAKE, "pdf_sha256": "sum"},
        "pages": [{"rows": [[10, [[1, 2, str(x)] for x in (20, 30, 50)]]]}],
    }
    locator = "992.pdf#page=1&row=1&column=1"
    current = {
        "source": {"document": "992"},
        "cells": {"adjusted_profit": [{"amount": "120", "locator": locator, "unit": "元"}]},
        "pages": [{"rows": [[10, [[1, 2, "120"], [3, 4, "20%"]]]]}],
    }
    manual = {
        "992": dict(
            report="2024Q3",
            symbol=FAKE,
            current_locator=locator,
            unit="元",
            source="sample",
            current="120",
            prior=None,
            reported_yoy_pct="20",
            reported_yoy_locator="992.pdf#page=1&row=1&column=2",
        )
    }
    quarters = [
        dict(quarter=q, locator=f"991.pdf#page=1&row=1&column={q}", unit="元", amount=amount)
        for q, amount in enumerate([20, 30, 50], 1)
    ]
    bridges = {
        "992": dict(symbol=FAKE, window="2024Q3", annual="991", inputs=quarters, total=100)
    }
    assert supplement.prior(src, current, prior, manual, bridges)["value"] == 100
    quarters[2]["quarter"] = 4
    with pytest.raises(ValueError, match="wrong quarterly bridge"):
        supplement.prior(src, current, prior, manual, bridges)
