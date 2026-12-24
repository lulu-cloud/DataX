"""Small reproducible measurement. Values are observations, not performance thresholds."""

import os
import sqlite3
import tracemalloc
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import perf_counter_ns

from datax.catalog import Dataset, Delivery
from datax.storage import SnapshotReader, Store


def test_synthetic_storage_trial(tmp_path, monkeypatch):
    now = datetime(2025, 3, 1, tzinfo=UTC)
    dataset = Dataset("trial", "item", 1, "unit", "synthetic", True)
    items = [
        Delivery(
            "demo",
            f"first-{i}",
            str(i),
            "sample",
            1,
            str(i),
            now,
            f"{i // 16:04}".encode() * 1024,
        )
        for i in range(128)
    ]
    updates = [
        replace(item, delivery_id=f"next-{i}", sequence=2, value="new", raw=b"new!" * 1024)
        for i, item in enumerate(items[:16])
    ]
    staging, journals = [], []
    link = os.link

    def measured_link(src, dst):
        staging.append(Path(src).stat().st_size)
        link(src, dst)

    class Measured(sqlite3.Connection):
        def commit(self):
            journal = tmp_path / "catalog.sqlite3-journal"
            journals.append(journal.stat().st_size if journal.exists() else 0)
            super().commit()

    monkeypatch.setattr(os, "link", measured_link)
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Measured))
    store = Store(tmp_path, clock=lambda: now)
    reader = SnapshotReader(tmp_path, authorize=lambda d, raw: d.access_scope == "synthetic")
    trace_owned = not tracemalloc.is_tracing()
    if trace_owned:
        tracemalloc.start()
    try:
        start = perf_counter_ns()
        first = store.publish(dataset, "1", items, expected=None)
        initial = perf_counter_ns()
        second = store.publish(dataset, "2", updates, expected=first.reference)
        updated = perf_counter_ns()
        result = reader.read("trial", reference=second.reference)
        read = perf_counter_ns()
        restarted = Store(tmp_path, clock=lambda: now)
        receipt = restarted.receipt("trial", "2")
        recovered = perf_counter_ns()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if trace_owned:
            tracemalloc.stop()

    assert first.revisions == 128 and second.revisions == 16 and receipt == second
    assert len(result.facts) == 128 and sum(f.revision == 2 for f in result.facts) == 16
    assert len(staging) == 9 and not restarted.audit().orphans
    times = [start, initial, updated, read, recovered]
    print(
        "publish/update/read/reopen+receipt ms",
        [
            round((end - begin) / 1e6, 3)
            for begin, end in zip(times[:-1], times[1:], strict=True)
        ],
    )
    print(
        "catalog/objects/one-stage/precommit-journal/traced-peak bytes",
        (tmp_path / "catalog.sqlite3").stat().st_size,
        sum(p.stat().st_size for p in store.objects.iterdir()),
        max(staging),
        max(journals),
        peak,
    )
