"""R1, R5 and R6 plus the three distinct knowledge and publication boundaries."""

import json
import socket
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, timedelta
from decimal import Decimal
from hashlib import sha256

import pytest

from datax import _objects, metrics
from datax.catalog import timestamp
from datax.demo import run_demo
from datax.market import DAILY, DAYS, NOTICE, RETRO, UNIVERSE
from datax.notices import notice_steps
from datax.publish import publish_daily, recompute
from datax.quality import normalize
from datax.query import MarketQuery
from datax.source import FIRST, SECOND, sample_row
from datax.storage import Conflict, IntegrityError, SnapshotReader, Store

TICK = timedelta(microseconds=1)
DAY = DAYS[19]


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    return run_demo(tmp_path_factory.mktemp("published"))


def reader(root):
    return SnapshotReader(root, authorize=lambda *_: True)


def test_three_modes_have_separate_cutoffs_and_references(case):
    query = case.query
    first, second = case.before.snapshot, case.corrected.snapshot
    assert len(first.facts) == len(second.facts) == 360
    assert len(DAYS) == 60 and len(UNIVERSE) == 6
    assert {f.entity_id for f in first.facts} == {i.entity_id for i in UNIVERSE}
    assert second.previous == first.reference and case.replay.snapshot == first
    assert query.as_of(FIRST.astimezone(UTC)).snapshot == first
    # The correction has already been observed and calculated, but is not published.
    assert query.as_of(SECOND - TICK).snapshot == first
    assert query.as_of(SECOND).snapshot == second
    with pytest.raises(LookupError):
        query.as_of(FIRST - TICK)
    with pytest.raises(ValueError, match="timezone"):
        query.as_of(FIRST.replace(tzinfo=None))
    with pytest.raises(ValueError, match="cutoff"):
        query.replay(second.reference, as_of=SECOND - TICK)
    with pytest.raises(ValueError):
        query.replay(first.reference, as_of=None)
    with pytest.raises(LookupError):
        query.replay("not-a-reference", as_of=SECOND)
    retro = case.retrospective
    assert retro.snapshot.definition == RETRO and retro.snapshot.reference != second.reference
    assert retro.source_reference == second.reference and retro.original_as_of == timestamp(
        FIRST
    )
    assert retro.mode == "retrospective" and retro.snapshot.published_at > SECOND
    assert query.as_of(retro.snapshot.published_at).snapshot == second
    assert case.missing.snapshot.previous == second.reference
    assert retro.metric("S1", DAY, "MA5")["value"] == "18.20000000"
    assert retro.metric("S1", DAY, "MA5")["computed_at"] > timestamp(SECOND)
    with pytest.raises(ValueError, match="cutoff"):
        query.retrospective(retro.snapshot.reference, as_of=SECOND)
    with pytest.raises(LookupError):
        query.replay(retro.snapshot.reference, as_of=retro.snapshot.published_at)
    with pytest.raises(LookupError):
        query.retrospective(first.reference, as_of=SECOND)


def test_r1_full_series_hand_values_warmup_and_revision_boundaries(case):
    before, after = case.before, case.corrected
    expected = {
        5: ("3.00000000", None, None),
        6: ("4.00000000", None, "5.00000000"),
        20: ("18.00000000", "10.50000000", "0.33333333"),
        25: ("23.00000000", "15.50000000", "0.25000000"),
    }
    names = ("MA5", "MA20", "RETURN5")
    for n, numbers in expected.items():
        assert tuple(before.metric("S1", DAYS[n - 1], m)["value"] for m in names) == numbers
    assert tuple(after.metric("S1", DAY, m)["value"] for m in names) == (
        "18.20000000",
        "10.55000000",
        "0.40000000",
    )
    assert after.metric("S1", DAYS[24], "RETURN5")["value"] == "0.19047619"
    for name, first in zip(names, (5, 20, 6), strict=True):
        changed_values, changed_inputs = [], []
        for n, day in enumerate(DAYS, 1):
            one, two = (view.metric("S1", day, name) for view in (before, after))
            if one["value"] != two["value"]:
                changed_values.append(n)
            if one["inputs"] != two["inputs"]:
                changed_inputs.append(n)
            for result, view in ((one, before), (two, after)):
                assert result["warmup"] == (n < first)
                assert result["snapshot"] == view.snapshot.reference
                assert result["available_at"] == result["computed_at"] <= result["published_at"]
                bars = []
                for ref in result["inputs"]:
                    bar = view.bar("S1", ref["day"])
                    assert ref["revision"] == bar["revision"]
                    assert ref["raw_digest"] == bar["raw_digest"]
                    assert ref["available_at"] <= result["available_at"]
                    assert ref["origin_batch"] == (
                        "correction" if view is after and ref["day"] == DAY else "first"
                    )
                    bars.append(Decimal(bar["strict_close"]))
                if n < first:
                    assert result["value"] is None
                else:
                    assert len(bars) == first
                    answer = bars[-1] / bars[0] - 1 if name == "RETURN5" else sum(bars) / first
                    assert result["value"] == f"{answer:.8f}"
        assert changed_inputs == list(range(20, 20 + first))
        assert changed_values == ([20, 25] if name == "RETURN5" else changed_inputs)
    assert before.bar("S2", DAY) == after.bar("S2", DAY)
    assert case.missing.metric("S1", DAY, "MA20")["gaps"] == [
        {"day": DAYS[18], "reasons": ["missing"]}
    ]


def test_r1_retries_higher_equal_order_disputes_and_true_reversion(tmp_path):
    store = Store(tmp_path, clock=lambda: SECOND)
    query = MarketQuery(reader(tmp_path))
    a = sample_row("S1", 20)
    b = sample_row("S1", 20, sequence=2, close=21, received_at=SECOND)
    first = publish_daily(store, "a", [a, a], expected=None, computed_at=FIRST)
    assert first.revisions == 1
    second = publish_daily(store, "b", [b], expected=first.reference, computed_at=SECOND)
    assert query.as_of(SECOND).snapshot.reference == second.reference
    assert publish_daily(store, "a", [a, a], expected=None, computed_at=FIRST) == first
    with pytest.raises(Conflict, match="batch ID"):
        publish_daily(store, "a", [a, a], expected=None, computed_at=SECOND)
    with pytest.raises(Conflict, match="projection"):
        store.publish(
            DAILY, "drop", [normalize(sample_row("S1", 19))], expected=second.reference
        )
    with pytest.raises(Conflict, match="stale"):
        publish_daily(store, "stale", [b], expected=first.reference, computed_at=SECOND)

    def update(batch, row, *, ref=second.reference):
        return publish_daily(store, batch, [row], expected=ref, computed_at=SECOND)

    assert update("late-retry", a).reference == second.reference
    assert update("confirmation", sample_row("S1", 20, sequence=4, close=21)).revisions == 0
    assert update("intermediate", sample_row("S1", 20, sequence=3)).quarantine == "out_of_order"
    assert update("untrusted", replace(a, sequence=None, delivery_id="x")).quarantine
    assert update("dispute", replace(a, raw=b"{}")).quarantine == "delivery_conflict"
    assert query.as_of(SECOND).snapshot.reference == second.reference
    restored = update("back", sample_row("S1", 20, sequence=5, received_at=SECOND))
    assert len({first.reference, second.reference, restored.reference}) == 3
    values = [
        query.replay(item.reference, as_of=SECOND).bar("S1", DAY)
        for item in (first, second, restored)
    ]
    assert [(v["revision"], v["close"]) for v in values] == [(1, "20"), (2, "21"), (3, "20")]
    assert values[0]["raw_digest"] == values[2]["raw_digest"]
    assert query.as_of(SECOND).snapshot.reference == restored.reference


def test_r5_date_only_directory_file_parsed_fact_then_correction(case):
    query = case.query
    stages = notice_steps()
    with pytest.raises(LookupError):
        query.notice(stages[0][1].available_at)
    prior = None
    versions = []
    for n, (published, delivery) in enumerate(stages):
        if prior:
            assert query.notice(published - TICK) == prior
        current = query.notice(published)
        assert current.definition == NOTICE
        assert current.previous == (prior.reference if prior else None)
        fact = current.facts[0]
        assert fact.revision == n + 1 and fact.raw is None
        assert fact.available_at == delivery.available_at < current.published_at
        value = json.loads(fact.value)
        assert value["precision"] == "date" and "published_at" not in value
        assert value["stage"] == ("directory", "file", "parsed", "corrected")[n]
        if n < 2:
            assert "items" not in value and "parsed_at" not in value
        else:
            assert value["items"] == (100 if n == 2 else 99)
            assert value["parsed_at"] == timestamp(delivery.available_at)
        prior = current
        versions.append(current)
    assert json.loads(query.notice(stages[1][0], include_raw=True).facts[0].raw)["items"] == 100
    seen = json.loads(versions[2].facts[0].value)
    assert seen["first_seen_at"] == timestamp(stages[1][1].available_at)
    assert seen["parsed_at"] > seen["first_seen_at"]
    assert versions[1].facts[0].raw_digest == versions[2].facts[0].raw_digest
    assert query.notice(stages[3][0], reference=versions[2].reference) == versions[2]
    with pytest.raises(ValueError, match="cutoff"):
        query.notice(stages[2][0], reference=versions[3].reference)


def test_r6_late_or_interrupted_calculation_cannot_publish_mixed_data(tmp_path, monkeypatch):
    store = Store(tmp_path, clock=lambda: FIRST)
    query = MarketQuery(reader(tmp_path))
    rows = [sample_row("S1", n) for n in range(1, 21)]
    first = publish_daily(store, "a", rows, expected=None, computed_at=FIRST)
    store.clock = lambda: SECOND
    change = sample_row("S1", 20, sequence=2, close=21, received_at=SECOND)

    def update(when):
        return publish_daily(store, "b", [change], expected=first.reference, computed_at=when)

    with pytest.raises(ValueError, match="predates"):
        update(SECOND - TICK)
    with pytest.raises(ValueError, match="calculation not yet"):
        update(SECOND + TICK)

    def interrupted(*args, **kwargs):
        raise OSError("interrupted")

    for module, name in [(metrics, "compute"), (_objects, "sync_directory")]:
        with monkeypatch.context() as patch:
            patch.setattr(module, name, interrupted)
            with pytest.raises(OSError):
                update(SECOND)
        assert store.receipt(DAILY.dataset_id, "b") is None
        old = query.as_of(SECOND)
        assert old.snapshot.reference == first.reference
        assert old.bar("S1", DAY)["revision"] == 1
        assert old.metric("S1", DAY, "MA20")["value"] == "10.50000000"
    second = update(SECOND)
    assert query.as_of(SECOND).snapshot.reference == second.reference
    assert query.as_of(SECOND).metric("S1", DAY, "MA20")["value"] == "10.55000000"
    with monkeypatch.context() as patch:
        patch.setattr(_objects, "sync_directory", interrupted)
        with pytest.raises(OSError):
            recompute(
                store,
                reader(tmp_path),
                "late",
                original_as_of=FIRST,
                source_reference=second.reference,
                computed_at=SECOND,
                expected=None,
            )
    assert store.receipt(RETRO.dataset_id, "late") is None
    assert query.as_of(SECOND).snapshot.reference == second.reference
    with pytest.raises(ValueError, match="later information"):
        recompute(
            store,
            reader(tmp_path),
            "wrong",
            original_as_of=FIRST,
            source_reference=first.reference,
            computed_at=SECOND,
            expected=None,
        )
    with pytest.raises(ValueError, match="cutoff"):
        recompute(
            store,
            reader(tmp_path),
            "early",
            original_as_of=FIRST,
            source_reference=second.reference,
            computed_at=SECOND - TICK,
            expected=None,
        )


def test_r6_read_only_missing_and_permission_boundaries(case, monkeypatch):
    root = case.query.reader.root
    scopes = {("demo.daily", False), ("demo.daily", True), ("demo.recompute", False)}
    query = MarketQuery(
        SnapshotReader(root, authorize=lambda d, raw: (d.dataset_id, raw) in scopes)
    )

    def forbidden(*args, **kwargs):
        pytest.fail("read path attempted network, calculation or write")

    for module, key in (
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (socket.socket, "connect"),
        (metrics, "compute"),
        (metrics, "calculate"),
        (_objects, "archive"),
        (Store, "publish"),
    ):
        monkeypatch.setattr(module, key, forbidden)
    modes = {p: p.stat().st_mode for p in [root, *root.rglob("*")]}
    try:
        for path in modes:
            path.chmod(0o500 if path.is_dir() else 0o400)
        before = {p: p.stat().st_mtime_ns for p in modes}
        old = query.as_of(FIRST)
        raw = query.expand(old.source_reference, "S1", DAY, as_of=FIRST)
        assert sha256(raw).hexdigest() == old.bar("S1", DAY)["raw_digest"]
        assert json.loads(raw)["close"] == 20
        assert query.replay(old.source_reference, as_of=SECOND).snapshot == old.snapshot
        gap = query.as_of(case.missing.as_of).metric("S1", DAY, "MA20")
        assert gap["value"] is None and gap["valid_days"] == 19
        with pytest.raises(PermissionError):
            old.metric("S1", DAY, "FUTURE_RETURN5")
        scopes.remove((DAILY.dataset_id, True))
        with pytest.raises(PermissionError, match="raw"):
            query.expand(old.source_reference, "S1", DAY, as_of=SECOND)
        assert query.as_of(SECOND).metric("S1", DAY, "MA5")["value"] == "18.20000000"
        scopes.remove((DAILY.dataset_id, False))
        with pytest.raises(PermissionError):
            query.replay(old.source_reference, as_of=SECOND)
        with pytest.raises(PermissionError):
            query.retrospective(
                case.retrospective.snapshot.reference, as_of=case.retrospective.as_of
            )
        assert {p: p.stat().st_mtime_ns for p in [root, *root.rglob("*")]} == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def test_strict_selection_does_not_fall_back_on_corruption(tmp_path):
    store = Store(tmp_path, clock=lambda: FIRST)
    query = MarketQuery(reader(tmp_path))
    old = publish_daily(store, "a", [sample_row("S1", 20)], expected=None, computed_at=FIRST)
    store.clock = lambda: SECOND
    corrected = sample_row("S1", 20, sequence=2, close=21)
    publish_daily(store, "b", [corrected], expected=old.reference, computed_at=SECOND)
    (store.objects / sha256(corrected.raw).hexdigest()).unlink()
    with pytest.raises(IntegrityError):
        query.as_of(SECOND)
    assert query.as_of(FIRST).snapshot.reference == old.reference


@pytest.mark.parametrize(
    "damage", ["late", "zero", "wrong_count", "missing", "receipt_only", "wrong_ref"]
)
@pytest.mark.parametrize("confirmation", [False, True])
def test_damaged_publication_receipt_never_hides_a_revision(tmp_path, damage, confirmation):
    store = Store(tmp_path, clock=lambda: FIRST)
    query = MarketQuery(reader(tmp_path))
    rows = [sample_row("S1", n) for n in range(1, 21)]
    first = publish_daily(store, "first", rows, expected=None, computed_at=FIRST)
    store.clock = lambda: SECOND
    correction = sample_row("S1", 20, sequence=2, close=21, received_at=SECOND)
    second = publish_daily(
        store, "correct", [correction], expected=first.reference, computed_at=SECOND
    )
    if confirmation:
        same = sample_row("S1", 20, sequence=3, close=21, received_at=SECOND)
        receipt = publish_daily(
            store, "confirm", [same], expected=second.reference, computed_at=SECOND
        )
        assert receipt.reference == second.reference and receipt.revisions == 0
    assert query.as_of(SECOND).metric("S1", DAY, "MA20")["value"] == "10.55000000"
    assert query.as_of(SECOND - TICK).snapshot.reference == first.reference

    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        if damage == "late":
            db.execute(
                "UPDATE batches SET recorded_at=? WHERE batch_id='correct'",
                (timestamp(SECOND + timedelta(days=2)),),
            )
        elif damage in ("missing", "receipt_only"):
            if damage == "missing":
                db.execute("DELETE FROM observations WHERE batch_id='correct'")
            db.execute("DELETE FROM batches WHERE batch_id='correct'")
        elif damage == "wrong_ref":
            db.execute(
                "UPDATE batches SET reference=? WHERE batch_id='correct'", (first.reference,)
            )
        else:
            db.execute(
                "UPDATE batches SET revisions=? WHERE batch_id='correct'",
                (0 if damage == "zero" else 2,),
            )
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert bool(db.execute("PRAGMA foreign_key_check").fetchall()) == (
            damage == "receipt_only"
        )

    for cutoff in (FIRST, SECOND, SECOND + timedelta(days=3)):
        with pytest.raises(IntegrityError, match="publication receipt"):
            query.as_of(cutoff)
    with pytest.raises(IntegrityError, match="publication receipt"):
        query.replay(second.reference, as_of=SECOND)
    intact = query.replay(first.reference, as_of=SECOND)
    assert intact.metric("S1", DAY, "MA20")["value"] == "10.50000000"


@pytest.mark.parametrize("damage", ["removed", "wrong_dataset"])
def test_missing_or_misfiled_manifest_cannot_silently_move_the_head_back(tmp_path, damage):
    store = Store(tmp_path, clock=lambda: FIRST)
    query = MarketQuery(reader(tmp_path))
    first = publish_daily(store, "a", [sample_row("S1", 20)], expected=None, computed_at=FIRST)
    latest = publish_daily(
        store,
        "b",
        [sample_row("S1", 20, sequence=2, close=21)],
        expected=first.reference,
        computed_at=FIRST,
    )
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        if damage == "removed":
            db.execute("DELETE FROM snapshots WHERE reference=?", (latest.reference,))
        else:
            db.execute(
                "UPDATE snapshots SET dataset_id='other' WHERE reference=?", (latest.reference,)
            )
        db.commit()
    with pytest.raises(IntegrityError, match="missing publication manifest"):
        query.as_of(FIRST)
    assert query.replay(first.reference, as_of=FIRST).bar("S1", DAY)["strict_close"] == "20"


def test_same_time_publications_need_an_intact_commit_order(tmp_path):
    store = Store(tmp_path, clock=lambda: FIRST)
    query = MarketQuery(reader(tmp_path))
    first = publish_daily(store, "a", [sample_row("S1", 20)], expected=None, computed_at=FIRST)
    latest = publish_daily(
        store,
        "b",
        [sample_row("S1", 20, sequence=2, close=21)],
        expected=first.reference,
        computed_at=FIRST,
    )
    same = publish_daily(
        store,
        "c",
        [sample_row("S1", 20, sequence=3, close=21)],
        expected=latest.reference,
        computed_at=FIRST,
    )
    assert same.revisions == 0 and same.reference == latest.reference
    assert query.as_of(FIRST).bar("S1", DAY)["strict_close"] == "21"
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        db.execute("UPDATE snapshots SET position=100 WHERE reference=?", (first.reference,))
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with pytest.raises(IntegrityError, match="snapshot order"):
        query.as_of(FIRST)
    assert query.replay(latest.reference, as_of=FIRST).bar("S1", DAY)["strict_close"] == "21"


def test_partial_calendar_and_retrospective_cannot_expose_later_sessions(tmp_path):
    earlier = FIRST - timedelta(days=5)
    store = Store(tmp_path, clock=lambda: earlier)
    query = MarketQuery(reader(tmp_path))
    first = publish_daily(
        store,
        "early",
        [sample_row("S1", 20, received_at=earlier)],
        computed_at=earlier,
        expected=None,
    )
    store.clock = lambda: SECOND
    later = publish_daily(
        store,
        "later",
        [sample_row("S1", 20, sequence=2, close=21), sample_row("S1", 60)],
        computed_at=SECOND,
        expected=first.reference,
    )
    run = recompute(
        store,
        query.reader,
        "lookback",
        original_as_of=earlier,
        source_reference=later.reference,
        computed_at=SECOND,
        expected=None,
    )
    retro = query.retrospective(run.reference, as_of=SECOND)
    assert query.as_of(SECOND).bar("S1", DAYS[-1])["strict_close"] == "60"
    assert retro.bar("S1", DAY)["strict_close"] == "21"
    for view in (query.as_of(earlier), retro):
        with pytest.raises(LookupError, match="published"):
            view.bar("S1", DAYS[-1])
        with pytest.raises(LookupError, match="published"):
            view.metric("S1", DAYS[-1], "MA5")


def test_failed_notice_correction_keeps_prior_parse(tmp_path, monkeypatch):
    now = FIRST
    store = Store(tmp_path, clock=lambda: now)
    query = MarketQuery(reader(tmp_path))
    prior = None
    *steps, correction = notice_steps()
    for published, delivery in steps:
        now = published
        prior = store.publish(
            NOTICE, delivery.delivery_id, [delivery], expected=prior
        ).reference
    now, update = correction

    def interrupted(*args, **kwargs):
        raise OSError("directory sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(_objects, "sync_directory", interrupted)
        with pytest.raises(OSError):
            store.publish(NOTICE, "corrected", [update], expected=prior)
    assert query.notice(now).reference == prior
    assert json.loads(query.notice(now).facts[0].value)["items"] == 100
    assert store.receipt(NOTICE.dataset_id, "corrected") is None
    store.publish(NOTICE, "corrected", [update], expected=prior)
    assert json.loads(query.notice(now).facts[0].value)["items"] == 99


def test_returned_metrics_are_detached_from_the_frozen_view(case):
    result = case.corrected.metric("S1", DAY, "MA5")
    result["inputs"].clear()
    result["definition"]["parameters"]["window"] = 99
    again = case.corrected.metric("S1", DAY, "MA5")
    assert len(again["inputs"]) == again["definition"]["parameters"]["window"] == 5


@pytest.mark.parametrize("same_clock", [False, True])
@pytest.mark.parametrize("move", ["last_to_first", "whole_segment"])
def test_reordered_history_cannot_supply_a_stale_read_or_write_parent(
    tmp_path, same_clock, move
):
    now = FIRST
    store = Store(tmp_path, clock=lambda: now)
    query = MarketQuery(reader(tmp_path))
    refs = []
    size = 3 if move == "last_to_first" else 5
    for n in range(1, size + 1):
        now = FIRST if same_clock else FIRST + timedelta(minutes=n)
        changed = sample_row("S1", 20, sequence=n, close=19 + n, received_at=now)
        rows = [sample_row("S1", i) for i in range(1, 20)] if n == 1 else []
        result = publish_daily(
            store,
            str(n),
            [*rows, changed],
            expected=refs[-1] if refs else None,
            computed_at=now,
        )
        refs.append(result.reference)
    assert query.as_of(now).snapshot.reference == refs[-1]
    assert query.reader.latest(DAILY.dataset_id).reference == refs[-1]
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        if move == "last_to_first":
            # C, A, B. The two newest positions still agree that A precedes B.
            db.execute("UPDATE snapshots SET position=0 WHERE position=3")
            wrong = refs[1]
        else:
            # A, D, E, B, C. Both the starting position and last pair look legitimate.
            db.execute("UPDATE snapshots SET position=position+10 WHERE position IN (2,3)")
            wrong = refs[2]
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()

    for index, ref in enumerate(refs):
        exact = query.replay(ref, as_of=now)
        assert exact.bar("S1", DAY)["strict_close"] == str(20 + index)
        assert exact.metric("S1", DAY, "MA20")["value"] == f"{10.5 + index / 20:.8f}"
    with pytest.raises(IntegrityError, match="snapshot order"):
        query.as_of(now)
    with pytest.raises(IntegrityError, match="snapshot order"):
        query.reader.latest(DAILY.dataset_id)
    before = set(store.objects.iterdir())
    with pytest.raises(IntegrityError, match="snapshot order"):
        publish_daily(
            store,
            "other-stock",
            [sample_row("S2", 20)],
            expected=wrong,
            computed_at=now,
        )
    assert store.receipt(DAILY.dataset_id, "other-stock") is None
    assert set(store.objects.iterdir()) == before
