"""Adversarial but entirely synthetic CSV rows. No access to local history."""

import csv
import io
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import localcontext

import pytest

from datax._objects import digest
from datax.csv_demo import FIRST, SYMBOL
from datax.csv_source import SESSIONS, CsvInput, identity, parse

BASE = dict(
    trade_date="20250926.0",
    ts_code=SYMBOL,
    open="20.0",
    low="19",
    high="21",
    close="20",
    pre_close="19",
    vol="12.0",
    amount="2.5000",
    adjustflag="3.0",
    trade_status="1.0",
    source="",
    quote_time="20250926160120.0",
    memo="",
)


def file(*changes, profile="lots"):
    rows = [dict(BASE, **fields) for fields in changes]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return CsvInput(SYMBOL, "trial", output.getvalue().encode(), profile)


def row(*, profile="lots", **fields):
    return parse(file(fields, profile=profile), FIRST)[1][0]


def test_exchange_scope_and_calendar():
    assert len(SESSIONS) == 242
    assert SESSIONS[19] == "2025-09-26"
    assert SESSIONS[-1] == "2026-08-31"
    for holiday in (
        "2025-10-08",
        "2026-01-02",
        "2026-02-23",
        "2026-04-06",
        "2026-05-05",
        "2026-06-19",
    ):
        assert holiday not in SESSIONS
    for stock in ("000001.SH", "600000.SZ", "0001.SZ", "000001", "999999.HK"):
        with pytest.raises(ValueError):
            identity(stock)
    assert identity("000001.SZ") == "CN.stock.000001.SZ"


@pytest.mark.parametrize(
    "flag,basis",
    [
        ("1", "backward"),
        ("2.0", "forward"),
        ("3", "unadjusted"),
        ("", "unknown"),
        ("forward", "unknown"),
        ("9", "unknown"),
    ],
)
def test_reported_price_basis_is_per_row(flag, basis):
    parsed = row(adjustflag=flag)
    assert parsed["basis"] == basis
    assert ("unknown_basis" in parsed["flags"]) == (basis == "unknown")


def test_volume_contract_and_stored_snapshot_have_different_multipliers():
    lots = row()
    direct = row(profile="baostock")
    snapshot = row(profile="archive", source="tencent_close_snapshot")
    unproven = row(profile="archive")
    assert lots["flags"] == direct["flags"] == snapshot["flags"] == []
    assert (lots["volume"], lots["amount"], lots["original_volume_unit"]) == (
        1200,
        "25000",
        "lot",
    )
    assert snapshot["volume"] == direct["volume"] == 12
    assert snapshot["amount"] == direct["amount"] == "2.5"
    assert snapshot["conversion"] == "snapshot_already_converted"
    assert unproven["volume"] is unproven["amount"] is None
    assert unproven["original_volume"] == "12.0" and unproven["flags"] == ["unknown_units"]
    with localcontext() as ctx:
        ctx.prec = 2
        assert row(amount="123456789012345.12345678")["amount"] == "1234567890123451234.5678"


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"trade_date": "0.67"}, "invalid_date"),
        ({"trade_date": "20260230"}, "invalid_date"),
        ({"trade_date": "2025-10-06"}, "not_session"),
        ({"ts_code": "609901.SH"}, "identity_mismatch"),
        ({"trade_status": "0.0", "close": "", "vol": ""}, "suspended"),
        ({"trade_status": "missing"}, "missing"),
        ({"trade_status": "fetch_failed"}, "fetch_failed"),
        ({"trade_status": "estimated"}, "estimated"),
        ({"is_estimated": "true"}, "estimated"),
        ({"amount_estimated": "maybe"}, "invalid_quality"),
        ({"trade_status": "previous_close"}, "fallback"),
        ({"source": "previous_close"}, "fallback"),
        ({"trade_status": "2"}, "unknown_status"),
        (
            {"source": "tencent_close_snapshot", "profile": "archive", "quote_time": ""},
            "missing_quote_time",
        ),
        ({"source": "tencent_qfq", "profile": "archive"}, "estimated"),
        ({"source": "other", "profile": "archive"}, "unknown_source"),
        ({"source": "other"}, "provider_mismatch"),
        ({"quote_time": "20250925150000"}, "stale"),
        ({"quote_time": "20250926145000"}, "invalid_quote_time"),
        ({"quote_time": "20250927150100"}, "invalid_quote_time"),
        ({"quote_time": "20250926156100"}, "invalid_quote_time"),
        ({"quote_time": "0.67"}, "invalid_quote_time"),
        ({"open": "NaN"}, "invalid_number"),
        ({"close": "-1"}, "invalid_number"),
        ({"close": "22"}, "invalid_ohlc"),
        ({"high": "0"}, "invalid_ohlc"),
        ({"vol": "1.1"}, "fractional_volume"),
        ({"vol": "0"}, "zero_volume"),
        ({"amount": "0"}, "zero_amount"),
    ],
)
def test_quality_reasons(changes, reason):
    assert reason in row(**changes)["flags"]


def test_source_time_is_not_import_time():
    case = file({})
    with pytest.raises(ValueError, match="timezone-aware"):
        replace(case, first_seen_at=datetime(2025, 1, 1))
    with pytest.raises(ValueError, match="order"):
        replace(case, first_seen_at=FIRST, fetched_at=FIRST - timedelta(seconds=1))
    with pytest.raises(ValueError, match="future"):
        parse(replace(case, fetched_at=FIRST + timedelta(seconds=1)), FIRST)
    early = replace(
        case, source_published_at=datetime.fromisoformat("2025-09-26T14:00:00+08:00")
    )
    assert "before_session_close" in parse(early, FIRST)[1][0]["flags"]


def test_physical_lines_survive_bom_crlf_filtering_multiline_and_bad_utf8(tmp_path):
    data = file({"trade_date": "20240701"}, {"memo": "一行\n二行"}, {"memo": "bad"})
    content = b"\xef\xbb\xbf" + data.content.replace(b"bad", b"\xff").rstrip(b"\r\n")
    path = tmp_path / f"{SYMBOL}_daily.csv"
    path.write_bytes(content)
    source = CsvInput.read(path, SYMBOL, "trial", profile="lots")
    archive, (valid, invalid) = parse(source, FIRST)
    assert invalid["day"] == valid["day"] == "2025-09-26"
    assert invalid["flags"] == ["invalid", "malformed_row"]
    assert source.manifest()["file_digest"] == digest(content)
    assert b"20240701" not in archive
    locator = valid["locator"]
    assert (locator["line"], locator["end_line"]) == (3, 4)
    expected = b"".join(content.splitlines(True)[2:4])
    assert archive[locator["offset"] : locator["offset"] + locator["size"]] == expected
    assert locator["row_digest"] == digest(expected)
    assert invalid["locator"]["line"] == 5
    assert path.read_bytes() == content
    with pytest.raises(ValueError, match="regular file"):
        CsvInput.read(path, "609902.SH", "trial")
    link = tmp_path / "link" / path.name
    link.parent.mkdir()
    link.symlink_to(path)
    with pytest.raises(ValueError, match="regular file"):
        CsvInput.read(link, SYMBOL, "trial")


def test_unreliable_record_boundaries_never_become_good_data():
    case = file({})
    for content in [case.content + b'"open', b"bad\n", case.content.replace(b"memo", b"close")]:
        with pytest.raises(ValueError):
            parse(replace(case, content=content), FIRST)
