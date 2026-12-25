"""R2–R4, R7–R8. Real source bytes and calendar positions, including gaps in the middle."""

import json
from dataclasses import replace
from datetime import UTC, timedelta
from decimal import Decimal, localcontext

import pytest

from datax.market import DAYS, HOLIDAY, close_at, instrument
from datax.metrics import calculate
from datax.publish import publish_daily
from datax.quality import normalize
from datax.query import MarketQuery
from datax.source import FIRST, SECOND, sample_row
from datax.storage import SnapshotReader, Store


def publish(root, rows):
    store = Store(root, clock=lambda: FIRST)
    receipt = publish_daily(store, "initial", rows, expected=None, computed_at=FIRST)
    assert not receipt.quarantine
    query = MarketQuery(SnapshotReader(root, authorize=lambda *_: True))
    return query, query.as_of(FIRST)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"code": "002"}, "identity_mismatch"),
        ({"kind": "index"}, "identity_mismatch"),
        ({"market": "other"}, "identity_mismatch"),
        ({"exchange": "other"}, "identity_mismatch"),
        ({"trade_date": 0.67}, "invalid_trade_date"),
        ({"trade_date": DAYS[20]}, "invalid_trade_date"),
        ({"trade_date": HOLIDAY}, "invalid_trade_date"),
        ({"volume_unit": "?"}, "unknown_volume_unit"),
        ({"volume": 0.5}, "invalid_volume_or_amount"),
        ({"amount_unit": "?"}, "invalid_volume_or_amount"),
        ({"price_unit": "point"}, "invalid_price_unit"),
        ({"basis": "forward_adjusted"}, "unsupported_basis"),
        ({"basis": None}, "unsupported_basis"),
        ({"estimated": "no"}, "unknown_quality"),
        ({"status": "projected"}, "unknown_quality"),
        ({"action": "unknown"}, "unknown_action"),
        ({"low": 23}, "invalid_ohlc"),
        ({"high": None}, "invalid_number"),
        ({"amount": -100}, "invalid_number"),
        ({"close": 0}, "invalid_price"),
        ({"close": True}, "invalid_number"),
        ({"close": "NaN"}, "invalid_number"),
        ({"close": "1e99"}, "invalid_number"),
        ({"close": "12.1234567"}, "invalid_number"),
    ],
)
def test_unusable_row_carries_a_locator_and_no_price(changes, reason):
    row = sample_row("S1", 20, **changes)
    item = normalize(row)
    bar = json.loads(item.value)
    assert (bar["file"], bar["line"], bar["expected_on"]) == ("S1.jsonl", 20, DAYS[19])
    assert item.raw == row.raw
    assert bar["flags"] == ["invalid", reason]
    assert bar["close"] is None


@pytest.mark.parametrize(
    "actual",
    [
        None,
        "2025-02-03",
        "2025-02-03T15:00:00",
        "2025-02-03T14:59:59+08:00",
        "2025-02-03T15:00:00+07:60",
        "2025-02-03T15:00:00+24:00",
        "2025-02-03T07:00:00-00:00",
        "2025-02-04T15:00:00+08:00",
        "0001-01-01T00:00:00+23:59",
        "9999-12-31T23:59:59-23:59",
    ],
)
def test_session_close_needs_a_valid_timestamp_with_offset(actual):
    delivery = normalize(sample_row("S1", 20, source_time=actual))
    assert json.loads(delivery.value)["flags"] == ["invalid", "invalid_source_time"]


@pytest.mark.parametrize("raw", [b"{}", b"[]", b"{", b"\xff", b'{"a":1,"a":2}'])
def test_bad_json_is_a_located_gap(raw):
    delivery = normalize(replace(sample_row("S1", 1), raw=raw))
    bar = json.loads(delivery.value)
    assert "invalid" in bar["flags"] and bar["line"] == 1
    assert delivery.raw == raw


def test_out_of_range_decimal_does_not_abort_other_lines(tmp_path):
    row = sample_row("S1", 20)
    raw = row.raw.replace(b'"close":20,', b'"close":1e1000000000000000000000,')
    query, view = publish(tmp_path, [replace(row, raw=raw), sample_row("S1", 21)])
    bar = view.bar("S1", DAYS[19])
    assert (bar["flags"], bar["line"]) == (["invalid", "decode_error"], 20)
    assert query.expand(view.source_reference, "S1", DAYS[19], as_of=FIRST) == raw
    assert view.bar("S1", DAYS[20])["strict_close"] == "21"


@pytest.mark.parametrize("literal", [b"NaN", b"Infinity", b"-Infinity"])
def test_invalid_json_constant_in_an_unused_field_is_still_a_gap(tmp_path, literal):
    row = sample_row("S1", 20)
    bad = row.raw[:-1] + b', "unused": ' + literal + b"}"
    rows = [sample_row("S1", n) for n in range(16, 20)]
    query, view = publish(tmp_path, [*rows, replace(row, raw=bad)])
    gap = view.bar("S1", DAYS[19])
    assert (gap["file"], gap["line"], gap["flags"]) == (
        "S1.jsonl",
        20,
        ["invalid", "decode_error"],
    )
    assert query.expand(view.source_reference, "S1", DAYS[19], as_of=FIRST) == bad
    result = view.metric("S1", DAYS[19], "MA5")
    assert result["value"] is None and result["valid_days"] == 4


def test_wrong_locator_cannot_create_a_revision_for_the_same_bytes(tmp_path):
    row = sample_row("S1", 20)
    query, view = publish(tmp_path, [row])
    with pytest.raises(ValueError, match="line does not match"):
        replace(row, sequence=2, delivery_id="moved", line=1)
    current = query.as_of(SECOND)
    assert current.snapshot == view.snapshot
    assert current.bar("S1", DAYS[19])["revision"] == 1


def test_r2_wrong_security_or_bad_date_cannot_supply_a_window(tmp_path):
    rows = [sample_row("S1", n) for n in range(1, 6)]
    rows[2] = sample_row("S1", 3, code="002")
    rows[3] = sample_row("S1", 4, trade_date=0.67)
    query, view = publish(tmp_path, rows)
    result = view.metric("S1", DAYS[4], "MA5")
    assert result["value"] is None
    assert [i["day"] for i in result["inputs"]] == [DAYS[0], DAYS[1], DAYS[4]]
    for n, reason in [(3, "identity_mismatch"), (4, "invalid_trade_date")]:
        date = DAYS[n - 1]
        assert {"day": date, "reasons": ["invalid", reason]} in result["gaps"]
        assert query.expand(view.source_reference, "S1", date, as_of=FIRST) == rows[n - 1].raw
    assert view.bar("S2", DAYS[2])["flags"] == ["missing"]


def test_r3_identity_and_unit_proof(tmp_path):
    assert instrument("S1").name == instrument("I1").name
    assert instrument("S1").code == instrument("I1").code
    stock = sample_row("S1", 1, volume=2)
    shares = sample_row("S1", 2, volume=2, volume_unit="share")
    unknown = sample_row("I1", 2, volume=2, volume_unit="lot")
    _, view = publish(tmp_path, [stock, shares, unknown, sample_row("I1", 1)])
    one = view.bar("S1", DAYS[0])
    assert (one["original_volume"], one["original_volume_unit"]) == ("2", "lot")
    assert (one["volume"], one["volume_unit"], one["amount_unit"]) == (200, "share", "CNY")
    assert view.bar("S1", DAYS[1])["volume"] == 2
    assert view.bar("I1", DAYS[0])["price_unit"] == "point"
    assert view.bar("I1", DAYS[1])["flags"] == ["invalid", "unknown_volume_unit"]
    assert view.metric("I1", DAYS[0], "MA20")["unit"] == "point"
    assert view.metric("S1", DAYS[0], "MA20")["unit"] == "CNY"
    with pytest.raises(LookupError):
        view.bar("001", DAYS[0])


def test_equivalent_text_and_offsets_do_not_create_a_revision(tmp_path):
    row = sample_row("S1", 20)
    other = sample_row(
        "S1",
        20,
        sequence=2,
        received_at=SECOND,
        source_time=close_at(DAYS[19]).astimezone(UTC).isoformat(),
        close="20.000000",
        low="19.000",
        high="25.0",
        open="20.00",
        amount="20000.0000",
        volume="10.0000",
    )
    assert other.raw != row.raw
    assert normalize(other).value == normalize(row).value
    _, view = publish(tmp_path, [row])
    store = Store(tmp_path, clock=lambda: SECOND)
    same = publish_daily(
        store, "confirmation", [other], expected=view.source_reference, computed_at=SECOND
    )
    assert (same.revisions, same.reference) == (0, view.source_reference)


def test_r4_stale_fallback_estimate_and_missing_are_distinct(tmp_path):
    old = "2024-11-01T15:00:00+08:00"
    rows = [sample_row("S1", n) for n in range(15, 20)]
    rows.extend(
        [
            sample_row("S1", 20, status="previous_close", source_time=old, close=15),
            sample_row("S2", 20, estimated=True),
            sample_row("S3", 20),
            sample_row("S4", 20, source_time=old, estimated=True),
        ]
    )
    _, view = publish(tmp_path, rows)
    fallback = view.bar("S1", DAYS[19])
    assert (fallback["observed_on"], fallback["previous_close"]) == ("2024-11-01", "15")
    assert fallback["strict_close"] is None
    ret = view.metric("S1", DAYS[19], "RETURN5")
    assert ret["value"] is None and ret["valid_days"] == 5
    assert view.cross_section(["S1", "S2", "S3", "S4", "S5", "S3"], DAYS[19]) == {
        "requested": 6,
        "duplicates": 1,
        "eligible": {"S3": "220"},
        "excluded": {
            "S1": ["stale", "fallback"],
            "S2": ["estimated"],
            "S4": ["stale", "estimated"],
            "S5": ["missing"],
        },
    }


def test_r7_exchange_calendar_and_holes_never_extend_the_window(tmp_path):
    assert DAYS[6:8] == ("2025-01-14", "2025-01-16")
    assert HOLIDAY not in DAYS
    with pytest.raises(ValueError, match="calendar"):
        close_at(HOLIDAY)
    with pytest.raises(ValueError, match="before"):
        sample_row("S1", 1, received_at=close_at(DAYS[0]) - timedelta(seconds=1))
    cases = {"S1": "missing", "S2": "suspended", "S3": "fetch_failed", "S4": "observed"}
    rows = [
        sample_row(entity, n, status=status if n == 11 else "observed")
        for entity, status in cases.items()
        for n in range(1, 32)
        if (entity, n) != ("S1", 11)
    ]
    _, view = publish(tmp_path, rows)
    for entity, status in cases.items():
        ma = view.metric(entity, DAYS[20], "MA20")
        if entity == "S4":
            assert ma["value"] == "311.50000000"
            assert [i["day"] for i in ma["inputs"]] == list(DAYS[1:21])
        else:
            assert ma["value"] is None and ma["valid_days"] == 19
            assert ma["gaps"] == [{"day": DAYS[10], "reasons": [status]}]
            assert ma["inputs"][0]["day"] == DAYS[1]
            assert view.metric(entity, DAYS[29], "MA20")["value"] is None
            assert view.metric(entity, DAYS[30], "MA20")["value"] is not None
            # A middle day matters even when both return endpoints exist.
            assert view.metric(entity, DAYS[13], "RETURN5")["value"] is None


def test_r8_split_is_not_smoothed(tmp_path):
    rows = [sample_row("S1", n) for n in range(1, 20)]
    rows.append(sample_row("S1", 20, action="split", open=10, high=10, low=10, close=10))
    _, view = publish(tmp_path, rows)
    event = view.metric("S1", DAYS[19], "RETURN5")
    assert view.bar("S1", DAYS[19])["strict_close"] == "10"
    assert event["value"] == "-0.33333333"
    assert event["events"] == [{"day": DAYS[19], "action": "split"}]
    assert event["definition"]["basis"] == "unadjusted"
    with pytest.raises(ValueError, match="adjustment"):
        view.metric("S1", DAYS[19], "RETURN5", basis="adjusted")


def test_fixed_precision_and_no_zero_denominator():
    with localcontext() as ctx:
        ctx.prec = 3
        assert calculate("RETURN5", tuple(map(Decimal, range(15, 21)))) == Decimal("0.33333333")
    for window in [(0, 1, 2, 3, 4, 5), (1, 2, 3, 4, 5), (1, 2, 0, 4, 5, 6)]:
        with pytest.raises(ValueError, match="complete window"):
            calculate("RETURN5", tuple(map(Decimal, window)))
