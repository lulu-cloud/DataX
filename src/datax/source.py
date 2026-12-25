"""Offline JSON lines. The requested file and session are independent of fields in a row."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from .catalog import timestamp
from .market import DAYS, UNIVERSE, close_at, encode, instrument

FIRST = close_at(DAYS[-1]) + timedelta(minutes=30)
SECOND = FIRST + timedelta(days=1)


@dataclass(frozen=True)
class Row:
    file_entity: str
    expected_day: str
    line: int
    raw: bytes
    delivery_id: str
    sequence: int | None
    received_at: datetime

    def __post_init__(self) -> None:
        instrument(self.file_entity)
        close_at(self.expected_day)
        if type(self.line) is not int or self.line < 1 or type(self.raw) is not bytes:
            raise ValueError("a source line number and bytes are required")
        if self.line != DAYS.index(self.expected_day) + 1:
            raise ValueError("source line does not match the requested session")
        timestamp(self.received_at)
        if self.received_at < close_at(self.expected_day):
            raise ValueError("receipt before requested session closed")


def _unique(pairs: list[tuple]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def _reject_constant(token: str) -> None:
    raise ValueError(f"invalid JSON constant: {token}")


def decode(row: Row) -> dict:
    try:
        value = json.loads(
            row.raw.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_float=Decimal,
            parse_constant=_reject_constant,
        )
    except (InvalidOperation, RecursionError) as exc:
        raise ValueError("invalid JSON number or nesting") from exc
    if type(value) is not dict:
        raise ValueError("expected one JSON object")
    return value


def sample_row(
    entity_id: str,
    number: int,
    *,
    sequence: int = 1,
    received_at: datetime = FIRST - timedelta(minutes=20),
    **changes,
) -> Row:
    """One-based line numbers in six synthetic files. Changes affect the raw row only."""
    if type(number) is not int or not 1 <= number <= len(DAYS):
        raise ValueError("unknown line")
    item = instrument(entity_id)
    day = DAYS[number - 1]
    price = number + 100 * UNIVERSE.index(item)
    in_lots = item.kind == "stock"
    fields = {
        "market": item.market,
        "exchange": item.exchange,
        "kind": item.kind,
        "code": item.code,
        "trade_date": day,
        "source_time": close_at(day).isoformat(),
        "status": "observed",
        "estimated": False,
        "basis": "unadjusted",
        "action": None,
        "open": price,
        "high": price + 5,
        "low": max(1, price - 1),
        "close": price,
        "price_unit": item.price_unit,
        "volume": 10 if in_lots else 1000,
        "volume_unit": "lot" if in_lots else "share",
        "amount": price * 1000,
        "amount_unit": "CNY",
    }
    fields.update(changes)
    if fields["status"] in ("missing", "suspended", "fetch_failed"):
        fields = {
            k: fields[k] for k in ("market", "exchange", "kind", "code", "trade_date", "status")
        }
    elif fields["status"] == "previous_close":
        for key in ("open", "high", "low", "volume", "volume_unit", "amount", "amount_unit"):
            del fields[key]
    return Row(
        entity_id,
        day,
        number,
        encode(fields).encode(),
        f"{entity_id}/{day}/{sequence}",
        sequence,
        received_at,
    )


def sample() -> list[Row]:
    return [sample_row(i.entity_id, n) for i in UNIVERSE for n in range(1, len(DAYS) + 1)]
