"""Synthetic, isolated report and market fixtures. No external calendar or quotes at runtime."""

import csv
import io
import json
import sys
from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import localcontext
from hashlib import sha256

import pytest

from datax import report_market
from datax.csv_source import SESSIONS as LEGACY
from datax.csv_source import CsvInput
from datax.report_calendar import SESSIONS
from datax.report_chart import ChartInput
from datax.report_market import Market

SYMBOL = "609900.SH"
DISCLOSED = date(2024, 4, 8)
CUTOFF = date(2024, 7, 8)
SCOPE = dict(disclosed_on=DISCLOSED, cutoff=CUTOFF)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Clock(datetime):
        value = datetime(2024, 9, 10, 8, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.value.astimezone(tz)

    monkeypatch.setattr(report_market, "datetime", Clock)
    return Clock


def _rows():
    return [
        dict(
            trade_date=day,
            ts_code=SYMBOL,
            open=99 + i,
            high=102 + i,
            low=98 + i,
            close=100 + i,
            vol=1 + i,
            amount="2.50",
            adjustflag="2.0",
            trade_status="1",
            source="",
            quote_time="",
            memo="",
        )
        for i, day in enumerate(SESSIONS[:130])
    ]


def _file(rows, profile="archive"):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=rows[0])
    writer.writeheader()
    writer.writerows(rows)
    return CsvInput(
        SYMBOL, "archive", stream.getvalue().encode("utf-8-sig"), profile, simulated=True
    )


def _chart():
    return dict(
        symbol=SYMBOL,
        source="tencent_unadjusted_daily",
        adjustment="unadjusted",
        fetched_at="2024-07-31T10:20:30+00:00",
        bars=[
            dict(
                trade_date=day.replace("-", ""),
                open=99 + i,
                high=102 + i,
                low=98 + i,
                close=100 + i,
                volume=None,
            )
            for i, day in enumerate(SESSIONS[:130])
        ],
    )


def _metrics(view):
    return {m["name"]: m for m in view["metrics"]}


def test_exchange_notices_and_phase_3a_overlap():
    assert Counter(d[:4] for d in SESSIONS) == {"2024": 242, "2025": 243, "2026": 242}
    assert tuple(d for d in SESSIONS if "2025-09-01" <= d <= "2026-08-31") == LEGACY
    for last, first in (
        ("2024-02-08", "2024-02-19"),
        ("2024-04-03", "2024-04-08"),
        ("2024-09-13", "2024-09-18"),
        ("2025-01-27", "2025-02-05"),
        ("2025-09-30", "2025-10-09"),
        ("2026-02-13", "2026-02-24"),
        ("2026-09-24", "2026-09-28"),
        ("2026-09-30", "2026-10-08"),
    ):
        assert SESSIONS[SESSIONS.index(last) + 1] == first


def test_indicators_units_complete_windows_and_disclosure_exclusion():
    source = _file(_rows(), "lots")
    with localcontext() as ctx:
        ctx.prec = 3
        market = Market(source)
    view = market.at(**SCOPE)
    assert view["retrospective_only"] and view["simulated"]
    assert view["basis"] == "forward" and view["fetched_at"] is None
    assert view["file_sha256"] == sha256(source.content).hexdigest()
    metrics = _metrics(view)
    assert len(metrics) == 18
    expected = {
        "OPEN": "159",
        "HIGH": "162",
        "LOW": "158",
        "CLOSE": "160",
        "VOLUME": "6100",
        "AMOUNT": "25000",
        "MA5": "158.00000000",
        "MA20": "150.50000000",
        "MA60": "130.50000000",
        "RETURN5": "0.03225806",
        "RETURN20": "0.14285714",
        "RETURN60": "0.60000000",
        "DRAWDOWN60": "0.00000000",
        "REL_VOLUME20": "0.20792079",
    }
    for name, value in expected.items():
        assert metrics["PRE_" + name]["value"] == value
    assert metrics["PRE_VOLUME"]["unit"] == "share"
    assert metrics["PRE_AMOUNT"]["unit"] == "CNY"
    assert metrics["POST_RETURN5"]["value"] == "0.03086420"
    for name, item in metrics.items():
        assert item["quality"] == ["ok"]
        assert item["start"] == item["inputs"][0]["day"]
        assert item["day"] == item["inputs"][-1]["day"]
        assert all(i["day"] != DISCLOSED.isoformat() for i in item["inputs"])
        if name.startswith("PRE_"):
            assert item["day"] == "2024-04-03"
        else:
            assert item["start"] == "2024-04-09"
    inputs = metrics["PRE_RETURN60"]["inputs"]
    assert tuple(i["day"] for i in inputs) == SESSIONS[:61]
    assert [i["line"] for i in inputs] == list(range(2, 63))
    assert metrics["POST_RETURN60"]["day"] == CUTOFF.isoformat()


def test_volatility_is_population_not_annualized_and_drawdown_is_peak_then_trough():
    rows = _rows()
    for index, row in enumerate(rows):
        price = 200 if index % 2 else 100
        row.update(open=price, high=price, low=price, close=price)
    metrics = _metrics(Market(_file(rows)).at(**SCOPE))
    assert metrics["PRE_VOLATILITY20"]["value"] == "0.75000000"
    assert metrics["PRE_DRAWDOWN60"]["value"] == "0.50000000"
    assert len(metrics["PRE_VOLATILITY20"]["inputs"]) == 21
    assert len(metrics["PRE_DRAWDOWN60"]["inputs"]) == 60
    for key in ("PRE_REL_VOLUME20", "PRE_VOLUME", "PRE_AMOUNT"):
        assert metrics[key]["quality"] == ["unknown_units"]
        assert metrics[key]["value"] is None and metrics[key]["inputs"] == []


def test_cutoff_closed_sessions_and_calendar_holiday_no_future_observations(clock):
    rows = _rows()
    market = Market(_file(rows))
    on_date = market.at(DISCLOSED, DISCLOSED)
    assert all(i["day"] < DISCLOSED.isoformat() for i in on_date["metrics"])
    assert "POST_RETURN5" not in _metrics(market.at(DISCLOSED, date(2024, 4, 15)))
    assert "POST_RETURN5" in _metrics(market.at(DISCLOSED, date(2024, 4, 16)))
    weekend = _metrics(market.at(date(2024, 4, 6), date(2024, 4, 15)))
    assert weekend["PRE_CLOSE"]["day"] == "2024-04-03"
    assert weekend["POST_RETURN5"]["start"] == "2024-04-08"
    for row in rows[61:]:
        row.update(open=10, high=10, low=10, close=10)
    corrected = Market(_file(rows)).at(DISCLOSED, DISCLOSED)
    assert corrected["snapshot"] != on_date["snapshot"]
    assert corrected["metrics"] == on_date["metrics"]
    with pytest.raises(ValueError):
        market.at(DISCLOSED, date(2024, 4, 7))
    for day in (date(2023, 12, 31), date(2024, 9, 11), date(2027, 1, 1), clock.value):
        with pytest.raises(ValueError):
            market.history(day)
    clock.value = datetime(2024, 4, 8, 6, 59, tzinfo=UTC)
    intraday = Market(_file(_rows()))
    with pytest.raises(ValueError, match="not yet closed"):
        intraday.at(DISCLOSED, DISCLOSED)
    assert intraday.history(date(2024, 4, 7))["snapshot"] != on_date["snapshot"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ts_code": "609901.SH"}, "identity_mismatch"),
        ({"adjustflag": ""}, "unknown_basis"),
        ({"adjustflag": "3"}, "incompatible_basis"),
        ({"source": "unknown"}, "unknown_source"),
        ({"trade_status": "0"}, "suspended"),
        ({"trade_status": "previous_close"}, "fallback"),
        ({"trade_status": "estimated"}, "estimated"),
        ({"quote_time": "20240102160000"}, "stale"),
        ({"vol": "0"}, "zero_volume"),
        ({"open": 999}, "invalid_ohlc"),
        ({"source": "tencent_close_snapshot", "quote_time": "20240402150000"}, "mixed_sources"),
        ("missing", "missing"),
        ("duplicate", "duplicate_record"),
    ],
)
def test_gap_never_skipped_or_spliced(changes, reason):
    rows = _rows()
    if changes == "missing":
        del rows[59]
    elif changes == "duplicate":
        rows.append(dict(rows[59]))
    else:
        rows[59].update(changes)
    metrics = _metrics(Market(_file(rows)).at(**SCOPE))
    assert metrics["PRE_CLOSE"]["value"] == "160"
    for key in ("PRE_MA5", "PRE_RETURN20", "PRE_VOLATILITY20", "PRE_DRAWDOWN60"):
        assert reason in metrics[key]["quality"]
        assert metrics[key]["value"] is None and metrics[key]["inputs"] == []
    assert metrics["POST_RETURN5"]["quality"] == ["ok"]


def test_retained_issues_warmup_and_frozen_query(monkeypatch):
    rows = _rows()
    rows += [dict(rows[0], trade_date=day) for day in ("invalid", "2024-02-09", "2024-09-07")]
    source = _file(rows)
    market = Market(source)
    copy = market.history(CUTOFF)
    assert copy["rows"][0]["metrics"]["MA60"]["quality"] == ["warmup"]
    assert [bar["day"] for bar in copy["issues"]] == [None, "2024-02-09"]
    assert copy["rows"][-1]["day"] == CUTOFF.isoformat()
    assert copy["snapshot"] == Market(source).history(CUTOFF)["snapshot"]
    copy["rows"][0]["candidates"][0]["close"] = "0"
    copy["source_version"]["file"] = ""
    monkeypatch.setattr(report_market, "_compute", lambda *_: pytest.fail("recomputation"))
    again = market.history(CUTOFF)
    assert again["rows"][0]["candidates"][0]["close"] == "100"
    assert again["source_version"]["file"] == f"{SYMBOL}_daily.csv"
    assert market.at(**SCOPE)["snapshot"] == again["snapshot"]


def test_expansion_pins_raw_multiline_csv_and_rejects_tampering():
    rows = _rows()
    rows[60]["memo"] = "a\nb"
    source = _file(rows)
    market = Market(source)
    view = market.at(**SCOPE)
    loc = _metrics(view)["PRE_CLOSE"]["inputs"][0]
    assert (loc["line"], loc["end_line"]) == (62, 63)
    for flag in (False, 1):
        with pytest.raises(PermissionError):
            market.expand(view, "PRE_CLOSE", 0, **SCOPE, allow_raw=flag)
    args = dict(**SCOPE, allow_raw=True)
    raw = market.expand(view, "PRE_CLOSE", 0, **args)
    assert raw in source.content and sha256(raw).hexdigest() == loc["row_sha256"]
    assert raw.endswith(b'"a\nb"\r\n')
    for index in (-1, 1, True):
        with pytest.raises(ValueError):
            market.expand(view, "PRE_CLOSE", index, **args)
    with pytest.raises(ValueError):
        market.expand(view, "PRE_AMOUNT", 0, **args)
    with pytest.raises(ValueError):
        market.expand(view, "POST_RETURN5", 0, **dict(args, cutoff=DISCLOSED))
    for key in ("disclosed_on", "symbol", "file", "file_sha256", "snapshot"):
        with pytest.raises(ValueError):
            market.expand(dict(view, **{key: "changed"}), "PRE_CLOSE", 0, **args)
    altered = deepcopy(view)
    _metrics(altered)["PRE_CLOSE"]["inputs"][0]["value"] = "0"
    with pytest.raises(ValueError):
        market.expand(altered, "PRE_CLOSE", 0, **args)
    market._raw[62, None] = b"broken"
    with pytest.raises(ValueError, match="digest"):
        market.expand(view, "PRE_CLOSE", 0, **args)


@pytest.mark.parametrize("indent", [None, 2])
def test_explicit_chart_original_object_and_unverified_quantity(tmp_path, indent):
    path = tmp_path / f"{SYMBOL}.json"
    obj = _chart()
    payload = json.dumps(obj, indent=indent).replace('"close": 160,', '"close": 160.00,')
    path.write_bytes(payload.encode())
    market = Market.read(path, SYMBOL, simulated=True)
    view = market.at(**SCOPE)
    assert view["basis"] == "unadjusted"
    assert view["source"] == "tencent_unadjusted_daily"
    assert view["fetched_at"] == "2024-07-31T10:20:30.000000+00:00"
    assert view["file_sha256"] == sha256(payload.encode()).hexdigest()
    items = _metrics(view)
    assert items["PRE_RETURN60"]["value"] == "0.60000000"
    assert "非总回报" in items["PRE_RETURN60"]["definition"]
    for name in ("PRE_VOLUME", "PRE_AMOUNT", "PRE_REL_VOLUME20"):
        assert items[name]["value"] is None and items[name]["quality"] == ["not_provided"]
    loc = items["PRE_CLOSE"]["inputs"][0]
    assert loc["json_pointer"] == "/bars/60"
    raw = market.expand(view, "PRE_CLOSE", 0, **SCOPE, allow_raw=True)
    assert raw in payload.encode() and b"160.00" in raw
    assert json.loads(raw) == obj["bars"][60]
    assert loc["line"] == payload[: payload.index(raw.decode())].count("\n") + 1
    assert loc["end_line"] == loc["line"] + raw.count(b"\n")
    assert loc["row_sha256"] == sha256(raw).hexdigest()


@pytest.mark.parametrize(
    "changes",
    [
        {"symbol": "609901.SH"},
        {"source": "other"},
        {"adjustment": "forward"},
        {"fetched_at": "2024-10-01T03:59:00Z"},
        {"fetched_at": "2024-03-10"},
        {"extra": "bad"},
        {"bars": []},
    ],
)
def test_chart_refuses_mismatched_metadata(changes):
    with pytest.raises(ValueError):
        Market(ChartInput(SYMBOL, json.dumps(dict(_chart(), **changes)).encode(), True))


def test_chart_corrupt_and_incomplete_day():
    obj = _chart()
    obj["fetched_at"] = "2024-04-03T06:59:59Z"
    obj["bars"][0]["trade_date"] = "20240230"
    obj["bars"][1]["open"] = 999
    obj["bars"][2]["open"] = True
    source = json.dumps(obj).encode()
    h = Market(ChartInput(SYMBOL, source, True)).history(DISCLOSED)
    assert "invalid_date" in h["issues"][0]["flags"]
    assert "invalid_ohlc" in h["rows"][1]["reasons"]
    assert "invalid_number" in h["rows"][2]["reasons"]
    assert "before_session_close" in h["rows"][60]["reasons"]
    for broken in (
        source.replace(b'"bars":', b'"bars": [], "bars":'),
        source.replace(b'"volume": null', b'"volume": 1'),
        source.replace(b'"volume": null', b'"volume": NaN'),
    ):
        with pytest.raises(ValueError):
            Market(ChartInput(SYMBOL, broken, True))


@pytest.mark.parametrize("chart", [True, False])
def test_history_cli_explicit_profile_identity_and_create_only(tmp_path, monkeypatch, chart):
    flag, ext = ("--chart-json", ".json") if chart else ("--csv", "_daily.csv")
    content = json.dumps(_chart()).encode() if chart else _file(_rows()).content
    path = tmp_path / (SYMBOL + ext)
    path.write_bytes(content)
    with pytest.raises(ValueError):
        Market.read(path, "609901.SH")
    link = tmp_path / ("609901.SH" + ext)
    link.symlink_to(path)
    with pytest.raises(ValueError):
        Market.read(link, "609901.SH")
    output = tmp_path / "report.json"
    args = ["program", flag, str(path), "--symbol", SYMBOL, "--simulated"]
    args.extend(["--cutoff", CUTOFF.isoformat(), "--output", str(output)])
    monkeypatch.setattr(sys, "argv", args)
    report_market.main()
    result = output.read_bytes()
    assert output.stat().st_mode & 0o777 == 0o600
    obj = json.loads(result)
    assert obj["simulated"] and obj["retrospective_only"]
    assert obj["rows"][-1]["day"] == CUTOFF.isoformat()
    assert obj["file"] == path.name
    with pytest.raises(FileExistsError):
        report_market.main()
    args[1] = "--csv" if chart else "--chart-json"
    with pytest.raises(SystemExit):
        report_market.main()
    assert path.read_bytes() == content and output.read_bytes() == result
    assert not list(tmp_path.glob(".market-*"))
