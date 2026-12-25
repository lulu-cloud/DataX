"""Phase 3A independent review counterexamples exercised on both layouts."""

import csv
import io
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from datax.catalog import Delivery, timestamp
from datax.csv_demo import FIRST, SECOND, SYMBOL, sample
from datax.csv_partition import processing
from datax.csv_query import CsvQuery
from datax.csv_source import SESSIONS, WINDOW_END, parse
from datax.csv_store import CsvWriter
from datax.market import encode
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


def _delivery(fact):
    return Delivery(
        fact.source,
        fact.delivery_id,
        fact.entity_id,
        fact.key,
        fact.sequence,
        fact.value,
        fact.available_at,
        fact.raw,
        fact.processing,
    )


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


@pytest.mark.parametrize(
    "damage",
    [
        "old_matrix",
        "old_processing",
        "old_matrix_and_processing",
        "missing_processing",
        "old_matrix_missing_processing",
    ],
)
def test_preceding_matrix_with_current_descriptor_is_rejected_before_output(trial, damage):
    writer, _ = trial
    first, file, second = _source_version(writer)
    source = SnapshotReader(writer.store.root, authorize=lambda *_: True)

    def read(ref):
        return source.read(first.dataset_id, reference=ref, include_raw=True)

    old = next(f for f in read(first.reference).facts if f.key == "bars")
    deliveries = []
    for fact in read(second.reference).facts:
        raw, proof = fact.raw, fact.processing
        if fact.key == "bars":
            if "old_matrix" in damage:
                raw = old.raw
            if damage in ("old_processing", "old_matrix_and_processing"):
                proof = old.processing
            if "missing_processing" in damage:
                proof = None
        deliveries.append(replace(_delivery(fact), raw=raw, processing=proof))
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


@pytest.mark.parametrize("lag", [timedelta(0), timedelta(days=1)])
def test_return_to_same_price_cannot_borrow_a_different_delivery_clock(trial, lag):
    writer, query = trial
    reader = SnapshotReader(writer.store.root, authorize=lambda *_: True)
    now = FIRST
    writer.store.clock = lambda: now
    ref = None
    releases = []
    fields = ("imported_at", "parsed_at", "computed_at")
    for edition, file in enumerate((sample(), sample(correct=DAY), sample()), 1):
        now = FIRST + lag * (edition - 1)
        ref = writer.publish([file], edition=edition, expected=ref).receipt.reference
        data = reader.read(writer.dataset.dataset_id, reference=ref, include_raw=True)
        releases.append({f.key: _delivery(f) for f in data.facts})
        bar = query.bar(SYMBOL, DAY, as_of=now, reference=ref)
        assert bar["close"] == ("21" if edition == 2 else "20")
        assert all(bar[k] == timestamp(now) for k in fields)
    first, current = releases[0]["bars"], releases[2]["bars"]
    assert first.value == current.value and first.raw == current.raw
    assert first.processing != current.processing

    def reload(name, bars):
        target = Store(writer.store.root / name, clock=lambda: now + timedelta(seconds=1))
        items = [releases[2]["csv"], bars]
        target.publish(writer.dataset, "reload", items, expected=None)
        assert not any(vars(target.audit()).values())
        return CsvQuery(target.root, layout=writer.layout, authorize=lambda *_: True)

    as_of = now + timedelta(seconds=1)
    exact = reload("exact", current).bar(SYMBOL, DAY, as_of=as_of)
    assert exact["selected"]["locator"]["edition"] == 3
    assert all(exact[k] == timestamp(now) for k in (*fields, "available_at"))
    early = dict.fromkeys(fields, timestamp(WINDOW_END - timedelta(microseconds=1)))
    edited = dict.fromkeys(fields, timestamp(now - timedelta(seconds=1)))
    bad = {
        "other_proof": replace(current, processing=first.processing),
        "other_materialization": first,
        "changed_clock": replace(
            current, processing=encode(json.loads(current.processing) | edited)
        ),
        "changed_id": replace(current, delivery_id="other"),
        "changed_sequence": replace(current, sequence=2),
        "changed_available": replace(current, available_at=as_of),
        "before_window": replace(
            current,
            processing=processing(
                current, early, {releases[2]["csv"].source: releases[2]["csv"]}
            ),
        ),
    }
    for name, matrix in bad.items():
        other = reload(name, matrix)
        message = "partition processing times" if name == "before_window" else "partition"
        with pytest.raises(IntegrityError, match=message):
            other.bar(SYMBOL, DAY, as_of=as_of)
        with pytest.raises(IntegrityError, match=message):
            other.metric(SYMBOL, DAY, "MA5", as_of=as_of)

    # A higher confirmation must leave the actual materialization untouched.
    now = as_of
    confirmation = writer.publish([sample()], edition=4, expected=ref)
    assert confirmation.partitions_built == confirmation.receipt.revisions == 0
    assert confirmation.receipt.reference == ref
    confirmed = query.bar(SYMBOL, DAY, as_of=now)
    assert confirmed["imported_at"] == exact["imported_at"]
    assert confirmed["selected"]["locator"]["edition"] == 3


def test_window_closes_at_the_exchange_instant_and_one_source_can_remain_older(trial):
    writer, query = trial
    now = WINDOW_END - timedelta(microseconds=1)
    writer.store.clock = lambda: now
    second = replace(sample(), channel="other")
    with pytest.raises(ValueError, match="calendar window"):
        writer.publish([sample(), second], edition=1, expected=None)
    now = WINDOW_END
    first = writer.publish([sample(), second], edition=1, expected=None).receipt
    assert query.bar(SYMBOL, DAY, as_of=now)["imported_at"] == timestamp(WINDOW_END)
    now = FIRST
    writer.publish([sample(correct=DAY), second], edition=2, expected=first.reference)
    result = query.bar(SYMBOL, DAY, as_of=now)
    assert result["imported_at"] == timestamp(now)
    assert sorted(c["locator"]["edition"] for c in result["candidates"]) == [1, 2]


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


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "lag", [timedelta(0), timedelta(microseconds=1), timedelta(seconds=10)]
)
def test_unrelated_quarantined_input_retries_with_any_processing_clock(trial, reverse, lag):
    writer, query = trial
    now = FIRST
    writer.store.clock = lambda: now
    a, b = ("009901.SZ", SYMBOL) if reverse else (SYMBOL, "009901.SZ")
    accepted = writer.publish([sample(b)], edition=4, expected=None).receipt
    batch = [sample(a), sample(b, correct=DAY)]
    if reverse:
        batch.reverse()
    rejected = writer.publish(batch, edition=3, expected=accepted.reference).receipt
    assert rejected.quarantine == "out_of_order"
    assert not rejected.revisions and rejected.reference is None
    with pytest.raises(LookupError):
        query.bar(a, DAY, as_of=now)
    assert query.bar(b, DAY, as_of=now)["close"] == "20"
    now += lag
    single = writer.publish([sample(a)], edition=3, expected=accepted.reference).receipt
    assert single.revisions == 2 and not single.quarantine
    result = query.bar(a, DAY, as_of=now)
    assert result["imported_at"] == timestamp(now)
    assert result["selected"]["locator"]["edition"] == 3
    assert query.metric(a, DAY, "MA5", as_of=now)["value"] == "18.00000000"
    assert query.bar(b, DAY, as_of=now)["selected"]["locator"]["edition"] == 4
    assert (
        writer.publish(list(reversed(batch)), edition=3, expected=single.reference).receipt
        == rejected
    )
    assert writer.publish([sample(a)], edition=3, expected=None).receipt == single
    changed = writer.publish(
        [sample(a, correct=DAY)], edition=3, expected=single.reference
    ).receipt
    assert changed.quarantine == "sequence_conflict"
    assert query.bar(a, DAY, as_of=now)["close"] == "20"


def test_disputed_edition_is_not_resolved_by_reprocessing(trial):
    writer, query = trial
    other = "009901.SZ"
    writer.store.clock = lambda: FIRST
    first = writer.publish([sample(other)], edition=4, expected=None).receipt
    both = writer.publish(
        [sample(other), sample()], edition=3, expected=first.reference
    ).receipt
    assert both.quarantine == "out_of_order"
    writer.store.clock = lambda: SECOND
    for candidate in (sample(correct=DAY), sample()):
        result = writer.publish([candidate], edition=3, expected=first.reference).receipt
        assert result.quarantine == "sequence_conflict"
    with pytest.raises(LookupError):
        query.series(SYMBOL, "close", as_of=SECOND)
    repaired = writer.publish(
        [sample(correct=DAY)], edition=4, expected=first.reference
    ).receipt
    assert repaired.revisions == 2 and query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "21"


@pytest.mark.parametrize("legacy", [True, False])
def test_first_projection_on_a_confirmation_needs_no_plan_in_prior_snapshot(tmp_path, legacy):
    from datax.catalog import Dataset
    from datax.storage import Projection

    dataset = Dataset("generic", "entity/day", 1, "CNY", "trial", True)
    x = Delivery("vendor", "x", "S", "day", 1, "20", FIRST, b"20")
    y = replace(x, delivery_id="y", sequence=2)
    z = replace(x, delivery_id="z", sequence=3, value="21", raw=b"21")
    plan = Projection("generic.v1", FIRST, lambda _: "{}")
    store = Store(tmp_path, clock=lambda: FIRST)
    first = store.publish(dataset, "x", [x], expected=None)
    same = store.publish(dataset, "y", [y], expected=first.reference, projection=plan)
    assert not same.revisions and same.reference == first.reference
    if legacy:
        # The accepted DTX2 layout had no checks table and no processing field.
        with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
            db.execute("DROP TABLE batch_checks")
            assert all(
                '"processing"' not in row[0]
                for row in db.execute("SELECT payload FROM observations")
            )
            db.commit()
    reopened = Store(tmp_path, clock=lambda: SECOND)
    assert reopened.receipt(dataset.dataset_id, "y") == same
    assert reopened.publish(dataset, "y", [y], expected=None, projection=plan) == same
    with pytest.raises(Conflict, match="batch ID"):
        reopened.publish(
            dataset, "y", [y], expected=None, projection=replace(plan, computed_at=SECOND)
        )
    corrected = reopened.publish(dataset, "z", [z], expected=first.reference)
    assert corrected.revisions == 1
    assert reopened.receipt(dataset.dataset_id, "y") == same
    reader = SnapshotReader(tmp_path, authorize=lambda *_: True)
    assert reader.read(dataset.dataset_id, reference=first.reference).facts[0].value == "20"
    assert reader.latest(dataset.dataset_id).facts[0].value == "21"


@pytest.mark.parametrize(
    "case", ["channel_a", "channel_z", "single", "new_symbol", "confirm", "older", "untrusted"]
)
def test_clock_catch_up_at_commit_cannot_publish_a_backdated_replacement(trial, case):
    writer, query = trial
    channels = case.startswith("channel_")
    retained = [replace(sample(), channel=case[-1])] if channels else []
    original = [sample(), *retained]
    symbol = "009901.SZ" if case == "new_symbol" else SYMBOL
    replacement = [sample(symbol, correct=DAY), *retained]
    files = original if case == "confirm" else replacement
    edition = {"older": 3, "untrusted": None}.get(case, 5)
    # The retained source became available at T. Other cases make the previous
    # availability earlier than T so checking only individual files cannot pass.
    start = SECOND if channels else FIRST
    writer.store.clock = iter([start] * 4 + [SECOND]).__next__
    first = writer.publish(original, edition=4, expected=None).receipt
    catalog = writer.store.root / "catalog.sqlite3"
    before = catalog.read_bytes(), set(writer.store.objects.iterdir())
    ticks = 2 if case == "confirm" else 4
    writer.store.clock = iter([SECOND - timedelta(microseconds=1)] * ticks + [SECOND]).__next__
    with pytest.raises(ValueError, match="prior publication"):
        writer.publish(files, edition=edition, expected=first.reference)
    assert (catalog.read_bytes(), set(writer.store.objects.iterdir())) == before
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["snapshot"] == first.reference

    # Same instant in a different timezone is a valid retry after a rejected import.
    writer.store.clock = lambda: SECOND.astimezone(ZoneInfo("America/New_York"))
    repaired = writer.publish(files, edition=edition, expected=first.reference).receipt
    assert repaired.quarantine == {
        "older": "out_of_order",
        "untrusted": "untrusted_sequence",
    }.get(case)
    changed = case not in ("confirm", "older", "untrusted")
    assert repaired.revisions == (2 if changed else 0)
    assert bool(repaired.reference) == (repaired.quarantine is None)
    head = repaired.reference or first.reference

    def verify(bar, corrected):
        if channels:
            assert bar["close"] is None and bar["reasons"] == ["source_conflict"]
            assert sorted(c["close"] for c in bar["candidates"]) == [
                "20",
                "21" if corrected else "20",
            ]
        else:
            assert bar["close"] == ("21" if corrected else "20")
        for candidate in bar["candidates"]:
            locator = candidate["locator"]
            assert (
                query.expand(locator, as_of=SECOND).split(b",")[5].decode()
                == candidate["close"]
            )

    def replay():
        # All original, corrected, confirmation and quarantine receipts precede the clock read.
        writer.store.clock = lambda: pytest.fail("a replay must not sample the new clock")
        assert writer.publish(original, edition=4, expected=None).receipt == first
        assert (
            writer.publish(files, edition=edition, expected=first.reference).receipt == repaired
        )
        verify(query.bar(SYMBOL, DAY, as_of=SECOND, reference=first.reference), False)
        verify(query.bar(symbol, DAY, as_of=SECOND, reference=head), changed)

    verify(query.bar(symbol, DAY, as_of=SECOND), changed)
    replay()
    writer.store.clock = lambda: SECOND
    follow_up = [sample(symbol), *retained] if changed else replacement
    final = writer.publish(follow_up, edition=6, expected=head).receipt
    assert final.revisions == 2
    verify(query.bar(symbol, DAY, as_of=SECOND), not changed)
    replay()
    assert writer.publish(follow_up, edition=6, expected=head).receipt == final
    assert not any(vars(writer.store.audit()).values())


def test_dst_rollback_across_csv_releases_is_compared_by_instant(trial):
    writer, query = trial
    writer.store.clock = lambda: EARLY
    first = writer.publish([sample()], edition=1, expected=None).receipt
    writer.store.clock = lambda: LATE.replace(minute=15)
    changed = writer.publish([sample(correct=DAY)], edition=2, expected=first.reference).receipt
    assert query.bar(SYMBOL, DAY, as_of=EARLY)["close"] == "20"
    assert query.bar(SYMBOL, DAY, as_of=LATE)["close"] == "21"
    writer.store.clock = iter([EARLY] * 4 + [LATE]).__next__
    with pytest.raises(ValueError, match="prior publication"):
        writer.publish([sample()], edition=3, expected=changed.reference)
    writer.store.clock = lambda: LATE
    writer.publish([sample()], edition=3, expected=changed.reference)
    assert query.bar(SYMBOL, DAY, as_of=LATE)["close"] == "20"


def test_confirmation_and_quarantine_can_overlap_processing_but_not_reverse_commit_order(trial):
    writer, query = trial
    original = [sample()]
    correction = [sample(correct=DAY)]
    rejected = writer.publish(original, edition=None, expected=None).receipt
    assert rejected.quarantine == "untrusted_sequence" and rejected.reference is None
    # There is no published parent before the first successful batch.
    writer.store.clock = iter([FIRST] * 4 + [SECOND]).__next__
    first = writer.publish(original, edition=1, expected=None).receipt
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "20"
    later = SECOND + timedelta(minutes=1)
    writer.store.clock = lambda: later
    same = writer.publish(original, edition=4, expected=first.reference).receipt
    older = writer.publish(correction, edition=3, expected=first.reference).receipt
    assert same.reference == first.reference and not same.revisions
    assert older.quarantine == "out_of_order" and older.reference is None
    writer.store.clock = lambda: SECOND
    with pytest.raises(ValueError, match="batch clock moved backwards"):
        writer.publish(correction, edition=5, expected=first.reference)
    assert query.bar(SYMBOL, DAY, as_of=later)["snapshot"] == first.reference
    writer.store.clock = iter([SECOND] * 4 + [later]).__next__
    changed = writer.publish(correction, edition=5, expected=first.reference).receipt
    assert changed.revisions == 2
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "20"
    current = query.bar(SYMBOL, DAY, as_of=later)
    assert current["close"] == "21" and current["imported_at"] == timestamp(SECOND)
    writer.store.clock = lambda: pytest.fail("a replay must not sample the new clock")
    for files, edition, receipt in (
        (original, None, rejected),
        (original, 1, first),
        (original, 4, same),
        (correction, 3, older),
        (correction, 5, changed),
    ):
        assert writer.publish(files, edition=edition, expected=None).receipt == receipt
    assert not any(vars(writer.store.audit()).values())


@pytest.mark.parametrize("dual", [False, True])
def test_individually_valid_deliveries_cannot_be_mixed_across_batches(trial, dual):
    writer, _ = trial
    files = [sample(), replace(sample(), channel="extra")] if dual else [sample()]

    def release(name, imported, available, edition=3, extra=False):
        ticks = [imported] * (5 if extra else 3) + [available] * 2
        store = Store(writer.store.root / name, clock=iter(ticks).__next__)
        branch = CsvWriter(store, layout=writer.layout, archive_allowed=True)
        batch = [*files, sample("609901.SH")] if extra else files
        branch.publish(batch, edition=edition, expected=None)
        reader = SnapshotReader(store.root, authorize=lambda *_: True)
        snapshot = reader.latest(writer.dataset.dataset_id, include_raw=True)
        return {f.source: _delivery(f) for f in snapshot.facts if SYMBOL in f.entity_id}

    x = release("x", FIRST, SECOND, extra=True)
    y = release("y", SECOND, SECOND)
    older = release("older", SECOND, SECOND, edition=2)
    assert x["datax"].raw == y["datax"].raw
    assert x["datax"].delivery_id != y["datax"].delivery_id

    def restored(name, rows):
        store = Store(writer.store.root / name, clock=lambda: SECOND)
        receipt = store.publish(writer.dataset, "reload", list(rows.values()), expected=None)
        assert receipt.reference and not any(vars(store.audit()).values())
        return CsvQuery(store.root, layout=writer.layout, authorize=lambda *_: True)

    for name, rows, imported in [("exact-x", x, FIRST), ("exact-y", y, SECOND)]:
        bar = restored(name, rows).bar(SYMBOL, DAY, as_of=SECOND)
        assert bar["imported_at"] == timestamp(imported)
        assert bar["close"] == (None if dual else "20")
    mixed = {
        "cross-batch": dict(y, datax=x["datax"]),
        "foreign-channel": dict(y, teaching=x["teaching"]),
        "all-older": dict(older, datax=y["datax"]),
    }
    if dual:
        early = release("early", FIRST, FIRST)
        mixed["split-maxima"] = dict(y, teaching=early["teaching"], extra=older["extra"])
        # One matching new channel must not cover for an unrelated older one.
        mixed["unrelated-old"] = dict(y, extra=older["extra"])

    for name, rows in mixed.items():
        query = restored(name, rows)
        with pytest.raises(IntegrityError, match="partition evidence"):
            query.bar(SYMBOL, DAY, as_of=SECOND)
        with pytest.raises(IntegrityError, match="partition evidence"):
            query.metric(SYMBOL, DAY, "MA5", as_of=SECOND)
        if name == "unrelated-old":
            continue
        # Rebuilding the checksum does not relax the independent same-batch rules.
        bars = rows["datax"]
        times = dict.fromkeys(("imported_at", "parsed_at", "computed_at"), timestamp(SECOND))
        sources = {key: item for key, item in rows.items() if item.key == "csv"}
        new = replace(bars, processing=processing(bars, times, sources))
        query = restored("rebound-" + name, dict(rows, datax=new))
        with pytest.raises(IntegrityError, match="partition delivery"):
            query.bar(SYMBOL, DAY, as_of=SECOND)


def test_confirmed_sources_keep_the_origin_actually_retained_by_merge(trial):
    writer, query = trial
    writer.store.clock = lambda: FIRST
    a, b = sample(), replace(sample(), channel="extra")
    first = writer.publish([a, b], edition=1, expected=None).receipt
    writer.store.clock = lambda: SECOND
    same = writer.publish([a, b], edition=4, expected=first.reference).receipt
    assert same.reference == first.reference and same.revisions == 0
    a2, b2 = sample(correct=DAY), replace(sample(correct=DAY), channel="extra")
    update = writer.publish([a2, b], edition=5, expected=first.reference).receipt
    other = writer.publish([a2, b2], edition=6, expected=update.reference).receipt
    for receipt, editions in (
        (first, [1, 1]),
        (same, [1, 1]),
        (update, [1, 5]),
        (other, [5, 6]),
    ):
        bar = query.bar(SYMBOL, DAY, as_of=SECOND, reference=receipt.reference)
        assert bar["reasons"] == ["source_conflict"]
        assert sorted(c["locator"]["edition"] for c in bar["candidates"]) == editions
        assert bar["imported_at"] == timestamp(FIRST if editions == [1, 1] else SECOND)
    assert writer.publish([a, b], edition=4, expected=None).receipt == same
    assert writer.publish([a2, b], edition=5, expected=None).receipt == update
    assert writer.publish([a2, b2], edition=6, expected=None).receipt == other
