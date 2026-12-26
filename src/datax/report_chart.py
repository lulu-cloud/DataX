"""Read one explicitly selected, unadjusted chart cache. No network or CSV fallback."""

import json
import re
import stat
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ._objects import digest
from .catalog import in_utc, timestamp
from .csv_source import _PRICES, _number, identity
from .market import CLOSE, ZONE
from .quality import _text
from .report_calendar import END, SESSIONS, START

_CHANNEL = "tencent_unadjusted_daily"


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate chart key")
    return result


def _invalid_number(value: str):
    raise ValueError("non-finite chart value")


def _chart_rows(data: bytes, symbol: str, imported: datetime):
    # Decode the envelope and locate each unmodified UTF-8 object with the JSON parser.
    # No reserialization: whitespace and decimal spelling belong to the original row.
    text = data.decode("utf-8")
    decoder = json.JSONDecoder(
        object_pairs_hook=_unique,
        parse_float=Decimal,
        parse_int=Decimal,
        parse_constant=_invalid_number,
    )
    obj = decoder.decode(text)
    if (
        type(obj) is not dict
        or set(obj) != {"symbol", "source", "adjustment", "fetched_at", "bars"}
        or obj["symbol"] != symbol
        or obj["source"] != _CHANNEL
        or obj["adjustment"] != "unadjusted"
        or type(obj["fetched_at"]) is not str
        or type(obj["bars"]) is not list
        or not obj["bars"]
    ):
        raise ValueError("chart identity or contract mismatch")
    fetched = in_utc(datetime.fromisoformat(obj["fetched_at"]))
    if fetched > imported:
        raise ValueError("chart from the future")
    label = re.search(r'"bars"\s*:\s*\[', text)
    if not label:
        raise ValueError("chart array cannot be located")
    cursor = label.end()
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    rows = []
    for index, row in enumerate(obj["bars"]):
        while text[cursor] in " \t\n\r,":
            cursor += 1
        parsed, end = decoder.raw_decode(text, cursor)
        if (
            type(row) is not dict
            or parsed != row
            or set(row) != {"trade_date", *_PRICES, "volume"}
            or row["volume"] is not None
        ):
            raise ValueError("unsupported chart bar")
        raw = text[cursor:end].encode()
        locator = {
            "channel": _CHANNEL,
            "line": bisect_left(newlines, cursor) + 1,
            "end_line": bisect_left(newlines, end) + 1,
            "json_pointer": f"/bars/{index}",
            "size": len(raw),
            "row_digest": digest(raw),
        }
        rows.append((row, locator, raw))
        cursor = end
    return fetched, rows


def _price(row: dict, day: date, fetched: datetime) -> dict:
    if day.isoformat() not in SESSIONS:
        raise ValueError("not_session")
    if datetime.combine(day, CLOSE, ZONE) > fetched:
        raise ValueError("before_session_close")
    if any(type(row[k]) is not Decimal for k in _PRICES):
        raise ValueError("invalid_number")
    opened, high, low, close = prices = [_number(str(row[k])) for k in _PRICES]
    if not 0 < low <= min(opened, close) <= max(opened, close) <= high:
        raise ValueError("invalid_ohlc")
    return dict(zip(_PRICES, map(_text, prices), strict=True))


@dataclass(frozen=True, slots=True)
class ChartInput:
    symbol: str
    content: bytes
    simulated: bool = False

    @classmethod
    def read(cls, path: Path, symbol: str, *, simulated: bool = False) -> "ChartInput":
        identity(symbol)
        if path.name != f"{symbol}.json" or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("expected a regular file for the requested chart")
        return cls(symbol, path.read_bytes(), simulated)

    def parse(self, imported: datetime) -> tuple[dict, bytes, list[dict]]:
        entity = identity(self.symbol)
        if type(self.content) is not bytes or type(self.simulated) is not bool:
            raise ValueError("invalid chart input")
        fetched, records = _chart_rows(self.content, self.symbol, imported)
        manifest = {
            "file": f"{self.symbol}.json",
            "entity": entity,
            "file_digest": digest(self.content),
            "channel": _CHANNEL,
            "profile": "chart.unadjusted.v1",
            "simulated": self.simulated,
            "source_published_at": None,
            "first_seen_at": None,
            "fetched_at": timestamp(fetched),
        }
        archive, bars = bytearray(), []
        for row, loc, raw in records:
            bar = {
                "day": None,
                "flags": [],
                "reported_source": _CHANNEL,
                "basis": "unadjusted",
                "price_unit": "CNY",
                "volume": None,
                "amount": None,
                "conversion": "not_provided",
                "locator": loc,
                "close": None,
            }
            try:
                ds = row["trade_date"]
                if type(ds) is not str or not re.fullmatch(r"[0-9]{8}", ds):
                    raise ValueError("invalid_date")
                try:
                    day = date.fromisoformat(ds)
                except ValueError:
                    raise ValueError("invalid_date") from None
                if not START <= day <= END:
                    continue
                bar["day"] = day.isoformat()
                bar.update(_price(row, day, fetched))
            except ValueError as exc:
                bar["flags"].extend(["invalid", str(exc)])
            loc["offset"] = len(archive)
            archive.extend(raw)
            bars.append(bar)
        return manifest, bytes(archive), bars
