"""Phase 3A independent review counterexamples from 9d6de94, exercised on both layouts."""

import csv
import io
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from datax.catalog import Delivery, timestamp
from datax.csv_demo import FIRST, SECOND, SYMBOL, sample
from datax.csv_query import CsvQuery
from datax.csv_source import SESSIONS, parse
from datax.csv_store import CsvWriter
from datax.storage import Conflict, IntegrityError, SnapshotReader, Store

DAY = SESSIONS[19]
EARLY = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"))
LATE = EARLY.replace(fold=1)


@pytest.fixture(params=["sqlite", "parquet"])
def trial(tmp_path, request):
    store = Store(tmp_path, clock=lambda: SECOND)
    writer = CsvWriter(store, layout=request.param, archive_allowed=True)
    reader = CsvQuery(tmp_path, layout=request.param, authorize=lambda *_: True)
    return writer, reader


def _corrupt(store, batch, assignment, args=(), *, table="batches"):
    with closing(sqlite3.connect(store.root / "catalog.sqlite3")) as db:
        changed = db.execute(
            f"UPDATE {table} SET {assignment} WHERE batch_id=?", (*args, batch)
        )
        assert changed.rowcount
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def _source_version(writer):
    first = writer.publish([sample()], edition=1, expected=None).receipt
    file = sample(correct=DAY)
    second = writer.publish([file], edition=2, expected=first.reference).receipt
    return first, file, second


def test_retry_cannot_report_older_valid_snapshot_even_after_racing_writer(trial, monkeypatch):
    writer, query = trial
    first, file, second = _source_version(writer)
    _corrupt(writer.store, second.batch_id, "reference=?", (first.reference,))
    assert query.bar(SYMBOL, DAY, as_of=SECOND, reference=first.reference)["close"] == "20"
    with pytest.raises(IntegrityError):
        writer.publish([file], edition=2, expected=first.reference)
    original = writer.store.receipt
    calls = []

    def missed_first(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs) if len(calls) > 1 else None

    def race(*args, **kwargs):
        raise Conflict("batch ID reused for different input")

    monkeypatch.setattr(writer.store, "receipt", missed_first)
    monkeypatch.setattr(writer.store, "publish", race)
    with pytest.raises(IntegrityError):
        writer.publish([file], edition=2, expected=first.reference)
    assert len(calls) == 2


@pytest.mark.parametrize("kind", ["confirmation", "quarantine"])
def test_no_revision_receipts_have_their_own_reference_rules(trial, kind):
    writer, _ = trial
    first, file, second = _source_version(writer)
    edition = 3 if kind == "confirmation" else None
    prior = writer.publish([file], edition=edition, expected=second.reference).receipt
    assert not prior.revisions
    assert prior.reference == (second.reference if edition else None)
    assert writer.publish([file], edition=edition, expected=None).receipt == prior
    _corrupt(writer.store, prior.batch_id, "reference=?", (first.reference,))
    with pytest.raises(IntegrityError):
        writer.publish([file], edition=edition, expected=second.reference)
    with pytest.raises(IntegrityError):
        writer.publish([sample()], edition=4, expected=second.reference)


@pytest.mark.parametrize(
    ("table", "assignment"),
    [
        ("batches", "quarantine='out_of_order'"),
        ("observations", "sequence=2"),
        ("observations", "revision=1"),
        ("observations", "raw_digest='wrong'"),
        ("observations", "entity_id='other'"),
        ("observations", "source='wrong'"),
        ("observations", "fact_key='wrong'"),
        ("observations", "delivery_id='wrong'"),
        (
            "observations",
            "payload=replace(payload, '\"sequence\":4', '\"sequence\":2'), sequence=2",
        ),
        ("batches", "request=printf('%064d',0)"),
        ("batches", "revisions=2"),
    ],
)
def test_corrupt_confirmation_cannot_lower_observed_order(trial, table, assignment):
    writer, query = trial
    first = writer.publish([sample()], edition=1, expected=None).receipt
    same = writer.publish([sample()], edition=4, expected=first.reference).receipt
    assert same.reference == first.reference and not same.revisions
    _corrupt(writer.store, same.batch_id, assignment, table=table)
    before = set(writer.store.objects.iterdir())
    with pytest.raises(IntegrityError):
        writer.store.receipt(same.dataset_id, same.batch_id)
    with pytest.raises(IntegrityError):
        writer.publish([sample(correct=DAY)], edition=3, expected=first.reference)
    assert set(writer.store.objects.iterdir()) == before
    assert query.bar(SYMBOL, DAY, as_of=SECOND, reference=first.reference)["close"] == "20"


@pytest.mark.parametrize("field", ["source_published_at", "first_seen_at", "fetched_at"])
def test_dst_fold_does_not_let_a_future_file_publish(trial, field):
    writer, query = trial
    writer.store.clock = lambda: EARLY
    with pytest.raises(ValueError, match="future"):
        writer.publish([replace(sample(), **{field: LATE})], edition=1, expected=None)
    with pytest.raises(LookupError):
        query.bar(SYMBOL, DAY, as_of=EARLY)


@pytest.mark.parametrize("transition", range(4))
def test_each_processing_transition_is_checked_between_absolute_instants(trial, transition):
    writer, _ = trial
    writer.store.clock = iter([LATE] * (transition + 1) + [EARLY] * (4 - transition)).__next__
    with pytest.raises(ValueError, match="backwards|available"):
        writer.publish([sample()], edition=1, expected=None)


def test_valid_dst_rollback_may_have_decreasing_wall_clock(trial):
    writer, query = trial
    later = LATE.replace(minute=15)
    writer.store.clock = iter([EARLY, EARLY, later, later, later]).__next__
    writer.publish([replace(sample(), fetched_at=EARLY)], edition=1, expected=None)
    with pytest.raises(LookupError):
        query.metric(SYMBOL, DAY, "MA5", as_of=EARLY)
    result = query.metric(SYMBOL, DAY, "MA5", as_of=later)
    assert result["value"] == "18.00000000"
    assert result["parsed_at"] == timestamp(EARLY)
    assert result["computed_at"] == timestamp(later)


def test_preceding_matrix_with_current_descriptor_is_rejected_before_output(trial):
    writer, _ = trial
    first, file, second = _source_version(writer)
    source = SnapshotReader(writer.store.root, authorize=lambda *_: True)

    def read(ref):
        return source.read(first.dataset_id, reference=ref, include_raw=True)

    old = next(f.raw for f in read(first.reference).facts if f.key == "bars")
    deliveries = [
        Delivery(
            f.source,
            f.delivery_id,
            f.entity_id,
            f.key,
            f.sequence,
            f.value,
            f.available_at,
            old if f.key == "bars" else f.raw,
        )
        for f in read(second.reference).facts
    ]
    target = Store(writer.store.root / "isolated", clock=lambda: SECOND)
    published = target.publish(writer.dataset, "bad-matrix", deliveries, expected=None)
    assert not any(vars(target.audit()).values())
    query = CsvQuery(target.root, layout=writer.layout, authorize=lambda *_: True)
    trial_writer = CsvWriter(target, layout=writer.layout, archive_allowed=True)
    for read_bad in (
        lambda: query.bar(SYMBOL, DAY, as_of=SECOND),
        lambda: query.series(SYMBOL, "close", as_of=SECOND),
        lambda: query.metric(SYMBOL, DAY, "MA5", as_of=SECOND),
        lambda: query.cross_section([SYMBOL], DAY, "MA5", as_of=SECOND),
        lambda: trial_writer.publish([file], edition=3, expected=published.reference),
    ):
        with pytest.raises(IntegrityError, match="partition"):
            read_bad()


def test_bom_precedes_quoted_header_and_preserves_exact_bytes(trial):
    writer, query = trial
    rows = list(csv.reader(io.StringIO(sample().content.decode())))[:21]
    rows[0].append("memo")
    for row in rows[1:]:
        row.append("第一行\r\n第二行")
    output = io.StringIO(newline="")
    csv.writer(output, quoting=csv.QUOTE_ALL).writerows(rows)
    data = output.getvalue().encode("utf-8-sig")
    file = replace(sample(), content=data)
    assert parse(file, FIRST)[0] == data
    writer.publish([file], edition=1, expected=None)
    locator = query.metric(SYMBOL, DAY, "MA5", as_of=SECOND)["inputs"][-1]["locator"]
    assert (locator["line"], locator["end_line"]) == (40, 41)
    assert query.expand(locator, as_of=SECOND) == b"".join(data.splitlines(True)[-2:])


@pytest.mark.parametrize(
    ("status", "flag"),
    [("0", "suspended"), ("missing", "missing"), ("fetch_failed", "fetch_failed")],
)
def test_nonprice_status_still_checks_and_preserves_quote_time(trial, status, flag):
    writer, query = trial
    rows = list(csv.reader(io.StringIO(sample().content.decode())))
    selected = [rows[0] + ["quote_time"]]
    for i, quote in enumerate(["20250924150120", "20250926150120", ""], 18):
        rows[i][rows[0].index("trade_status")] = status
        selected.append(rows[i] + [quote])
    output = io.StringIO(newline="")
    csv.writer(output).writerows(selected)
    writer.publish(
        [replace(sample(), content=output.getvalue().encode())], edition=1, expected=None
    )
    valid, future, missing = [
        query.bar(SYMBOL, day, as_of=SECOND)["candidates"][0] for day in SESSIONS[17:20]
    ]
    assert all(flag in r["flags"] and r["close"] is None for r in (valid, future, missing))
    assert valid["quote_time"] == "2025-09-24T07:01:20.000000+00:00"
    assert future["quote_time"] is None and "invalid_quote_time" in future["flags"]
    assert missing["quote_time"] is None and "invalid_quote_time" not in missing["flags"]


@pytest.mark.parametrize("legacy", [False, True])
def test_projection_can_be_quarantined_before_first_release_then_retried(tmp_path, legacy):
    from datax.market import DAILY
    from datax.storage import Projection

    store = Store(tmp_path, clock=lambda: FIRST)
    candidate = Delivery("test", "bad", "S1", "day", None, "20", FIRST, b"untrusted")
    projection = Projection("daily.v1", FIRST, lambda _: "{}")
    args = dict(expected=None, projection=projection)
    rejected = store.publish(DAILY, "early", [candidate], **args)
    assert rejected.quarantine == "untrusted_sequence"
    if legacy:
        with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
            db.execute("DROP TABLE batch_checks")
            db.commit()
    assert store.receipt(DAILY.dataset_id, "early") == rejected
    assert store.publish(DAILY, "early", [candidate], **args) == rejected
    repaired = replace(candidate, delivery_id="new", sequence=2)
    new = store.publish(DAILY, "fixed", [repaired], **args)
    assert new.revisions == 1
    assert store.receipt(DAILY.dataset_id, "early") == rejected
    assert store.receipt(DAILY.dataset_id, "fixed") == new


def test_request_digest_of_a_first_quarantined_file_is_not_optional(trial):
    writer, _ = trial
    rejected = writer.publish([sample()], edition=None, expected=None).receipt
    _corrupt(writer.store, rejected.batch_id, "request=printf('%064d',0)")
    with pytest.raises(IntegrityError):
        writer.publish([sample()], edition=None, expected=None)
    with pytest.raises(IntegrityError):
        writer.publish([sample()], edition=1, expected=None)


def test_new_csv_cannot_fall_back_to_unchecked_legacy_metadata(trial):
    writer, _ = trial
    first = writer.publish([sample()], edition=1, expected=None).receipt
    with closing(sqlite3.connect(writer.store.root / "catalog.sqlite3")) as db:
        db.execute("DELETE FROM batch_checks")
        db.commit()
    with pytest.raises(IntegrityError, match="missing batch check"):
        writer.publish([sample()], edition=1, expected=None)
    with pytest.raises(IntegrityError, match="missing batch check"):
        writer.publish([sample(correct=DAY)], edition=2, expected=first.reference)
