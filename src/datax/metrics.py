"""Three fixed, write-only computations. Windows use calendar positions, never row counts."""

import json
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from .catalog import Fact, timestamp
from .market import DAYS, UNIVERSE, WINDOWS, close_at, daily_index, definitions, encode


def calculate(name: str, closes: tuple[Decimal, ...]) -> Decimal:
    """Evaluate one already selected, complete window of positive, same-basis closes."""
    if len(closes) != WINDOWS[name] or any(not p.is_finite() or p <= 0 for p in closes):
        raise ValueError("a complete window of positive prices is required")
    with localcontext(Context(prec=40, rounding=ROUND_HALF_EVEN)):
        if name == "RETURN5":
            value = closes[-1] / closes[0] - 1
        else:
            value = sum(closes) / len(closes)
        return value.quantize(Decimal("0.00000001"))


def _window(name: str, days: list[str], bars: dict) -> dict:
    inputs = []
    gaps = []
    prices = []
    events = []
    for day in days:
        if day not in bars:
            gaps.append({"day": day, "reasons": ["missing"]})
            continue
        revision, bar = bars[day]
        if bar["flags"]:
            gaps.append({"day": day, "reasons": bar["flags"]})
        else:
            inputs.append([day, revision])
            prices.append(Decimal(bar["close"]))
        if bar.get("action"):
            events.append({"day": day, "action": bar["action"]})
    complete = len(days) == WINDOWS[name]
    return {
        "value": format(calculate(name, tuple(prices)), "f") if complete and not gaps else None,
        "warmup": not complete,
        "valid_days": len(prices),
        "gaps": gaps,
        "events": events,
        "inputs": inputs,
    }


def compute(facts: tuple[Fact, ...], computed_at: datetime, *, through: datetime) -> str:
    """Freeze the results and their input revisions inside the same manifest."""
    cutoff = timestamp(through)
    ready = timestamp(computed_at)
    if cutoff > ready or any(timestamp(f.available_at) > ready for f in facts):
        raise ValueError("calculation predates inputs")
    sessions = [day for day in DAYS if close_at(day) <= through]
    results = {}
    index = daily_index(facts)
    for item in UNIVERSE:
        bars = {
            day: (f.revision, json.loads(f.value))
            if f
            else (None, {"flags": ["source_conflict"]})
            for (entity, day), f in index.items()
            if entity == item.entity_id
        }
        results[item.entity_id] = {
            day: {
                name: _window(name, sessions[max(0, end - size) : end], bars)
                for name, size in WINDOWS.items()
            }
            for end, day in enumerate(sessions, start=1)
        }
    return encode(
        {
            **definitions(),
            "computed_at": ready,
            "available_at": ready,
            "metrics": {
                name: {
                    "name": name,
                    "definition_version": 1,
                    "implementation": "decimal.v1",
                    "rounding": "half_even_8",
                    "field": "close",
                    "basis": "unadjusted",
                    "frequency": "session",
                    "include_current": True,
                    "required_days": size,
                    "parameters": {"lag": 5} if name == "RETURN5" else {"window": size},
                    "calendar": "XDEMO.v1",
                    "missing": "null_on_any_gap",
                    "method": "close[t]/close[t-5]-1" if name == "RETURN5" else "mean",
                    "unit": "ratio" if name == "RETURN5" else "price_unit",
                }
                for name, size in WINDOWS.items()
            },
            "results": results,
        }
    )
