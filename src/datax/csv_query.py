"""Read committed prices, results and exact source lines. No imports from the writer."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ._objects import IntegrityError, digest, verified
from .catalog import Dataset, Fact, Snapshot, require_ids, timestamp
from .csv_partition import BASES, FIELDS, WINDOWS, definition, engine, scan, split_facts
from .csv_source import CALENDAR, SESSIONS, identity
from .market import encode
from .storage import SnapshotReader


def _column(field: str, basis: str) -> str:
    if field not in FIELDS or basis not in BASES:
        raise ValueError("unknown field or price basis")
    return f"{basis}_{field}"


def _index(day: str) -> int:
    if type(day) is not str or day not in SESSIONS:
        raise ValueError("outside the supported trading sessions")
    return SESSIONS.index(day)


@dataclass
class _Partition:
    snapshot: Snapshot
    matrix: Fact
    sources: dict[str, Fact]
    data: bytes
    times: dict[str, str]

    @property
    def simulated(self) -> bool:
        return any(json.loads(item.value)["simulated"] for item in self.sources.values())

    def candidate(self, bar: dict) -> dict:
        source = self.sources[bar["locator"]["channel"]]
        manifest = json.loads(source.value)
        locator = {
            **bar["locator"],
            "day": bar["day"],
            "reported_source": bar.get("reported_source"),
            "basis": bar.get("basis"),
            "simulated": manifest["simulated"],
            "snapshot": self.snapshot.reference,
            "symbol": manifest["file"].removesuffix("_daily.csv"),
            "file": manifest["file"],
            "file_digest": manifest["file_digest"],
            "archive_digest": source.raw_digest,
            "file_revision": source.revision,
            "edition": source.sequence,
            "delivery_id": source.delivery_id,
        }
        return dict(
            bar,
            locator=locator,
            profile=manifest["profile"],
            simulated=manifest["simulated"],
            source_published_at=manifest["source_published_at"],
            first_seen_at=manifest["first_seen_at"],
            fetched_at=manifest["fetched_at"],
        )


def _partition(root: Path, snapshot: Snapshot, symbol: str, facts: list[Fact]) -> _Partition:
    matrix, sources, times = split_facts(symbol, facts)
    # The general reader does not release raw bytes to fact-only callers. Load
    # just the derived object privately, checking the bytes actually being decoded.
    data = (
        matrix.raw if matrix.raw is not None else verified(root / "objects", matrix.raw_digest)
    )
    return _Partition(snapshot, matrix, sources, data, times)


class CsvQuery:
    def __init__(self, root: Path, *, layout: str, authorize: Callable[[Dataset, bool], bool]):
        self.layout = layout
        self.dataset = definition(layout)
        self.reader = SnapshotReader(root, authorize=authorize)

    def _parts(self, symbols: list[str], as_of: datetime, reference: str | None, *, raw=False):
        timestamp(as_of)
        if reference is not None:
            require_ids(reference)
        facts = {identity(symbol): [] for symbol in symbols}
        if not facts or len(facts) != len(symbols):
            raise ValueError("expected distinct stock symbols")
        snapshot = self.reader._read(
            self.dataset.dataset_id, reference, as_of, raw, entities=frozenset(facts)
        )
        if snapshot.definition != self.dataset:
            raise IntegrityError("unexpected dataset definition")
        for fact in snapshot.facts:
            facts[fact.entity_id].append(fact)
        return [
            _partition(self.reader.root, snapshot, symbol, facts[identity(symbol)])
            for symbol in symbols
        ]

    def series(
        self,
        symbol: str,
        field: str,
        *,
        as_of: datetime,
        reference: str | None = None,
        basis: str = "unadjusted",
        start: str = SESSIONS[0],
        end: str = SESSIONS[-1],
    ) -> dict:
        if _index(start) > _index(end):
            raise ValueError("inverted range")
        column = _column(field, basis)
        (part,) = self._parts([symbol], as_of, reference)
        with engine(self.layout) as db:
            rows = scan(db, part.data, ("day", column), start, end)
        return {
            "snapshot": part.snapshot.reference,
            "simulated": part.simulated,
            "retrospective_only": basis == "forward",
            "basis": basis,
            "field": field,
            "symbol": symbol,
            "values": {day: value for day, value in rows if day},
        }

    def cross_section(
        self,
        symbols: list[str],
        day: str,
        field: str,
        *,
        as_of: datetime,
        reference: str | None = None,
        basis: str = "unadjusted",
    ) -> dict:
        _index(day)
        column = _column(field, basis)
        parts = self._parts(symbols, as_of, reference)
        with engine(self.layout) as db:
            values = {
                symbol: scan(db, part.data, ("day", column), day, day)[-1][1]
                for symbol, part in zip(symbols, parts, strict=True)
            }
        return {
            "snapshot": parts[0].snapshot.reference,
            "simulated": any(p.simulated for p in parts),
            "retrospective_only": basis == "forward",
            "basis": basis,
            "field": field,
            "day": day,
            "values": values,
        }

    def _details(
        self,
        part: _Partition,
        day: str,
        field: str,
        basis: str,
    ) -> tuple[dict, list[dict]]:
        size = 1 if field == "close" else WINDOWS[field]
        end = _index(day)
        start = SESSIONS[max(0, end + 1 - size)]
        columns = ("day", _column("close", basis), _column(field, basis), "detail")
        with engine(self.layout) as db:
            header, *rows = scan(db, part.data, columns, start, day)
        issues = json.loads(header[-1])["issues"]
        common = {
            **part.times,
            "snapshot": part.snapshot.reference,
            "simulated": part.simulated,
            "retrospective_only": basis == "forward",
            "calendar": CALENDAR,
            "entity_id": part.matrix.entity_id,
            "partition_version": part.matrix.revision,
            "published_at": timestamp(part.snapshot.published_at),
            "available_at": timestamp(part.matrix.available_at),
            "basis": basis,
        }
        details = []
        for session, close, value, detail in rows:
            data = json.loads(detail)
            details.append(
                {
                    "day": session,
                    "close": close,
                    "value": value,
                    "reasons": data["reasons"][basis],
                    "candidates": [part.candidate(b) for b in data["candidates"]],
                }
            )
        common["issues"] = [part.candidate(b) for b in issues]
        return common, details

    def bar(
        self,
        symbol: str,
        day: str,
        *,
        as_of: datetime,
        reference: str | None = None,
        basis: str = "unadjusted",
    ) -> dict:
        (part,) = self._parts([symbol], as_of, reference)
        common, (row,) = self._details(part, day, "close", basis)
        selected = row["candidates"][0] if not row["reasons"] else None
        return {**common, **row, "selected": selected}

    def metric(
        self,
        symbol: str,
        day: str,
        name: str,
        *,
        as_of: datetime,
        reference: str | None = None,
        basis: str = "unadjusted",
    ) -> dict:
        if name not in WINDOWS:
            raise ValueError("unknown indicator")
        (part,) = self._parts([symbol], as_of, reference)
        common, rows = self._details(part, day, name, basis)
        inputs, gaps, sources = [], [], set()
        for row in rows:
            if row["reasons"]:
                gaps.append({"day": row["day"], "reasons": row["reasons"]})
                continue
            (bar,) = row["candidates"]
            sources.add((bar["locator"]["channel"], bar["reported_source"]))
            inputs.append(
                {
                    "day": row["day"],
                    "close": row["close"],
                    "locator": bar["locator"],
                    "flags": bar["flags"],
                }
            )
        return {
            **common,
            "name": name,
            "day": day,
            "value": rows[-1]["value"],
            "unit": "ratio" if name == "RETURN5" else "CNY",
            "definition": json.loads(part.matrix.value),
            "inputs": inputs,
            "gaps": gaps,
            "mixed_sources": len(sources) > 1,
            "warmup": len(rows) < WINDOWS[name],
        }

    def expand(self, locator: dict, *, as_of: datetime) -> bytes:
        """Re-resolve the committed locator before exposing any original bytes."""
        if type(locator) is not dict:
            raise ValueError("expected a source locator")
        reference = locator.get("snapshot")
        require_ids(reference)
        (part,) = self._parts([locator.get("symbol")], as_of, reference, raw=True)
        day = locator.get("day")
        session = day if day in SESSIONS else SESSIONS[0]
        common, (row,) = self._details(part, session, "close", "unadjusted")
        candidates = row["candidates"] if day in SESSIONS else common["issues"]
        for candidate in candidates:
            verified_locator = candidate["locator"]
            if encode(verified_locator) == encode(locator):
                source = part.sources[verified_locator["channel"]]
                start, size = verified_locator["offset"], verified_locator["size"]
                raw = source.raw[start : start + size]
                if len(raw) != size or digest(raw) != verified_locator["row_digest"]:
                    raise IntegrityError("invalid CSV slice")
                return raw
        raise LookupError("locator does not match this snapshot")
