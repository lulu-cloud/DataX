"""Offline SH/SZ trial. Never infer units or time from magnitude or mtime."""

import csv
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Context, Decimal, localcontext
from pathlib import Path

from ._objects import digest
from .catalog import in_utc, timestamp
from .market import CLOSE, ZONE
from .quality import _text

# The two exchanges have identical closures in this window only. See docs/phase-03a.md.
CALENDAR = "XSHG+XSHE.202509-202608.v1"
START, END = date(2025, 9, 1), date(2026, 8, 31)
WINDOW_END = datetime.combine(END, CLOSE, ZONE)
_CLOSURES = (
    ("2025-10-01", "2025-10-08"),
    ("2026-01-01", "2026-01-03"),
    ("2026-02-15", "2026-02-23"),
    ("2026-04-04", "2026-04-06"),
    ("2026-05-01", "2026-05-05"),
    ("2026-06-19", "2026-06-21"),
)
SESSIONS = tuple(
    d.isoformat()
    for d in (START + timedelta(days=i) for i in range((END - START).days + 1))
    if d.weekday() < 5 and not any(a <= d.isoformat() <= b for a, b in _CLOSURES)
)
_REQUIRED = {
    "trade_date",
    "ts_code",
    "open",
    "high",
    "low",
    "close",
    "vol",
    "amount",
    "trade_status",
}
_PRICES = ("open", "high", "low", "close")
_BASIS = {"1": "backward", "2": "forward", "3": "unadjusted"}


def identity(symbol: str) -> str:
    # Scope limited to file identities in a supplied, fixed stock sample. Not a listing history.
    if type(symbol) is not str or not re.fullmatch(r"(60[0-9]{4}\.SH|00[0-9]{4}\.SZ)", symbol):
        raise ValueError("expected a supported stock code and exchange")
    return f"CN.stock.{symbol}"


@dataclass(frozen=True, slots=True)
class CsvInput:
    """An authorized file. A channel identifies the archive, not an inferred upstream vendor."""

    symbol: str
    channel: str
    content: bytes
    profile: str = "archive"
    source_published_at: datetime | None = None
    first_seen_at: datetime | None = None
    fetched_at: datetime | None = None
    simulated: bool = False

    def __post_init__(self) -> None:
        identity(self.symbol)
        if type(self.simulated) is not bool:
            raise ValueError("explicit simulation marker required")
        if type(self.channel) is not str or not re.fullmatch(
            "[A-Za-z0-9_-]{1,48}", self.channel
        ):
            raise ValueError("invalid input channel")
        if type(self.content) is not bytes or not self.content:
            raise ValueError("nonempty original bytes required")
        if self.profile not in ("archive", "baostock", "lots"):
            raise ValueError("unknown field contract")
        times = [
            timestamp(t)
            for t in (self.source_published_at, self.first_seen_at, self.fetched_at)
            if t is not None
        ]
        if times != sorted(times):
            raise ValueError("source timestamps out of order")

    @classmethod
    def read(cls, path: Path, symbol: str, channel: str, **metadata) -> "CsvInput":
        identity(symbol)
        if path.name != f"{symbol}_daily.csv" or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("expected a regular file for the requested stock")
        return cls(symbol, channel, path.read_bytes(), **metadata)

    def manifest(self) -> dict:
        return {
            "file": f"{self.symbol}_daily.csv",
            "entity": identity(self.symbol),
            "file_digest": digest(self.content),
            "channel": self.channel,
            "profile": self.profile,
            "simulated": self.simulated,
            "source_published_at": timestamp(self.source_published_at)
            if self.source_published_at
            else None,
            "first_seen_at": timestamp(self.first_seen_at) if self.first_seen_at else None,
            "fetched_at": timestamp(self.fetched_at) if self.fetched_at else None,
        }


def _day(raw: str) -> date:
    if not re.fullmatch(r"[0-9]{8}(?:\.0)?|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("invalid_date")
    try:
        return date.fromisoformat(raw.removesuffix(".0"))
    except ValueError:
        raise ValueError("invalid_date") from None


def _number(raw: str) -> Decimal:
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,8})?", raw):
        raise ValueError("invalid_number")
    return Decimal(raw)


def _quote(raw: str, day: date, limit: datetime) -> datetime:
    if not re.fullmatch(r"[0-9]{14}(?:\.0)?", raw):
        raise ValueError("invalid_quote_time")
    try:
        moment = datetime.strptime(raw[:14], "%Y%m%d%H%M%S").replace(tzinfo=ZONE)
    except ValueError:
        raise ValueError("invalid_quote_time") from None
    if moment > limit or moment.date() > day or moment.time() < CLOSE:
        raise ValueError("invalid_quote_time")
    return moment


def _units(file: CsvInput, provider: str) -> tuple[str | None, str | None, str]:
    # A historical file may contain several delivery paths. Only documented fields count.
    if file.profile == "archive":
        if provider == "tencent_close_snapshot":
            return "share", "CNY", "snapshot_already_converted"
        return None, None, "no_verified_volume_or_amount_unit"
    if provider and provider != file.profile:
        raise ValueError("provider_mismatch")
    if file.profile == "lots":
        return "lot", "wan_CNY", "declared_100_shares_and_10000_CNY"
    return "share", "CNY", "declared_baostock"


def _mark(row: dict, *names: str) -> bool:
    markers = {row.get(name, "").lower() for name in names}
    if markers - {"", "false", "true", "1", "1.0", "0", "0.0"}:
        raise ValueError("invalid_quality")
    return bool(markers & {"true", "1", "1.0"})


def _validate(file: CsvInput, row: dict, day: date, when: datetime, bar: dict) -> None:
    flags = bar["flags"]
    if row["ts_code"] != file.symbol:
        raise ValueError("identity_mismatch")
    if datetime.combine(day, CLOSE, ZONE) > when:
        raise ValueError("before_session_close")
    provider = row.get("source", "")
    status = row["trade_status"].removesuffix(".0")
    bar.update(
        reported_source=provider or None,
        basis=_BASIS.get(row.get("adjustflag", "").removesuffix(".0"), "unknown"),
        trade_status=status,
        reported_adjustflag=row.get("adjustflag") or None,
        price_unit="CNY",
        quote_time=None,
        original_volume=row["vol"],
        original_amount=row["amount"],
        volume=None,
        amount=None,
    )
    no_price = status in ("0", "missing", "fetch_failed")
    if no_price:
        flags.append("suspended" if status == "0" else status)
    if row.get("quote_time"):
        quote = _quote(row["quote_time"], day, when)
        bar["quote_time"] = timestamp(quote)
        if quote.date() < day:
            flags.append("stale")
    elif provider == "tencent_close_snapshot":
        flags.append("missing_quote_time")
    if no_price:
        return
    if status not in ("1", "previous_close", "estimated"):
        raise ValueError("unknown_status")
    fallback = (
        status == "previous_close"
        or provider == "previous_close"
        or _mark(row, "fallback", "is_fallback")
    )
    if fallback:
        flags.append("fallback")
        bar["previous_close"] = _text(_number(row["close"]))
    if (
        status == "estimated"
        or provider == "tencent_qfq"
        or _mark(row, "estimated", "is_estimated", "amount_estimated")
    ):
        flags.append("estimated")
    if bar["basis"] == "unknown":
        flags.append("unknown_basis")
    if fallback:
        return
    if row.get("pre_close"):
        bar["previous_close"] = _text(_number(row["pre_close"]))
    unit, amount_unit, rule = _units(file, provider)
    if file.profile == "archive" and provider not in ("", "tencent_close_snapshot"):
        flags.append("unknown_source")
    quantity, amount = _number(row["vol"]), _number(row["amount"])
    if not quantity:
        flags.append("zero_volume")
    if not amount:
        flags.append("zero_amount")
    if quantity != int(quantity):
        raise ValueError("fractional_volume")
    bar.update(
        original_volume_unit=unit,
        original_amount_unit=amount_unit,
        conversion=rule,
        volume_unit="share" if unit else None,
        amount_unit="CNY" if amount_unit else None,
    )
    if unit is None:
        flags.append("unknown_units")
    else:
        bar["volume"] = int(quantity) * (100 if unit == "lot" else 1)
        with localcontext(Context(prec=40)):
            bar["amount"] = _text(amount * (10000 if amount_unit == "wan_CNY" else 1))
    opened, high, low, close = values = [_number(row[k]) for k in _PRICES]
    if not 0 < low <= min(opened, close) <= max(opened, close) <= high:
        raise ValueError("invalid_ohlc")
    bar.update(zip(_PRICES, map(_text, values), strict=True))


def _records(data: bytes) -> Iterator[tuple[int, int, bytes, dict]]:
    # Split on physical LF only. The CSV parser joins any quoted multi-line cells.
    lines = data.split(b"\n")
    physical = [part + b"\n" for part in lines[:-1]]
    if lines[-1]:
        physical.append(lines[-1])
    # Remove a BOM before CSV tokenization so the opening quote stays at column zero.
    # Keep the original bytes untouched for physical offsets and archive checks.
    decoded = (
        part.decode("utf-8-sig" if index == 0 else "utf-8", "surrogateescape")
        for index, part in enumerate(physical)
    )
    reader = csv.reader(decoded, strict=True)
    try:
        columns = next(reader)
        if (
            not _REQUIRED.issubset(columns)
            or len(set(columns)) != len(columns)
            or not all(columns)
        ):
            raise ValueError("unsupported or duplicate CSV columns")
        "".join(columns).encode("utf-8")
        yield 1, reader.line_num, b"".join(physical[: reader.line_num]), {}
        start = reader.line_num
        for cells in reader:
            end = reader.line_num
            row = {}
            if len(cells) == len(columns):
                try:
                    "".join(cells).encode("utf-8")
                    row = dict(zip(columns, cells, strict=True))
                except UnicodeError:
                    pass
            if not row and columns.index("trade_date") < len(cells):
                # A broken competing line can still identify a disputed trading day.
                row = {"trade_date": cells[columns.index("trade_date")]}
            yield start + 1, end, b"".join(physical[start:end]), row
            start = end
    except (csv.Error, StopIteration, UnicodeError) as exc:
        raise ValueError("cannot reliably locate CSV records") from exc


def parse(file: CsvInput, imported: datetime) -> tuple[bytes, list[dict]]:
    """Parse the original Phase 3A calendar without changing its immutable definition."""
    return _parse_window(file, imported, START, END, SESSIONS)


def _parse_window(
    file: CsvInput, imported: datetime, first: date, last: date, sessions: tuple[str, ...]
) -> tuple[bytes, list[dict]]:
    """Retain header, in-window records and undatable records, byte for byte."""
    imported = in_utc(imported)
    known = [
        in_utc(t)
        for t in (file.source_published_at, file.first_seen_at, file.fetched_at)
        if t is not None
    ]
    if any(t > imported for t in known):
        raise ValueError("input from the future")
    when = min([imported, *known])
    records = _records(file.content)
    archive = bytearray(next(records)[2])
    bars = []
    for start, end, raw, row in records:
        bar = {"day": None, "flags": [], "close": None}
        try:
            if not row:
                raise ValueError("malformed_row")
            day = _day(row["trade_date"])
            if not first <= day <= last:
                continue
            bar["day"] = day.isoformat()
            if len(row) == 1:
                raise ValueError("malformed_row")
            if bar["day"] not in sessions:
                raise ValueError("not_session")
            _validate(file, row, day, when, bar)
        except ValueError as exc:
            bar["flags"].extend(["invalid", str(exc)])
        bar["locator"] = {
            "channel": file.channel,
            "line": start,
            "end_line": end,
            "offset": len(archive),
            "size": len(raw),
            "row_digest": digest(raw),
        }
        archive.extend(raw)
        bars.append(bar)
    return bytes(archive), bars
