"""Version-one definitions for one fictional exchange and a closed, 60-session sample."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone

from .catalog import Dataset, Fact

WINDOWS = {"MA5": 5, "MA20": 20, "RETURN5": 6}
SCOPE = "synthetic-research"
DAILY = Dataset("demo.daily", "instrument/session", 1, "CNY|point,share,CNY", SCOPE, True)
RETRO = Dataset("demo.recompute", "calculation", 1, DAILY.unit, SCOPE, True)
NOTICE = Dataset("demo.notice", "announcement", 1, "item", SCOPE, True)
ZONE = timezone(timedelta(hours=8))
CLOSE = time(15)
HOLIDAY = "2025-01-15"
_START = date(2025, 1, 6)
_END = date(2025, 3, 31)
DAYS = tuple(
    day.isoformat()
    for day in (_START + timedelta(days=i) for i in range((_END - _START).days + 1))
    if day.weekday() < 5 and day.isoformat() != HOLIDAY
)


def close_at(day: str) -> datetime:
    if day not in DAYS:
        raise ValueError("outside the trading calendar")
    return datetime.combine(date.fromisoformat(day), CLOSE, ZONE)


@dataclass(frozen=True)
class Instrument:
    entity_id: str
    kind: str
    code: str
    name: str
    price_unit: str
    shares_per_lot: int | None
    market: str = "SIM"
    exchange: str = "XDEMO"
    valid_from: str = DAYS[0]
    valid_through: str = DAYS[-1]


UNIVERSE = (
    *(Instrument(f"S{i}", "stock", f"{i:03}", f"样本{i}", "CNY", 100) for i in range(1, 6)),
    Instrument("I1", "index", "001", "样本1", "point", None),
)


def instrument(entity_id: str) -> Instrument:
    for item in UNIVERSE:
        if item.entity_id == entity_id:
            return item
    raise LookupError("unknown entity")


def definitions() -> dict:
    return {
        "calendar": {
            "id": "XDEMO.v1",
            "offset": "+08:00",
            "session": ["09:30", CLOSE.isoformat(timespec="minutes")],
            "sessions": list(DAYS),
        },
        "instruments": [asdict(item) for item in UNIVERSE],
        "mapping_version": 1,
    }


def encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def daily_index(facts: tuple[Fact, ...]) -> dict[tuple[str, str], Fact | None]:
    """The synthetic contract has no source ranking. Keep disputed keys as gaps."""
    result = {}
    for fact in facts:
        key = fact.entity_id, fact.key
        result[key] = fact if key not in result else None
    return result
