"""Immutable, verified equity-year partitions. Both layouts share a logical schema."""

import io
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from ._objects import IntegrityError, digest
from .catalog import Dataset, Delivery, Fact, in_utc, timestamp
from .csv_source import CALENDAR, SESSIONS, WINDOW_END, identity
from .market import WINDOWS, encode

# Keep DECIMAL spellings exact in both engines, including the rounded indicator scale.
BASES = ("unadjusted", "forward")
FIELDS = ("close", *WINDOWS)
COLUMNS = ("day", *(f"{b}_{f}" for b in BASES for f in FIELDS), "detail")
SCHEMA = 5


def definition(layout: str) -> Dataset:
    if layout not in ("sqlite", "parquet"):
        raise ValueError("unknown partition layout")
    return Dataset(
        f"trial.daily.{layout}",
        "stock/calendar/file",
        SCHEMA,
        "CNY,share,ratio",
        "local-trial",
        True,
    )


def descriptor(files: list[dict]) -> str:
    """Stable source identity and rules. Exclude processing time and encoding details."""
    return encode(
        {
            "schema": SCHEMA,
            "calendar": CALENDAR,
            "files": files,
            "selection": "unique_per_session.v1",
            "price_bases": BASES,
            "windows": WINDOWS,
            "method": {"MA5": "mean", "MA20": "mean", "RETURN5": "close[t]/close[t-5]-1"},
            "field": "close",
            "forward_mode": "retrospective_price_only_allows_unknown_volume_units",
            "calculation": "decimal.v1.half_even_8",
            "gap_rule": "full_single_source_window_including_current_session",
        }
    )


def processing(
    matrix: Delivery | Fact, times: dict[str, str], sources: Mapping[str, Delivery | Fact]
) -> str:
    """Bind the actual materialization, even when A → B → A reuses A's bytes."""
    evidence = {
        "input_digest": digest(matrix.value.encode()),
        "matrix_digest": matrix.raw_digest if isinstance(matrix, Fact) else digest(matrix.raw),
        **times,
    }
    binding = encode(
        [
            matrix.source,
            matrix.entity_id,
            matrix.key,
            matrix.delivery_id,
            matrix.sequence,
            timestamp(matrix.available_at),
            [
                [channel, source.delivery_id, source.sequence, timestamp(source.available_at)]
                for channel, source in sorted(sources.items())
            ],
            evidence,
        ]
    )
    return encode({**evidence, "delivery_digest": digest(binding.encode())})


def _processing_times(matrix: Fact, sources: dict[str, Fact]) -> dict[str, str]:
    """The manifest fixes both digests and exact instants for the selected version."""
    try:
        proof = json.loads(matrix.processing)
        times = {
            key: timestamp(datetime.fromisoformat(proof[key]))
            for key in ("imported_at", "parsed_at", "computed_at")
        }
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise IntegrityError("missing or invalid partition processing evidence") from exc
    if matrix.processing != processing(matrix, times, sources):
        raise IntegrityError("partition evidence disagrees with delivery, source or matrix")
    sequence = [timestamp(WINDOW_END), *times.values(), timestamp(matrix.available_at)]
    if sequence != sorted(sequence):
        raise IntegrityError("inconsistent partition processing times")
    return times


def _check_deliveries(matrix: Fact, sources: dict[str, Fact], imported_at: str) -> None:
    """One or more sources changed with this matrix. Others retain their old identities."""
    batch, _, _ = matrix.delivery_id.partition("/")
    current = False
    if matrix.delivery_id != f"{batch}/{matrix.entity_id}/bars":
        raise IntegrityError("invalid partition delivery identity")
    for source in sources.values():
        if source.sequence == matrix.sequence:
            if source.delivery_id != f"{batch}/{matrix.entity_id}/csv" or in_utc(
                source.available_at
            ) != in_utc(matrix.available_at):
                raise IntegrityError("partition delivery does not match its current inputs")
            current = True
        elif source.sequence > matrix.sequence or timestamp(source.available_at) > imported_at:
            raise IntegrityError("partition delivery predates a retained input")
    if not current:
        raise IntegrityError("partition delivery has no corresponding input")


def split_facts(symbol: str, facts: list[Fact]) -> tuple[Fact, dict[str, Fact], dict[str, str]]:
    """Cross-check complete source identity before decoding or reusing published bytes."""
    entity = identity(symbol)
    matrices = [f for f in facts if f.key == "bars" and f.source == "datax"]
    sources = {f.source: f for f in facts if f.key == "csv"}
    if not facts:
        raise LookupError("stock not in this snapshot")
    if len(matrices) != 1 or not sources or len(sources) + 1 != len(facts):
        raise IntegrityError("incomplete or ambiguous partition")
    matrix = matrices[0]
    times = _processing_times(matrix, sources)
    _check_deliveries(matrix, sources, times["imported_at"])
    manifests = []
    for channel, source in sorted(sources.items()):
        item = json.loads(source.value)
        if (
            item["entity"] != entity
            or item["file"] != f"{symbol}_daily.csv"
            or item["channel"] != channel
            or item["archive_digest"] != source.raw_digest
            or source.processing is not None
            or any(
                item[t] is not None and item[t] > times["imported_at"]
                for t in ("source_published_at", "first_seen_at", "fetched_at")
            )
        ):
            raise IntegrityError("wrong input identity")
        manifests.append(item)
    if matrix.value != descriptor(manifests):
        raise IntegrityError("partition does not describe these exact inputs")
    return matrix, sources, times


@contextmanager
def engine(layout: str):
    definition(layout)
    if layout == "sqlite":
        yield None
        return
    # Optional laboratory dependency. No user SQL, spill, downloads or persistent DB.
    import duckdb

    with closing(
        duckdb.connect(
            config={
                "threads": 1,
                "memory_limit": "128MB",
                "temp_directory": "",
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
            }
        )
    ) as db:
        yield db


def pack(db, rows: list[tuple]) -> bytes:
    if db is None:
        with closing(sqlite3.connect(":memory:")) as con:
            schema = ", ".join(f"{column} TEXT" for column in COLUMNS)
            con.execute(f"CREATE TABLE bars ({schema}, PRIMARY KEY(day)) WITHOUT ROWID")
            con.executemany(
                f"INSERT INTO bars VALUES ({', '.join('?' for _ in COLUMNS)})", rows
            )
            con.commit()
            return con.serialize()
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "partition.parquet"
        # A single bound JSON array avoids Python per-cell adapter lookups.
        # Every element is either a string or null, including pre-rounded Decimals.
        fields = ", ".join(f"row[{i}] AS {name}" for i, name in enumerate(COLUMNS, 1))
        db.execute(
            f"""COPY (SELECT {fields} FROM
                  (SELECT unnest(from_json($1, '[["VARCHAR"]]')) AS row))
                TO $2 (FORMAT PARQUET, COMPRESSION ZSTD)""",
            [encode(rows), str(path)],
        )
        return path.read_bytes()


def scan(db, data: bytes, columns: tuple[str, ...], start: str, end: str) -> list[tuple]:
    if not set(columns) <= set(COLUMNS) or start not in SESSIONS or end not in SESSIONS:
        raise ValueError("unsupported field or session")
    fields = ", ".join(columns)
    sql = f"SELECT {fields} FROM bars WHERE day BETWEEN ? AND ? OR day = '' ORDER BY day"
    if db is None:
        with closing(sqlite3.connect(":memory:")) as con:
            con.deserialize(data)
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("PRAGMA query_only=ON")
            return con.execute(sql, (start, end)).fetchall()
    # Bind the exact bytes that passed integrity checks. No second path lookup or glob.
    db.register("bars", db.read_parquet(io.BytesIO(data)))
    try:
        return db.execute(sql, (start, end)).fetchall()
    finally:
        db.unregister("bars")
