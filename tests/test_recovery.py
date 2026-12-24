"""Crash real child processes and exercise real SQLite transactions in disposable stores."""

import multiprocessing
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from threading import Barrier, Event

import pytest

from datax import _objects
from datax.catalog import Dataset, Delivery
from datax.storage import (
    CommitUnknown,
    Conflict,
    IntegrityError,
    SnapshotReader,
    StorageError,
    Store,
)

NOW = datetime(2025, 1, 1, tzinfo=UTC)
DATASET = Dataset("test", "item", 1, "units", "test-only", True)
OLD = [
    Delivery("source", f"old-{i}", str(i), "k", 1, f"a{i}", NOW, f"old-{i}".encode())
    for i in range(2)
]
NEW = [
    Delivery("source", f"new-{i}", str(i), "k", 2, f"b{i}", NOW, f"new-{i}".encode())
    for i in range(2)
]


def _writer(root):
    return Store(root, clock=lambda: NOW)


def _reader(root):
    return SnapshotReader(
        root, authorize=lambda dataset, raw: dataset.access_scope == "test-only"
    )


def _crash(root, parent, stage):
    store = _writer(root)
    if stage == "partial_file":
        create = _objects.NamedTemporaryFile

        def interrupted_file(**kwargs):
            temp = create(**kwargs)
            write = temp.write

            def partial_write(raw):
                write(raw[:2])
                temp.flush()
                os.fsync(temp.fileno())
                os._exit(73)

            temp.write = partial_write
            return temp

        _objects.NamedTemporaryFile = interrupted_file
    else:

        class Interrupted(sqlite3.Connection):
            def commit(self):
                if stage == "lost_receipt":
                    super().commit()
                os._exit(73)

        sqlite3.connect = partial(sqlite3.connect, factory=Interrupted)
    store.publish(DATASET, "next", NEW, expected=parent)


def _run_child(target, *args):
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    try:
        process.join(timeout=15)
        return process.exitcode
    finally:
        if process.is_alive():
            process.terminate()
            process.join()
        process.close()


def _probe_write_lock(root):
    with closing(sqlite3.connect(root / "catalog.sqlite3", timeout=0.05)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise SystemExit(75) from None
            raise


@pytest.mark.parametrize("stage", ["partial_file", "before_commit", "lost_receipt"])
def test_process_death_recovery(tmp_path, stage):
    first = _writer(tmp_path).publish(DATASET, "first", OLD, expected=None)
    assert _run_child(_crash, tmp_path, first.reference, stage) == 73

    store = _writer(tmp_path)
    reader = _reader(tmp_path)
    recovered = store.receipt("test", "next")
    audit = store.audit()
    assert not audit.corrupt and not audit.missing
    assert reader.read("test", reference=first.reference).batch_id == "first"
    if stage == "lost_receipt":
        assert not audit.orphans
        assert reader.latest("test").reference == recovered.reference
    else:
        assert recovered is None
        assert reader.latest("test").reference == first.reference
        if stage == "partial_file":
            assert len(audit.orphans) == 1 and audit.orphans[0].startswith(".stage-")
            assert (store.objects / audit.orphans[0]).read_bytes() == NEW[0].raw[:2]
        else:
            assert set(audit.orphans) == {_objects.digest(item.raw) for item in NEW}
        for name in audit.orphans:
            with pytest.raises(LookupError):
                reader.read("test", reference=name)

    retried = store.publish(DATASET, "next", NEW, expected=first.reference)
    if recovered:
        assert retried == recovered
    latest = reader.latest("test", include_raw=True)
    assert latest.reference == retried.reference
    assert [(f.revision, f.raw) for f in latest.facts] == [(2, item.raw) for item in NEW]
    if stage != "partial_file":
        assert not store.audit().orphans


def test_deferred_foreign_key_fails_at_commit_and_releases_transaction(tmp_path):
    store = _writer(tmp_path)
    first = store.publish(DATASET, "first", OLD, expected=None)
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE probe (
                ref TEXT REFERENCES snapshots(reference) DEFERRABLE INITIALLY DEFERRED);
            CREATE TRIGGER fail_commit AFTER INSERT ON observations
            WHEN NEW.batch_id = 'reject' BEGIN
                INSERT INTO probe VALUES ('missing');
            END;
        """)
    with pytest.raises(StorageError, match="commit rejected") as error:
        store.publish(DATASET, "reject", NEW, expected=first.reference)
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert store.receipt("test", "reject") is None
    assert _reader(tmp_path).latest("test").reference == first.reference
    assert set(store.audit().orphans) == {_objects.digest(item.raw) for item in NEW}
    assert store.publish(DATASET, "retry", NEW, expected=first.reference).revisions == 2
    assert not store.audit().orphans


def test_lost_commit_ack_is_typed_and_repeatable(tmp_path, monkeypatch):
    store = _writer(tmp_path)

    class LostAck(sqlite3.Connection):
        def commit(self):
            super().commit()
            raise sqlite3.OperationalError("lost commit acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=LostAck))
        with pytest.raises(CommitUnknown):
            store.publish(DATASET, "first", OLD, expected=None)
    recovered = _writer(tmp_path).receipt("test", "first")
    assert store.publish(DATASET, "first", OLD, expected=None) == recovered
    assert _reader(tmp_path).latest("test").reference == recovered.reference


def test_readers_see_only_complete_commits(tmp_path, monkeypatch):
    root = tmp_path / "data"
    store = _writer(root)
    alias = tmp_path / "DATA"
    if not alias.exists() or not alias.samefile(root):
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
    reader = _reader(alias)
    first = store.publish(DATASET, "first", OLD, expected=None)
    before = reader.latest("test", include_raw=True)
    entered, proceed = Event(), Event()

    class Paused(sqlite3.Connection):
        def commit(self):
            entered.set()
            assert proceed.wait(10)
            super().commit()

    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Paused))
    with ThreadPoolExecutor(max_workers=4) as pool:
        update = pool.submit(store.publish, DATASET, "next", NEW, expected=first.reference)
        try:
            assert entered.wait(10)
            reads = [pool.submit(reader.latest, "test", include_raw=True) for _ in range(3)]
            assert all(read.result(timeout=10) == before for read in reads)
            assert store.receipt("test", "next") is None
            # Opening and closing an unmanaged descriptor here would drop the writer lock.
            assert _run_child(_probe_write_lock, root) == 75
        finally:
            proceed.set()
        committed = update.result(timeout=10)
    assert _run_child(_probe_write_lock, root) == 0
    after = reader.latest("test", include_raw=True)
    assert after.reference == committed.reference
    assert [f.raw for f in after.facts] == [item.raw for item in NEW]


def test_reader_never_combines_two_manifests_when_writer_commits_mid_read(
    tmp_path, monkeypatch
):
    store = _writer(tmp_path)
    reader = _reader(tmp_path)
    first = store.publish(DATASET, "first", OLD, expected=None)
    before = reader.latest("test", include_raw=True)
    verify = _objects.verified

    def publish_during_read(directory, name):
        monkeypatch.setattr(_objects, "verified", verify)
        store.publish(DATASET, "next", NEW, expected=first.reference)
        return verify(directory, name)

    monkeypatch.setattr(_objects, "verified", publish_during_read)
    assert reader.latest("test", include_raw=True) == before
    assert reader.latest("test").batch_id == "next"


def test_two_independent_writers_cannot_both_advance(tmp_path):
    first = _writer(tmp_path).publish(DATASET, "first", OLD, expected=None)
    barrier = Barrier(2)

    def compete(batch):
        store = _writer(tmp_path)
        deliveries = [replace(d, value=batch) for d in NEW]
        barrier.wait(timeout=10)
        try:
            return store.publish(DATASET, batch, deliveries, expected=first.reference)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, ("left", "right")))
    assert results.count(None) == 1
    winner = next(result for result in results if result)
    current = _reader(tmp_path).latest("test")
    assert current.previous == first.reference and current.reference == winner.reference
    assert [fact.value for fact in current.facts] == [winner.batch_id] * 2
    assert not _writer(tmp_path).audit().orphans


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_no_repair_or_partial_result_for_damaged_publications(tmp_path, damage):
    store = _writer(tmp_path)
    reader = _reader(tmp_path)
    first = store.publish(DATASET, "first", OLD, expected=None)
    second = store.publish(DATASET, "second", NEW, expected=first.reference)
    name = _objects.digest(NEW[-1].raw)
    target = store.objects / name
    if damage == "missing":
        target.unlink()
        assert store.audit().missing == (name,)
    else:
        target.write_bytes(b"damaged")
        assert store.audit().corrupt == (name,)
    with pytest.raises(IntegrityError, match=damage):
        reader.read("test", reference=second.reference)
    with pytest.raises(IntegrityError, match=damage):
        reader.latest("test")
    assert reader.read("test", reference=first.reference).batch_id == "first"
    next_item = replace(NEW[0], delivery_id="fresh", value="C", sequence=3)
    for delivered in ([next_item], NEW):
        with pytest.raises(IntegrityError, match=damage):
            store.publish(DATASET, "failed", delivered, expected=second.reference)
    assert store.receipt("test", "failed") is None


def test_manifest_integrity_and_missing_catalog_fail_closed(tmp_path):
    store = _writer(tmp_path)
    first = store.publish(DATASET, "first", OLD, expected=None)
    catalog = tmp_path / "catalog.sqlite3"
    with closing(sqlite3.connect(catalog)) as db:
        db.execute("UPDATE snapshots SET manifest = '{}'")
        db.commit()
    with pytest.raises(IntegrityError, match="manifest"):
        _reader(tmp_path).read("test", reference=first.reference)
    with pytest.raises(IntegrityError, match="manifest"):
        store.publish(DATASET, "next", NEW, expected=first.reference)
    catalog.rename(tmp_path / "moved.sqlite3")
    with pytest.raises(StorageError):
        store.publish(DATASET, "next", NEW, expected=first.reference)
    with pytest.raises(StorageError, match="catalog missing"):
        _writer(tmp_path)
    assert not catalog.exists()


@pytest.mark.parametrize("damage", ["truncated", "other_database", "missing_table"])
def test_never_reinitialize_an_unrecognized_or_incomplete_catalog(tmp_path, damage):
    store = _writer(tmp_path)
    store.publish(DATASET, "first", OLD, expected=None)
    catalog = tmp_path / "catalog.sqlite3"
    if damage == "truncated":
        catalog.write_bytes(b"")
    elif damage == "other_database":
        catalog.rename(tmp_path / "saved.sqlite3")
        with closing(sqlite3.connect(catalog)) as db:
            db.execute("CREATE TABLE unrelated (n INTEGER)")
    else:
        with closing(sqlite3.connect(catalog)) as db:
            db.execute("DROP TABLE snapshots")
    original = catalog.read_bytes()
    with pytest.raises(StorageError):
        _writer(tmp_path)
    with pytest.raises(StorageError):
        store.publish(DATASET, "second", NEW, expected=None)
    assert catalog.read_bytes() == original


def test_unpublished_first_batch_leaves_recoverable_archive(tmp_path, monkeypatch):
    store = _writer(tmp_path)
    with monkeypatch.context() as patch:

        def interrupted(_directory):
            raise OSError("simulated directory sync failure")

        patch.setattr(_objects, "sync_directory", interrupted)
        with pytest.raises(OSError, match="sync failure"):
            store.publish(DATASET, "first", OLD, expected=None)
    reopened = _writer(tmp_path)
    assert reopened.receipt("test", "first") is None
    assert len(reopened.audit().orphans) == 2
    with pytest.raises(LookupError):
        _reader(tmp_path).latest("test")
    assert reopened.publish(DATASET, "first", OLD, expected=None).revisions == 2
    assert not reopened.audit().orphans


def test_handles_closed_after_write_failure_read_failure_and_success(tmp_path, monkeypatch):
    open_handles = set()

    class Tracked(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            open_handles.add(self)

        def close(self):
            super().close()
            open_handles.remove(self)

    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Tracked))
    store = _writer(tmp_path)
    with monkeypatch.context() as patch:

        def no_space(_fd):
            raise OSError("disk full")

        patch.setattr(_objects.os, "fsync", no_space)
        with pytest.raises(OSError, match="disk full"):
            store.publish(DATASET, "first", OLD, expected=None)
    assert not open_handles and not list(store.objects.iterdir())
    reader = _reader(tmp_path)
    with pytest.raises(LookupError):
        reader.latest("test")
    assert not open_handles
    store.publish(DATASET, "first", OLD, expected=None)
    assert reader.latest("test").batch_id == "first"
    assert not open_handles


def _file_state(root):
    result = {}
    for p in [root, *root.rglob("*")]:
        data = p.readlink() if p.is_symlink() else p.read_bytes() if p.is_file() else None
        result[p] = (p.lstat().st_mtime_ns, data)
    return result


@pytest.mark.parametrize("ours", [True, False])
def test_wal_rejected_without_creating_sidecars_or_changing_files(tmp_path, ours):
    if ours:
        writer = _writer(tmp_path)
        first = writer.publish(DATASET, "first", OLD, expected=None)
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        if not ours:
            db.execute("CREATE TABLE unrelated (n INTEGER)")
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)

    before = _file_state(tmp_path)
    assert not any(p.name.endswith(("-wal", "-shm")) for p in before)
    denied = SnapshotReader(tmp_path, authorize=lambda *_: False)
    with pytest.raises(StorageError, match="WAL"):
        denied.latest("test")
    assert _file_state(tmp_path) == before
    with pytest.raises(StorageError, match="WAL"):
        _writer(tmp_path)
    assert _file_state(tmp_path) == before
    if ours:
        with pytest.raises(StorageError, match="WAL"):
            writer.publish(DATASET, "next", NEW, expected=first.reference)
        assert _file_state(tmp_path) == before


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
@pytest.mark.parametrize("kind", ["empty", "invalid", "dangling", "sqlite"])
def test_rollback_header_with_wal_sidecar_never_opens_catalog(tmp_path, suffix, kind):
    writer = _writer(tmp_path)
    first = writer.publish(DATASET, "first", OLD, expected=None)
    reader = _reader(tmp_path)
    assert (tmp_path / "catalog.sqlite3").read_bytes()[18:20] == b"\x01\x01"
    residue = tmp_path / ("catalog.sqlite3" + suffix)
    if kind == "sqlite":
        with closing(sqlite3.connect(tmp_path / "sample")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE sample (n INTEGER)")
            residue.write_bytes((tmp_path / ("sample" + suffix)).read_bytes())
    elif kind == "dangling":
        residue.symlink_to(tmp_path / "missing")
    else:
        residue.write_bytes(b"" if kind == "empty" else b"invalid")

    before = _file_state(tmp_path)
    for operation in (
        lambda: reader.latest("test"),
        lambda: reader.read("test", reference=first.reference),
        lambda: writer.receipt("test", "first"),
        writer.audit,
        lambda: _writer(tmp_path),
        lambda: writer.publish(DATASET, "next", NEW, expected=first.reference),
    ):
        with pytest.raises(StorageError, match="WAL"):
            operation()
        assert _file_state(tmp_path) == before


@pytest.mark.parametrize("changed", [True, False])
def test_missing_observation_rejects_audit_and_publication(tmp_path, changed):
    writer = _writer(tmp_path)
    first = writer.publish(DATASET, "first", OLD, expected=None)
    second = [
        replace(new, sequence=4, value=new.value if changed else old.value)
        for old, new in zip(OLD, NEW, strict=True)
    ]
    receipt = writer.publish(DATASET, "second", second, expected=first.reference)
    assert receipt.revisions == (2 if changed else 0)
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        db.execute("DELETE FROM observations WHERE batch_id = 'second' AND entity_id = '0'")
        db.commit()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    stale = replace(NEW[0], sequence=3, delivery_id="stale", value="wrong", raw=b"stale")
    before = set(writer.objects.iterdir())
    with pytest.raises(StorageError, match="observations"):
        _writer(tmp_path)
    with pytest.raises(StorageError, match="observations"):
        writer.audit()
    with pytest.raises(StorageError, match="observations"):
        writer.publish(DATASET, "stale", [stale], expected=receipt.reference)
    assert set(writer.objects.iterdir()) == before


def test_previous_catalog_format_is_not_silently_reinitialized(tmp_path):
    store = _writer(tmp_path)
    store.publish(DATASET, "first", OLD, expected=None)
    catalog = tmp_path / "catalog.sqlite3"
    with closing(sqlite3.connect(catalog)) as db:
        db.execute("PRAGMA application_id = 0x44545831")
    before = catalog.read_bytes()
    with pytest.raises(StorageError, match="DTX1"):
        _writer(tmp_path)
    with pytest.raises(StorageError, match="DTX1"):
        _reader(tmp_path).latest("test")
    assert catalog.read_bytes() == before


@pytest.mark.parametrize("link", ["symbolic", "hard"])
def test_catalog_cannot_be_shared_by_two_object_roots(tmp_path, link):
    left = tmp_path / "left"
    right = tmp_path / "right"
    right.mkdir()
    first = _writer(left).publish(DATASET, "first", OLD, expected=None)
    original = left / "catalog.sqlite3"
    before = original.read_bytes()
    alias = right / "catalog.sqlite3"
    if link == "symbolic":
        alias.symlink_to(original)
    else:
        alias.hardlink_to(original)
    with pytest.raises(StorageError, match="regular"):
        _writer(right)
    with pytest.raises(StorageError, match="regular"):
        _reader(right).latest("test")
    assert not (right / "objects").exists()
    assert original.read_bytes() == before
    alias.unlink()
    assert _reader(left).latest("test").reference == first.reference


@pytest.mark.parametrize("existing", [False, True])
def test_object_directory_link_cannot_cross_catalog_boundaries(tmp_path, existing):
    left = _writer(tmp_path / "left")
    initial = left.publish(DATASET, "first", OLD, expected=None)
    left.publish(DATASET, "next", NEW, expected=initial.reference)
    right = tmp_path / "right"
    right.mkdir()
    reader = _reader(right)
    if existing:
        writer = _writer(right)
        first = writer.publish(DATASET, "first", OLD, expected=None)
        writer.objects.rename(right / "original")
    (right / "objects").symlink_to(left.objects, target_is_directory=True)
    before = _file_state(tmp_path)
    with pytest.raises(StorageError, match="objects"):
        _writer(right)
    with pytest.raises(StorageError, match="objects"):
        reader.latest("test", include_raw=True)
    if existing:
        with pytest.raises(StorageError, match="objects"):
            reader.read("test", reference=first.reference, include_raw=True)
        with pytest.raises(StorageError, match="objects"):
            writer.audit()
        with pytest.raises(StorageError, match="objects"):
            novel = replace(NEW[0], raw=b"only-for-right")
            writer.publish(DATASET, "next", [novel], expected=first.reference)
    assert _file_state(tmp_path) == before
    assert not left.audit().orphans
