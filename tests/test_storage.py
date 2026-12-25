"""Synthetic identity, versioning, time and read-boundary checks."""

import json
import socket
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from itertools import permutations
from pathlib import Path

import pytest

from datax.catalog import Dataset, Delivery, timestamp
from datax.storage import Conflict, IntegrityError, SnapshotReader, StorageError, Store

PUBLISHED = datetime(2025, 3, 3, 10, tzinfo=UTC)
AVAILABLE = PUBLISHED - timedelta(hours=1)
DATASET = Dataset("sample", "item-day", 1, "units", "lab", True)
A = Delivery("source", "first", "item", "day-1", 1, "A", AVAILABLE, b"raw-A")
B = replace(A, delivery_id="second", sequence=3, value="B", raw=b"raw-B")


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path, clock=lambda: PUBLISHED)


@pytest.fixture
def reader(tmp_path):
    return SnapshotReader(
        tmp_path, authorize=lambda dataset, raw: dataset.access_scope == "lab"
    )


def test_batch_retry_reversion_and_late_redelivery(store, reader):
    one = store.publish(DATASET, "1", [A], expected=None)
    same = replace(A, delivery_id="confirmation", sequence=2)
    two = store.publish(DATASET, "2", [same], expected=one.reference)
    three = store.publish(DATASET, "3", [B], expected=two.reference)
    restored = replace(A, delivery_id="reversion", sequence=4)
    four = store.publish(DATASET, "4", [restored], expected=three.reference)
    assert [r.revisions for r in (one, two, three, four)] == [1, 0, 1, 1]
    assert one.reference == two.reference
    assert len({one.reference, three.reference, four.reference}) == 3

    # Retry lookup precedes the now-stale parent test, even after restarting.
    reopened = Store(store.root, clock=lambda: PUBLISHED)
    assert reopened.publish(DATASET, "3", [B], expected=two.reference) == three
    with pytest.raises(Conflict, match="batch ID"):
        reopened.publish(DATASET, "3", [A], expected=three.reference)
    late = reopened.publish(DATASET, "5", [A, B, same], expected=four.reference)
    assert (late.reference, late.revisions, late.quarantine) == (four.reference, 0, None)
    versions = [
        reader.read("sample", reference=r.reference, include_raw=True).facts[0]
        for r in (one, three, four)
    ]
    assert [(v.value, v.revision, v.raw) for v in versions] == [
        ("A", 1, b"raw-A"),
        ("B", 2, b"raw-B"),
        ("A", 3, b"raw-A"),
    ]
    assert versions[0].raw_digest == versions[-1].raw_digest
    assert len(list(store.objects.iterdir())) == 2
    assert not store.audit().orphans
    with closing(sqlite3.connect(store.root / "catalog.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM snapshots").fetchone() == (3,)
        assert db.execute("SELECT COUNT(revision) FROM observations").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM batches").fetchone() == (5,)


def test_content_identity_does_not_decide_normalized_fact_identity(store, reader):
    changed = replace(B, raw=A.raw)
    first = store.publish(DATASET, "1", [A, A, changed], expected=None)
    assert first.revisions == 2
    assert reader.latest("sample").facts[0].value == "B"
    assert len(list(store.objects.iterdir())) == 1
    confirmation = replace(B, delivery_id="new", sequence=5, raw=b"other")
    same = store.publish(DATASET, "2", [confirmation], expected=first.reference)
    assert (same.reference, same.revisions) == (first.reference, 0)
    assert len(list(store.objects.iterdir())) == 2


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (replace(A, raw=b"changed bytes"), "delivery_conflict"),
        (replace(A, value="changed fact"), "delivery_conflict"),
        (replace(B, sequence=None), "untrusted_sequence"),
        (replace(B, sequence=5), "sequence_conflict"),
        (B, "out_of_order"),
    ],
)
def test_quarantine_is_durable_and_cannot_advance_a_partial_batch(
    store, reader, candidate, reason
):
    first = store.publish(DATASET, "1", [A], expected=None)
    confirmed = replace(A, delivery_id="confirmation", sequence=5)
    store.publish(DATASET, "2", [confirmed], expected=first.reference)
    other = replace(A, delivery_id="other", entity_id="other")
    receipt = store.publish(DATASET, "3", [other, candidate], expected=first.reference)
    assert (receipt.reference, receipt.revisions, receipt.quarantine) == (None, 0, reason)
    assert Store(store.root, clock=lambda: PUBLISHED).receipt("sample", "3") == receipt
    assert store.publish(DATASET, "3", [other, candidate], expected=None) == receipt
    assert reader.latest("sample").reference == first.reference
    with pytest.raises(ValueError):
        reader.read("sample", reference=receipt.reference)
    assert not store.audit().orphans
    accepted = store.publish(DATASET, "4", [other], expected=first.reference)
    assert accepted.revisions == 1
    assert len(reader.latest("sample").facts) == 2


def test_duplicate_with_changed_contents_in_one_batch_and_no_trusted_order(store, reader):
    receipt = store.publish(DATASET, "1", [A, replace(A, value="conflict")], expected=None)
    assert receipt.quarantine == "delivery_conflict"
    unknown = store.publish(DATASET, "2", [replace(B, sequence=None)], expected=None)
    assert unknown.quarantine == "untrusted_sequence"
    with pytest.raises(LookupError):
        reader.latest("sample")
    # Correcting the order needs its own delivery identity.
    assert store.publish(DATASET, "3", [B], expected=None).quarantine == "delivery_conflict"
    assert store.publish(DATASET, "4", [A], expected=None).quarantine == "delivery_conflict"


@pytest.mark.parametrize("conflict", ["delivery_conflict", "sequence_conflict"])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("prior", [True, False])
def test_unresolved_conflicting_pairs_cannot_promote_either_side(
    store, reader, conflict, reverse, prior
):
    parent = None
    if prior:
        old = replace(A, delivery_id="base", value="old", sequence=0)
        parent = store.publish(DATASET, "base", [old], expected=None).reference
    other = (
        replace(B, delivery_id=A.delivery_id)
        if conflict == "delivery_conflict"
        else replace(B, sequence=A.sequence)
    )
    pair = [other, A] if reverse else [A, other]
    assert store.publish(DATASET, "1", pair, expected=parent).quarantine == conflict
    for index, item in enumerate(pair, start=2):
        retry = store.publish(DATASET, str(index), [item], expected=parent)
        assert retry.quarantine == conflict
        assert retry.reference is None
    if prior:
        assert reader.latest("sample").reference == parent
    else:
        with pytest.raises(LookupError):
            reader.latest("sample")
    fresh = replace(A, delivery_id="fresh", sequence=5)
    assert store.publish(DATASET, "4", [fresh], expected=parent).revisions == 1


def test_prior_accepted_delivery_remains_idempotent_after_conflicting_attempt(store):
    first = store.publish(DATASET, "1", [A], expected=None)
    disputed = replace(A, value="forged")
    assert store.publish(DATASET, "2", [disputed], expected=first.reference).quarantine
    retry = store.publish(DATASET, "3", [A], expected=first.reference)
    assert (retry.reference, retry.revisions, retry.quarantine) == (first.reference, 0, None)


def test_identity_scope_and_snapshot_chain(store, reader):
    batch = [
        A,
        replace(A, source="other"),
        replace(A, entity_id="other", delivery_id="new-entity"),
        replace(A, key="day-2", delivery_id="new-key"),
    ]
    first = store.publish(DATASET, "1", batch, expected=None)
    second = store.publish(DATASET, "2", [B], expected=first.reference)
    another = replace(DATASET, dataset_id="another")
    separate = store.publish(another, "1", [A], expected=None)
    assert separate.reference != first.reference
    assert len(list(store.objects.iterdir())) == 2
    snap = reader.read("sample", reference=second.reference)
    assert snap.previous == first.reference
    assert sorted(f.revision for f in snap.facts) == [1, 1, 1, 2]
    with pytest.raises(LookupError):
        reader.read("another", reference=first.reference)


def test_definition_changes_require_new_version_and_complete_replacement(store, reader):
    extra = replace(A, key="day-2", delivery_id="extra")
    first = store.publish(DATASET, "1", [A, extra], expected=None)
    for invalid in (replace(DATASET, unit="other"), replace(DATASET, version=2, grain="week")):
        with pytest.raises(Conflict):
            store.publish(invalid, "2", [B], expected=first.reference)
    updated = replace(DATASET, version=2, unit="new unit")
    with pytest.raises(Conflict, match="complete"):
        store.publish(updated, "2", [B], expected=first.reference)
    second = store.publish(
        updated,
        "2",
        [B, replace(extra, delivery_id="extra-v2", sequence=2)],
        expected=first.reference,
    )
    assert second.revisions == 2
    assert reader.read("sample", reference=first.reference).definition == DATASET
    assert reader.latest("sample").definition == updated
    with pytest.raises(Conflict, match="backwards"):
        store.publish(DATASET, "3", [A], expected=second.reference)


def test_exact_cutoff_is_not_source_availability_or_latest(store, reader):
    first = store.publish(DATASET, "1", [A], expected=None)
    store.clock = lambda: PUBLISHED + timedelta(hours=2)
    second = store.publish(DATASET, "2", [B], expected=first.reference)
    equivalent = PUBLISHED.astimezone(timezone(timedelta(hours=8)))
    snapshot = reader.read("sample", reference=first.reference, as_of=equivalent)
    assert snapshot.published_at == PUBLISHED
    assert snapshot.facts[0].available_at == AVAILABLE
    with pytest.raises(ValueError, match="cutoff"):
        reader.read("sample", reference=second.reference, as_of=PUBLISHED)
    with pytest.raises(ValueError, match="cutoff"):
        reader.read("sample", reference=first.reference, as_of=AVAILABLE)
    with pytest.raises(ValueError, match="timezone"):
        reader.read("sample", reference=first.reference, as_of=PUBLISHED.replace(tzinfo=None))
    with pytest.raises(LookupError):
        reader.read("sample", reference="unknown")


def test_future_clock_reversal_and_invalid_metadata_are_rejected(store, reader):
    with pytest.raises(ValueError):
        replace(A, available_at=AVAILABLE.replace(tzinfo=None))
    with pytest.raises(ValueError):
        replace(A, sequence=True)
    with pytest.raises(ValueError):
        replace(DATASET, version=0)
    with pytest.raises(ValueError):
        store.publish(DATASET, "invalid", [], expected=None)
    with pytest.raises(ValueError, match="available"):
        bad = replace(A, available_at=PUBLISHED + timedelta(microseconds=1))
        store.publish(DATASET, "1", [bad], expected=None)
    assert store.receipt("sample", "1") is None
    first = store.publish(DATASET, "1", [A], expected=None)
    store.clock = lambda: PUBLISHED - timedelta(seconds=1)
    with pytest.raises(ValueError, match="backwards"):
        store.publish(DATASET, "2", [B], expected=first.reference)
    assert reader.latest("sample").reference == first.reference


def test_current_permissions_and_no_unauthorized_archive(store):
    with pytest.raises(PermissionError):
        store.publish(replace(DATASET, archive_allowed=False), "1", [A], expected=None)
    assert not list(store.objects.iterdir())
    first = store.publish(DATASET, "1", [A], expected=None)
    scopes = {("lab", True), ("lab", False)}
    reader = SnapshotReader(
        store.root, authorize=lambda dataset, raw: (dataset.access_scope, raw) in scopes
    )
    assert (
        reader.read("sample", reference=first.reference, include_raw=True).facts[0].raw == A.raw
    )
    scopes.remove(("lab", True))
    assert reader.latest("sample").facts[0].raw is None
    with pytest.raises(PermissionError):
        reader.read("sample", reference=first.reference, include_raw=True)
    scopes.clear()
    with pytest.raises(PermissionError):
        reader.latest("sample")


def test_reader_has_no_create_repair_or_network_path(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("network access")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    root = tmp_path / "a ?#%"
    reader = SnapshotReader(root, authorize=lambda *_: True)
    with pytest.raises(StorageError):
        reader.latest("sample")
    assert not root.exists()
    writer = Store(root, clock=lambda: PUBLISHED)
    writer.publish(DATASET, "1", [A], expected=None)
    files = {p: p.stat().st_mode for p in [root, *root.rglob("*")]}
    try:
        for p in files:
            p.chmod(0o500 if p.is_dir() else 0o400)
        before = {p: p.stat().st_mtime_ns for p in files}
        assert reader.latest("sample").facts[0].value == "A"
        with pytest.raises(LookupError):
            reader.latest("missing")
        assert {p: p.stat().st_mtime_ns for p in [root, *root.rglob("*")]} == before
    finally:
        for p, mode in files.items():
            p.chmod(mode)


@pytest.mark.parametrize("extended", ["dataset", "delivery"])
def test_extension_fields_are_rejected_before_any_write(store, reader, extended):
    @dataclass(frozen=True)
    class ExtraDataset(Dataset):
        label: str = "synthetic"

    @dataclass(frozen=True)
    class ExtraDelivery(Delivery):
        trace: str = "synthetic"

    first = store.publish(DATASET, "first", [A], expected=None)
    second = store.publish(DATASET, "second", [B], expected=first.reference)
    old = reader.read("sample", reference=first.reference, include_raw=True)
    head = reader.latest("sample", include_raw=True)
    dataset = DATASET
    third = replace(A, delivery_id="third", sequence=4, value="C", raw=b"raw-C")
    if extended == "dataset":
        dataset = ExtraDataset(**asdict(replace(DATASET, version=2)))
    else:
        third = ExtraDelivery(**asdict(third))

    def files():
        return {p: p.read_bytes() for p in store.root.rglob("*") if p.is_file()}

    before = files()
    extra = replace(A, delivery_id="extra", entity_id="extra", raw=b"extra")
    with pytest.raises(TypeError):
        store.publish(dataset, "third", [extra, third], expected=second.reference)
    assert files() == before
    assert store.receipt("sample", "third") is None
    assert store.receipt("sample", "second") == second
    assert reader.read("sample", reference=first.reference, include_raw=True) == old
    assert reader.latest("sample", include_raw=True) == head


def test_nonstandard_datetime_cannot_persist_unreadable_timestamp(store):
    class Nonstandard(datetime):
        def isoformat(self, *args, **kwargs):
            return "invalid"

    special = Nonstandard(2025, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="datetime"):
        replace(A, available_at=special)
    store.clock = lambda: special
    with pytest.raises(ValueError, match="datetime"):
        store.publish(DATASET, "first", [A], expected=None)
    assert store.receipt("sample", "first") is None


def test_parent_check_requires_plain_reference(store, reader):
    class Nonstandard(str):
        def __ne__(self, other):
            return False

    first = store.publish(DATASET, "first", [A], expected=None)
    with pytest.raises(ValueError):
        store.publish(DATASET, "second", [B], expected=Nonstandard("stale"))
    assert store.receipt("sample", "second") is None
    assert reader.latest("sample").reference == first.reference


def test_relative_store_and_reader_stay_bound_to_original_directory(tmp_path, monkeypatch):
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    monkeypatch.chdir(left)
    writer = Store(Path("data"), clock=lambda: PUBLISHED)
    reader = SnapshotReader(Path("data"), authorize=lambda *_: True)
    first = writer.publish(DATASET, "same", [A], expected=None)
    monkeypatch.chdir(right)
    other = Store(Path("data"), clock=lambda: PUBLISHED)
    other_reader = SnapshotReader(Path("data"), authorize=lambda *_: True)
    other_first = other.publish(DATASET, "same", [B], expected=None)
    assert reader.latest("sample").reference == first.reference
    assert writer.receipt("sample", "same") == first
    assert (
        reader.read("sample", reference=first.reference, include_raw=True).facts[0].raw == A.raw
    )
    writer.publish(DATASET, "next", [B], expected=first.reference)
    assert reader.latest("sample").batch_id == "next"
    assert other.receipt("sample", "next") is None
    assert other_reader.latest("sample").reference == other_first.reference


def test_confirmed_order_prevents_backdating_even_without_a_new_snapshot(store, reader):
    first = store.publish(DATASET, "first", [A], expected=None)
    later = PUBLISHED + timedelta(hours=2)
    store.clock = lambda: later
    same = replace(A, delivery_id="same", sequence=2, available_at=later)
    confirmed = store.publish(DATASET, "confirm", [same], expected=first.reference)
    assert confirmed.revisions == 0 and confirmed.reference == first.reference
    reversed_clock = Store(store.root, clock=lambda: PUBLISHED + timedelta(hours=1))
    with pytest.raises(ValueError, match="backwards"):
        reversed_clock.publish(DATASET, "next", [B], expected=first.reference)
    assert reader.latest("sample").reference == first.reference
    assert store.receipt("sample", "next") is None
    other = replace(DATASET, dataset_id="other")
    assert reversed_clock.publish(other, "next", [B], expected=None).revisions == 1
    assert store.publish(DATASET, "next", [B], expected=first.reference).revisions == 1


def test_a_chain_with_a_backdated_publication_cannot_supply_the_head(store, reader):
    first = store.publish(DATASET, "first", [A], expected=None)
    second = store.publish(DATASET, "second", [B], expected=first.reference)
    # Simulate two individually well-formed publications with conflicting clock order.
    earlier = PUBLISHED - timedelta(minutes=1)
    with closing(sqlite3.connect(store.root / "catalog.sqlite3")) as db:
        raw = db.execute(
            "SELECT manifest FROM snapshots WHERE reference=?", (second.reference,)
        ).fetchone()[0]
        body = json.loads(raw)
        body["published_at"] = timestamp(earlier)
        manifest = json.dumps(body, sort_keys=True, separators=(",", ":"))
        reference = sha256(manifest.encode()).hexdigest()
        db.execute(
            "UPDATE snapshots SET reference=?,manifest=? WHERE reference=?",
            (reference, manifest, second.reference),
        )
        db.execute(
            "UPDATE batches SET reference=?,recorded_at=? WHERE reference=?",
            (reference, timestamp(earlier), second.reference),
        )
        db.commit()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert reader.read("sample", reference=reference).published_at == earlier
    with pytest.raises(IntegrityError, match="publication time"):
        reader.as_of("sample", PUBLISHED)
    with pytest.raises(IntegrityError, match="publication time"):
        reader.latest("sample")


@pytest.mark.parametrize("same_clock", [True, False])
@pytest.mark.parametrize("confirmation", [True, False])
def test_only_one_of_24_orders_can_be_read_or_extended(store, reader, same_clock, confirmation):
    now = PUBLISHED
    store.clock = lambda: now
    refs = {}
    parent = None
    for n, label in enumerate("ABCD", 1):
        now = PUBLISHED if same_clock else PUBLISHED + timedelta(minutes=n)
        item = replace(A, delivery_id=label, sequence=n, value=label, raw=label.encode())
        parent = store.publish(DATASET, label, [item], expected=parent).reference
        refs[label] = parent
    if confirmation:
        confirmed = replace(item, delivery_id="same", sequence=5)
        receipt = store.publish(DATASET, "confirmation", [confirmed], expected=parent)
        assert receipt.revisions == 0 and receipt.reference == refs["D"]

    def set_positions(order):
        with closing(sqlite3.connect(store.root / "catalog.sqlite3")) as db:
            db.execute("UPDATE snapshots SET position=-position")
            db.executemany(
                "UPDATE snapshots SET position=? WHERE reference=?",
                [(i, refs[key]) for i, key in enumerate(order, 1)],
            )
            db.commit()

    other = replace(A, delivery_id="other", entity_id="other")
    for order in permutations("ABCD"):
        if order == tuple("ABCD"):
            continue
        set_positions(order)
        with pytest.raises(IntegrityError, match="snapshot order"):
            reader.as_of("sample", now)
        with pytest.raises(IntegrityError, match="snapshot order"):
            reader.latest("sample")
        with pytest.raises(IntegrityError, match="snapshot order"):
            store.publish(DATASET, "attempt", [other], expected=refs[order[-1]])
        assert store.receipt("sample", "attempt") is None
        exact = reader.read("sample", reference=refs["D"], as_of=now)
        assert exact.facts[0].value == "D"

    set_positions("ABCD")
    assert (
        reader.as_of("sample", now).reference == reader.latest("sample").reference == refs["D"]
    )
    assert store.publish(DATASET, "attempt", [other], expected=refs["D"]).revisions == 1
