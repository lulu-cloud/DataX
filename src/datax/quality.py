"""Normalize one requested observation, keeping ineligible rows out of strict windows."""

import re
from datetime import datetime
from decimal import Decimal

from .catalog import Delivery
from .market import CLOSE, UNIVERSE, ZONE, encode, instrument
from .source import Row, decode


def _number(value: object) -> Decimal:
    if type(value) not in (str, int, Decimal) or not re.fullmatch(
        r"[0-9]{1,15}(\.[0-9]{1,6})?", str(value)
    ):
        raise ValueError("invalid_number")
    return Decimal(value)


def _text(value: Decimal) -> str:
    # Keep the source spelling in raw bytes only. 20 and 20.000000 are the same price.
    plain = format(value, "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _validate(row: Row, data: dict, bar: dict) -> None:
    if data.get("trade_date") != row.expected_day:
        raise ValueError("invalid_trade_date")
    expected = instrument(row.file_entity)
    matches = [
        item
        for item in UNIVERSE
        if item.valid_from <= row.expected_day <= item.valid_through
        and all(data.get(k) == getattr(item, k) for k in ("market", "exchange", "kind", "code"))
    ]
    if matches != [expected]:
        raise ValueError("identity_mismatch")
    status = data.get("status")
    if status in ("suspended", "fetch_failed", "missing"):
        bar["flags"] = [status]
        return
    if status not in ("observed", "previous_close") or type(data.get("estimated")) is not bool:
        raise ValueError("unknown_quality")
    if data.get("basis") != "unadjusted":
        raise ValueError("unsupported_basis")
    if data.get("price_unit") != expected.price_unit:
        raise ValueError("invalid_price_unit")
    if data.get("action") not in (None, "split"):
        raise ValueError("unknown_action")

    source_time = data.get("source_time")
    if (
        type(source_time) is not str
        or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", source_time
        )
        or source_time.endswith("-00:00")
    ):
        raise ValueError("invalid_source_time")
    try:
        observed = datetime.fromisoformat(source_time).astimezone(ZONE)
    except (ValueError, OverflowError):
        raise ValueError("invalid_source_time") from None
    actual_day = observed.date().isoformat()
    bar.update(source_time=observed.isoformat(), observed_on=actual_day)
    if observed.time() != CLOSE or actual_day > row.expected_day:
        raise ValueError("invalid_source_time")
    if actual_day < row.expected_day:
        bar["flags"].append("stale")
    if data["estimated"]:
        bar["flags"].append("estimated")
    close = _number(data.get("close"))
    if close <= 0:
        raise ValueError("invalid_price")
    if status == "previous_close":
        bar["flags"].append("fallback")
        bar.update(
            previous_close=_text(close), basis=data["basis"], price_unit=expected.price_unit
        )
        return

    volume = _number(data.get("volume"))
    amount = _number(data.get("amount"))
    unit = data.get("volume_unit")
    if unit == "lot" and expected.shares_per_lot:
        multiplier = expected.shares_per_lot
    elif unit == "share":
        multiplier = 1
    else:
        raise ValueError("unknown_volume_unit")
    if volume != int(volume) or data.get("amount_unit") != "CNY":
        raise ValueError("invalid_volume_or_amount")
    opened, high, low = (_number(data.get(k)) for k in ("open", "high", "low"))
    if not 0 < low <= min(opened, close) <= max(opened, close) <= high:
        raise ValueError("invalid_ohlc")
    bar.update(
        open=_text(opened),
        high=_text(high),
        low=_text(low),
        close=_text(close),
        price_unit=expected.price_unit,
        basis=data["basis"],
        action=data.get("action"),
        volume=int(volume) * multiplier,
        volume_unit="share",
        original_volume=_text(volume),
        original_volume_unit=unit,
        share_multiplier=multiplier,
        amount=_text(amount),
        amount_unit="CNY",
    )


def normalize(row: Row) -> Delivery:
    """A rejected line yields only a gap and its locator, never a usable price."""
    bar = {
        "file": f"{row.file_entity}.jsonl",
        "line": row.line,
        "expected_on": row.expected_day,
        "close": None,
        "flags": [],
    }
    try:
        data = decode(row)
    except ValueError:
        bar["flags"] = ["invalid", "decode_error"]
    else:
        try:
            _validate(row, data, bar)
        except ValueError as exc:
            bar["flags"].extend(("invalid", str(exc)))
    return Delivery(
        "synthetic",
        row.delivery_id,
        row.file_entity,
        row.expected_day,
        row.sequence,
        encode(bar),
        row.received_at,
        row.raw,
    )
