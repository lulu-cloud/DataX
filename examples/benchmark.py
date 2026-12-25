"""Offline partition experiment. Synthetic by default, aggregate output only.

Supply --daily only for a local directory you may read and temporarily archive.
No benchmark artifacts are retained. A single change is always simulated.
"""

import argparse
import csv
import io
import json
import multiprocessing
import re
import resource
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

from datax._objects import digest
from datax.csv_partition import COLUMNS, definition, engine, scan
from datax.csv_query import CsvQuery
from datax.csv_source import SESSIONS, CsvInput, parse
from datax.market import encode
from datax.storage import SnapshotReader, Store

MIB = 1024**2


def symbols(daily: Path | None) -> list[str]:
    if daily is None:
        return [f"6099{i:02}.SH" for i in range(30)]
    groups = [
        sorted(
            path.name[:9]
            for path in daily.glob("*_daily.csv")
            if re.fullmatch(pattern + "_daily.csv", path.name)
        )[100::85][:15]
        for pattern in (r"60[0-9]{4}\.SH", r"00[0-9]{4}\.SZ")
    ]
    if any(len(group) != 15 for group in groups):
        raise ValueError("not enough eligible stock files for the fixed sample")
    return [symbol for pair in zip(*groups, strict=True) for symbol in pair]


def load_file(daily: Path | None, symbol: str) -> CsvInput:
    if daily is None:
        from datax.csv_demo import sample

        return sample(symbol)
    return CsvInput.read(daily / f"{symbol}_daily.csv", symbol, "archive")


def _simulate(file: CsvInput, at: datetime, basis: str) -> tuple[CsvInput, str, bytes, bytes]:
    # Pick an eligible non-flat day with ample warm-up. Preserve all other lines.
    lines = file.content.splitlines(keepends=True)
    header = next(csv.reader([lines[0].decode("utf-8-sig")]))
    for bar in parse(file, at)[1]:
        if (
            bar.get("basis") != basis
            or set(bar["flags"]) - {"unknown_units"}
            or bar["day"] not in SESSIONS[40:]
        ):
            continue
        position = bar["locator"]["line"] - 1
        raw = lines[position]
        cells = next(csv.reader([raw.decode()]))
        alternative = bar["high"] if bar["close"] != bar["high"] else bar["low"]
        if alternative == bar["close"]:
            continue
        cells[header.index("close")] = alternative
        output = io.StringIO()
        csv.writer(output, lineterminator="\r\n" if raw.endswith(b"\r\n") else "\n").writerow(
            cells
        )
        lines[position] = output.getvalue().encode()
        return (
            replace(file, content=b"".join(lines), simulated=True),
            bar["day"],
            raw,
            lines[position],
        )
    raise ValueError("no suitable price for simulation")


def _disk(root: Path) -> tuple[int, int]:
    files = [p.stat() for p in root.rglob("*") if p.is_file()]
    return sum(s.st_size for s in files), sum(s.st_blocks * 512 for s in files)


def _rss() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        MIB if sys.platform == "darwin" else 1024
    )


def _write(root: Path, layout: str, daily: Path | None, names: list[str], basis: str):
    from datax.csv_store import CsvWriter

    def clock():
        if daily is None:
            from datax.csv_demo import FIRST, SECOND

            return SECOND if changed else FIRST
        return datetime.now(UTC)

    changed = False
    writer = CsvWriter(Store(root, clock=clock), layout=layout, archive_allowed=True)
    cpu = process_time()
    started = perf_counter()
    inputs = [load_file(daily, name) for name in names]
    old = writer.publish(inputs, edition=1, expected=None)
    first = {
        "publish_ms": (perf_counter() - started) * 1000,
        "project_ms": old.calculation_seconds * 1000,
        "publish_cpu_ms": (process_time() - cpu) * 1000,
        "write_MiB": _rss(),
    }
    cutoff = clock()
    size, allocated = _disk(root)
    catalog_bytes = (root / "catalog.sqlite3").stat().st_size
    trial, day, before, after = _simulate(inputs[0], cutoff, basis)
    repeated = writer.publish(inputs, edition=1, expected=None)
    if repeated.receipt != old.receipt or repeated.partitions_built or _disk(root)[0] != size:
        raise AssertionError("non-idempotent publication")
    changed = True
    started = perf_counter()
    new = writer.publish([trial], edition=2, expected=old.receipt.reference)
    elapsed = (perf_counter() - started) * 1000
    latest = clock()
    newer = _disk(root)[0]
    if not old.receipt.reference or not new.receipt.reference or new.receipt.revisions != 2:
        raise AssertionError("expected only one new CSV slice and one new partition")
    catalog_growth = (root / "catalog.sqlite3").stat().st_size - catalog_bytes
    # Each archived object is staged one at a time and hard-linked to its destination.
    largest_object = max(p.stat().st_size for p in writer.store.objects.iterdir())
    return (
        {
            **first,
            "disk_MiB": size / MIB,
            "allocated_MiB": allocated / MIB,
            "amend_ms": elapsed,
            "reproject_ms": new.calculation_seconds * 1000,
            "growth_KiB": (newer - size) / 1024,
            "writer_peak_MiB": _rss(),
            "max_stage_KiB": largest_object / 1024,
            "catalog_growth_KiB": catalog_growth / 1024,
        },
        (
            names,
            day,
            basis,
            cutoff,
            latest,
            old.receipt.reference,
            new.receipt.reference,
            digest(before),
            digest(after),
        ),
    )


def _timed(operation):
    samples = []
    for _ in range(5):
        start = perf_counter()
        result = operation()
        samples.append((perf_counter() - start) * 1000)
    return median(samples), result


def _read(root: Path, layout: str, args: tuple):
    names, day, basis, cutoff, latest, old, new, before, after = args
    query = CsvQuery(root, layout=layout, authorize=lambda d, _: d == definition(layout))
    options = dict(as_of=latest, basis=basis)
    start = perf_counter()
    query.series(names[0], "MA5", **options)
    cold = (perf_counter() - start) * 1000
    series, timeline = _timed(lambda: query.series(names[0], "MA5", **options))
    section, comparison = _timed(lambda: query.cross_section(names, day, "MA5", **options))
    history, prior = _timed(
        lambda: query.metric(names[0], day, "MA5", as_of=cutoff, basis=basis)
    )
    location = prior["inputs"][-1]["locator"]
    lineage, raw = _timed(lambda: query.expand(location, as_of=cutoff))
    current = query.metric(names[0], day, "MA5", **options)
    edited = query.expand(current["inputs"][-1]["locator"], as_of=latest)
    if (
        prior["snapshot"] != old
        or current["snapshot"] != new
        or current["value"] != timeline["values"][day]
        or current["value"] != comparison["values"][names[0]]
        or not prior["value"]
        or prior["value"] == current["value"]
        or digest(raw) != before
        or digest(edited) != after
    ):
        raise AssertionError("historical price or provenance mismatch")
    return {
        "cold_series_ms": cold,
        "series_ms": series,
        "section_ms": section,
        "history_ms": history,
        "lineage_ms": lineage,
        "reader_MiB": _rss(),
    }


def _verify(root: Path, layout: str, args: tuple):
    _, _, _, _, _, old, new, *_ = args
    reader = SnapshotReader(root, authorize=lambda *_: True)
    counts, checks = Counter(), []
    with engine(layout) as db:
        for ref in (old, new):
            snap = reader.read(definition(layout).dataset_id, reference=ref, include_raw=True)
            sources = {f.entity_id: f.raw for f in snap.facts if f.key == "csv"}
            for fact in snap.facts:
                if fact.key != "bars":
                    continue
                meta, *rows = scan(db, fact.raw, COLUMNS, SESSIONS[0], SESSIONS[-1])
                if tuple(row[0] for row in rows) != SESSIONS:
                    raise AssertionError("incomplete partition")
                issues = json.loads(meta[-1])["issues"]
                archive = sources[fact.entity_id]
                checks.append(digest(encode((digest(archive), issues, rows)).encode()))
                if ref != old:
                    continue
                counts["issues"] += len(issues)
                for row in rows:
                    detail = json.loads(row[-1])
                    counts["missing"] += int(not detail["candidates"])
                    counts["records"] += len(detail["candidates"])
                    for bar in detail["candidates"]:
                        counts.update(bar["flags"])
                    for name, value in zip(COLUMNS[1:-1], row[1:-1], strict=True):
                        counts[name] += int(value is not None)
    return counts, checks


def _child(func, *args):
    # A separate spawned process for each writer, read-only run and verification.
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(func, *args).result()


def _history(daily: Path, names: list[str]):
    values = defaultdict(list)
    for name in names:
        file = load_file(daily, name)
        for bar in parse(file, datetime.now(UTC))[1]:
            if bar["day"] not in SESSIONS:
                continue
            price = tuple(
                bar.get(k) for k in ("open", "high", "low", "close", "previous_close")
            )
            units = tuple(
                Decimal(bar[k]) if bar.get(k) else None
                for k in ("original_volume", "original_amount")
            )
            metadata = tuple(bar.get(k) for k in ("basis", "trade_status", "reported_source"))
            values[(name, bar["day"])].append((price, units, metadata))
    duplicates = sum(len(rows) > 1 for rows in values.values())
    return {key: v[0] for key, v in values.items() if len(v) == 1}, duplicates


def compare(previous: Path, latest: Path, names: list[str]):
    earlier, duplicates = _history(previous, names)
    later, new_duplicates = _history(latest, names)
    common = earlier.keys() & later.keys()
    return {
        "previous_unique": len(earlier),
        "prior_duplicate_keys": duplicates,
        "latest_duplicate_keys": new_duplicates,
        "shared_unique": len(common),
        "changed": sum(earlier[k] != later[k] for k in common),
        "only_latest_unique": len(later.keys() - earlier.keys()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--daily", type=Path, help="authorized read-only local stock CSV directory"
    )
    parser.add_argument("--previous", action="append", type=Path, default=[])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--sizes", type=int, nargs="+", default=[2, 10, 30])
    args = parser.parse_args()
    if args.runs < 1 or not all(1 <= n <= 30 for n in args.sizes):
        parser.error("expected runs >= 1 and sizes from 1 to 30")
    if args.previous and not args.daily:
        parser.error("previous versions require a primary --daily directory")
    names = symbols(args.daily)
    basis = "forward" if args.daily else "unadjusted"
    print("Local archive" if args.daily else "Synthetic", "+ one simulated correction")
    for version in args.previous:
        print(json.dumps(compare(version, args.daily, names)))
    for size in args.sizes:
        signature = None
        for layout in ("sqlite", "parquet"):
            rows = []
            for _ in range(args.runs):
                with TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    load, keys = _child(_write, root, layout, args.daily, names[:size], basis)
                    read = _child(_read, root, layout, keys)
                    counts, results = _child(_verify, root, layout, keys)
                    if signature is not None and signature != results:
                        raise AssertionError("two layouts or repeated runs disagree")
                    signature = results
                    rows.append({**load, **read})
            values = {key: round(median(row[key] for row in rows), 3) for key in rows[0]}
            print(json.dumps({"layout": layout, "size": size, **values}), flush=True)
        print(json.dumps(counts, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
