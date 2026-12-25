"""Local, single-writer publication. Readers never initialize a store or repair files."""

import json
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock

from . import _objects
from ._objects import IntegrityError, digest
from .catalog import Dataset, Delivery, Fact, Receipt, Snapshot, require_ids, timestamp


class StorageError(Exception):
    """Storage or catalog I/O failed."""


class CommitUnknown(StorageError):
    """Check the original batch receipt before retrying the same request."""


class Conflict(Exception):
    """A stale parent, incompatible definition or reused batch ID requires review."""


class _Quarantine(Exception):
    """An unresolved delivery prevents publishing the whole batch."""


@dataclass(frozen=True)
class Projection:
    """A trusted, deterministic write-time calculation over the exact merged facts."""

    version: str
    computed_at: datetime
    build: Callable[[tuple[Fact, ...]], str]


_APPLICATION_ID = 0x44545832  # DTX2
_active: Counter[tuple[int, int]] = Counter()
_header_lock = Lock()
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS definitions (
        dataset_id TEXT, version INTEGER, body TEXT NOT NULL,
        PRIMARY KEY (dataset_id, version))""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        position INTEGER PRIMARY KEY, dataset_id TEXT NOT NULL,
        reference TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS head ON snapshots(dataset_id, position)",
    """CREATE TABLE IF NOT EXISTS batches (
        dataset_id TEXT, batch_id TEXT, version INTEGER, request TEXT NOT NULL,
        reference TEXT REFERENCES snapshots(reference), revisions INTEGER NOT NULL,
        quarantine TEXT, recorded_at TEXT NOT NULL, observation_count INTEGER NOT NULL,
        PRIMARY KEY (dataset_id, batch_id),
        FOREIGN KEY (dataset_id, version) REFERENCES definitions(dataset_id, version))""",
    """CREATE TABLE IF NOT EXISTS observations (
        id INTEGER PRIMARY KEY, dataset_id TEXT, batch_id TEXT,
        source TEXT, delivery_id TEXT, entity_id TEXT, fact_key TEXT, sequence INTEGER,
        raw_digest TEXT, payload TEXT NOT NULL, revision INTEGER,
        FOREIGN KEY (dataset_id, batch_id) REFERENCES batches(dataset_id, batch_id))""",
    """CREATE INDEX IF NOT EXISTS identity
        ON observations(dataset_id, source, delivery_id)""",
    """CREATE INDEX IF NOT EXISTS ordering
        ON observations(dataset_id, source, entity_id, fact_key, sequence)""",
    "CREATE INDEX IF NOT EXISTS objects ON observations(raw_digest)",
    "CREATE INDEX IF NOT EXISTS batch ON observations(dataset_id, batch_id)",
)


def _check_layout(path: Path) -> None:
    # A rollback header alone does not prevent SQLite from opening a leftover WAL.
    # lstat also detects dangling links without touching their targets.
    for suffix in ("-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise StorageError("unexpected WAL sidecar")
    objects = path.parent / "objects"
    try:
        metadata = objects.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(metadata.st_mode):
        raise StorageError("objects must be a private directory")
    if not path.exists() and any(objects.iterdir()):
        raise StorageError("catalog missing for existing objects")


@contextmanager
def _rollback_only(path: Path) -> Iterator[None]:
    # Even a read-only SQLite connection can create WAL sidecars. Check bytes 18/19
    # before connecting. Closing a separate fd can drop this process's POSIX locks,
    # so overlapping users of the same catalog share the first check.
    try:
        directory = path.parent.stat()
    except OSError as exc:
        raise StorageError("catalog directory unavailable") from exc
    _check_layout(path)
    key = directory.st_dev, directory.st_ino
    with _header_lock:
        if not _active[key]:
            try:
                metadata = path.lstat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    raise StorageError("catalog requires a private regular file")
                with path.open("rb") as stream:
                    header = stream.read(20)
            except FileNotFoundError:
                header = b""
            if header and header[18:20] != b"\x01\x01":
                raise StorageError("WAL or unsupported SQLite header")
        _active[key] += 1
    try:
        yield
    finally:
        with _header_lock:
            _active[key] -= 1
            if not _active[key]:
                del _active[key]


def _check_catalog(db: sqlite3.Connection, root: Path, initialize: bool) -> None:
    tag = db.execute("PRAGMA application_id").fetchone()[0]
    if tag == 0x44545831:
        raise StorageError("unsupported DTX1 catalog")
    if tag == _APPLICATION_ID:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not {"definitions", "snapshots", "batches", "observations"} <= tables:
            raise StorageError("incomplete catalog")
        return
    if (
        not initialize
        or tag != 0
        or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        or ((root / "objects").is_dir() and any((root / "objects").iterdir()))
    ):
        raise StorageError("unrecognized or damaged catalog")
    db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
    for statement in _SCHEMA:
        db.execute(statement)


@contextmanager
def _database(
    root: Path, *, write: bool = False, initialize: bool = False
) -> Iterator[sqlite3.Connection]:
    path = root / "catalog.sqlite3"
    try:
        mode = "rwc" if initialize else "rw" if write else "ro"
        with (
            _rollback_only(path),
            closing(
                sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None)
            ) as db,
        ):
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA synchronous = FULL")
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only = ON")
                db.execute("BEGIN")
            _check_catalog(db, root, initialize)
            if write:
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise StorageError("broken catalog references")
                # Foreign keys cannot detect a missing child, even a same-value confirmation.
                if db.execute(
                    """SELECT 1 FROM batches b WHERE b.observation_count !=
                        (SELECT count(*) FROM observations o
                         WHERE o.dataset_id=b.dataset_id AND o.batch_id=b.batch_id) LIMIT 1"""
                ).fetchone():
                    raise StorageError("incomplete batch observations")
            yield db
            if write:
                try:
                    db.commit()
                except sqlite3.Error as exc:
                    if db.in_transaction:
                        raise StorageError("commit rejected, rolling back") from exc
                    raise CommitUnknown("check batch receipt after commit failure") from exc
            # Closing rolls back any remaining transaction, including interrupted writes.
    except sqlite3.Error as exc:
        raise StorageError("catalog access failed") from exc


def _encode(data: object) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _record(item: Delivery) -> dict:
    fields = asdict(item)
    # Preserve byte-for-byte identity for earlier DTX2 requests without processing evidence.
    if item.processing is None:
        fields.pop("processing")
    fields["raw_digest"] = digest(fields.pop("raw"))
    fields["available_at"] = timestamp(item.available_at)
    return fields


def _verified_manifest(db: sqlite3.Connection, dataset_id: str, row: sqlite3.Row) -> dict:
    if digest(row["manifest"].encode()) != row["reference"]:
        raise IntegrityError("corrupt manifest")
    body = json.loads(row["manifest"])
    if body["definition"]["dataset_id"] != dataset_id:
        raise IntegrityError("wrong dataset")
    # Several no-change receipts can point at the same snapshot. Only the original
    # batch identified by its manifest can attest to this publication.
    receipt = _batch(db, dataset_id, body["batch_id"])
    observations, revisions = db.execute(
        "SELECT count(*), count(revision) FROM observations WHERE dataset_id=? AND batch_id=?",
        (dataset_id, body["batch_id"]),
    ).fetchone()
    if (
        receipt is None
        or receipt["reference"] != row["reference"]
        or receipt["recorded_at"] != body["published_at"]
        or receipt["version"] != body["definition"]["version"]
        or receipt["quarantine"] is not None
        or receipt["observation_count"] != observations
        or receipt["revisions"] != revisions
        or not revisions
    ):
        raise IntegrityError("missing or inconsistent publication receipt")
    return body


def _manifest(
    db: sqlite3.Connection,
    dataset_id: str,
    reference: str | None = None,
    *,
    cutoff: str | None = None,
) -> tuple[str | None, dict]:
    query = "SELECT reference, manifest FROM snapshots WHERE dataset_id = ?"
    if reference is not None:
        row = db.execute(query + " AND reference = ?", (dataset_id, reference)).fetchone()
        if not row:
            raise LookupError("unknown snapshot")
        return reference, _verified_manifest(db, dataset_id, row)

    # A lost or misfiled head cannot be detected by walking the remaining snapshots.
    if db.execute(
        """SELECT 1 FROM batches b WHERE dataset_id=? AND revisions>0 AND NOT EXISTS
           (SELECT 1 FROM snapshots s WHERE s.reference=b.reference
            AND s.dataset_id=b.dataset_id) LIMIT 1""",
        (dataset_id,),
    ).fetchone():
        raise IntegrityError("missing publication manifest")

    # A moved segment may leave the last pair intact. Verify the entire chain in
    # commit order before exposing the selected version or using it as a write parent.
    previous = None
    published = ""
    selected = None, {}
    for row in db.execute(query + " ORDER BY position", (dataset_id,)):
        body = _verified_manifest(db, dataset_id, row)
        if body["previous"] != previous:
            raise IntegrityError("inconsistent snapshot order")
        if body["published_at"] < published:
            raise IntegrityError("inconsistent publication time")
        previous = row["reference"]
        published = body["published_at"]
        if cutoff is None or published <= cutoff:
            selected = previous, body
    return selected


def _register(db: sqlite3.Connection, dataset: Dataset, previous: dict) -> None:
    if previous and dataset.version < previous["definition"]["version"]:
        raise Conflict("definition version cannot move backwards")
    for row in db.execute(
        "SELECT version, body FROM definitions WHERE dataset_id = ?", (dataset.dataset_id,)
    ):
        if json.loads(row["body"])["grain"] != dataset.grain:
            raise Conflict("dataset grain cannot change")
        if row["version"] == dataset.version:
            if row["body"] != _encode(asdict(dataset)):
                raise Conflict("definition is immutable")
            return
    db.execute(
        "INSERT INTO definitions VALUES (?, ?, ?)",
        (dataset.dataset_id, dataset.version, _encode(asdict(dataset))),
    )


def _key(item: dict) -> tuple[str, str, str]:
    return item["source"], item["entity_id"], item["key"]


def _is_retry(
    db: sqlite3.Connection, identity: tuple[str, str, str], payload: str, version: int
) -> bool:
    history = db.execute(
        """SELECT o.payload, b.version, b.quarantine FROM observations o
           JOIN batches b USING (dataset_id, batch_id)
           WHERE dataset_id = ? AND source = ? AND delivery_id = ?""",
        identity,
    ).fetchall()
    accepted = [row for row in history if row["quarantine"] is None]
    # An accepted identity is fixed. Otherwise neither side of a dispute wins by order.
    if any(
        row["payload"] != payload or row["version"] != version for row in accepted or history
    ):
        raise _Quarantine("delivery_conflict")
    return bool(accepted)


def _merge(
    db: sqlite3.Connection,
    dataset: Dataset,
    previous: dict,
    records: list[dict],
    *,
    origin_batch: str | None = None,
) -> tuple[list[dict], list[int | None]]:
    facts = {_key(f): f for f in previous.get("facts", [])}
    # A new definition must never silently reinterpret carried-forward values.
    remaining = set(facts) if previous.get("definition") != asdict(dataset) else set()
    revisions: list[int | None] = [None] * len(records)
    seen = {}
    highest = {}
    for index, item in enumerate(records):
        identity = (dataset.dataset_id, item["source"], item["delivery_id"])
        payload = _encode(item)
        if identity in seen:
            if seen[identity] != payload:
                raise _Quarantine("delivery_conflict")
            continue
        seen[identity] = payload
        if _is_retry(db, identity, payload, dataset.version):
            continue

        key = _key(item)
        sequence = item["sequence"]
        if sequence is None:
            raise _Quarantine("untrusted_sequence")
        if key not in highest:
            # Include higher source orders that confirmed an unchanged value.
            highest[key] = db.execute(
                """SELECT MAX(sequence) FROM observations
                   JOIN batches USING (dataset_id, batch_id)
                   WHERE dataset_id = ? AND source = ? AND entity_id = ? AND fact_key = ?
                   AND quarantine IS NULL""",
                (dataset.dataset_id, *key),
            ).fetchone()[0]
        old = facts.get(key)
        same = old is not None and key not in remaining and item["value"] == old["value"]
        if highest[key] is not None:
            if sequence < highest[key]:
                raise _Quarantine("out_of_order")
            if sequence == highest[key] and not same:
                raise _Quarantine("sequence_conflict")
        if sequence != highest[key]:
            prior = db.execute(
                """SELECT payload, version FROM observations
                   JOIN batches USING (dataset_id, batch_id)
                   WHERE dataset_id = ? AND source = ? AND entity_id = ?
                   AND fact_key = ? AND sequence = ?""",
                (dataset.dataset_id, *key, sequence),
            )
            if any(
                row["version"] != dataset.version
                or json.loads(row["payload"])["value"] != item["value"]
                for row in prior
            ):
                raise _Quarantine("sequence_conflict")
        highest[key] = sequence
        if not same:
            revision = old["revision"] + 1 if old else 1
            revisions[index] = revision
            facts[key] = dict(item, revision=revision)
            if origin_batch is not None:
                facts[key]["origin_batch"] = origin_batch
            remaining.discard(key)
    if remaining:
        raise Conflict("new definition requires a complete replacement")
    return [facts[key] for key in sorted(facts)], revisions


def _receipt(row: sqlite3.Row) -> Receipt:
    return Receipt(
        row["dataset_id"],
        row["batch_id"],
        row["reference"],
        row["revisions"],
        row["quarantine"],
    )


def _batch(db: sqlite3.Connection, dataset_id: str, batch_id: str) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM batches WHERE dataset_id = ? AND batch_id = ?", (dataset_id, batch_id)
    ).fetchone()


def _record_check(
    db: sqlite3.Connection, name: str, batch: str, params: list, revisions: list[int | None]
) -> None:
    # Preserve the DTX2 request digest and existing tables for older readers. Store
    # optional projection arguments even if a batch never publishes a manifest.
    db.execute(
        """CREATE TABLE IF NOT EXISTS batch_checks (
            dataset_id TEXT, batch_id TEXT, projection TEXT NOT NULL, checksum TEXT NOT NULL,
            PRIMARY KEY (dataset_id, batch_id)) WITHOUT ROWID"""
    )
    row = _batch(db, name, batch)
    checksum = digest(_encode([dict(row), params, revisions]).encode())
    db.execute(
        "INSERT INTO batch_checks VALUES (?, ?, ?, ?)", (name, batch, _encode(params), checksum)
    )


def _has_checks(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='batch_checks'"
        ).fetchone()
        is not None
    )


def _checked_batch(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    require_checks: bool,
    objects: Path | None = None,
) -> Receipt:
    try:
        return _verify_batch(db, row, objects, require_checks)
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise IntegrityError("malformed batch metadata") from exc


def _verify_batch(
    db: sqlite3.Connection, row: sqlite3.Row, objects: Path | None, require_checks: bool
) -> Receipt:
    """Validate evidence used by retries and ordering inside the same catalog transaction.

    The on-disk relation contains redundant indexed columns plus the original payload.
    Only compare these metadata on the write path. Retrying a batch additionally
    verifies the bytes of that batch, never unrelated historical objects.
    """
    name, batch = row["dataset_id"], row["batch_id"]
    observations = db.execute(
        "SELECT * FROM observations WHERE dataset_id=? AND batch_id=? ORDER BY id",
        (name, batch),
    ).fetchall()
    definition = db.execute(
        "SELECT body FROM definitions WHERE dataset_id=? AND version=?",
        (name, row["version"]),
    ).fetchone()
    if not definition or not observations or len(observations) != row["observation_count"]:
        raise IntegrityError("missing definition or batch observations")
    declared = json.loads(definition["body"])
    if declared["dataset_id"] != name or declared["version"] != row["version"]:
        raise IntegrityError("inconsistent batch definition")
    records = []
    changes = {}
    seen = set()
    for observation in observations:
        item = json.loads(observation["payload"])
        if (
            _encode(item) != observation["payload"]
            or item["available_at"] > row["recorded_at"]
            or item["key"] != observation["fact_key"]
            or any(
                item[field] != observation[field]
                for field in ("source", "delivery_id", "entity_id", "sequence", "raw_digest")
            )
        ):
            raise IntegrityError("inconsistent observation fields")
        records.append(item)
        if observation["revision"] is not None:
            changes[_key(item)] = dict(item, revision=observation["revision"])
        if objects is not None and item["raw_digest"] not in seen:
            _objects.verified(objects, item["raw_digest"])
            seen.add(item["raw_digest"])

    revisions = sum(o["revision"] is not None for o in observations)
    if revisions != row["revisions"]:
        raise IntegrityError("wrong receipt revision count")
    inputs = [declared, records]
    if row["quarantine"] is not None:
        if (
            row["reference"] is not None
            or revisions
            or row["quarantine"]
            not in (
                "delivery_conflict",
                "untrusted_sequence",
                "out_of_order",
                "sequence_conflict",
            )
        ):
            raise IntegrityError("inconsistent quarantine receipt")
    else:
        if not row["reference"] or any(record["sequence"] is None for record in records):
            raise IntegrityError("inconsistent accepted receipt")
        try:
            _, body = _manifest(db, name, row["reference"])
        except LookupError as exc:
            raise IntegrityError("missing receipt manifest") from exc
        if body["definition"] != declared or body["published_at"] > row["recorded_at"]:
            raise IntegrityError("receipt disagrees with manifest")
        if revisions:
            if body["batch_id"] != batch:
                raise IntegrityError("receipt points to another publication")
            published = {_key(f): f for f in body["facts"]}
            if "plan" in body:
                inputs.extend((body["plan"], body["computed_at"]))
                for change in changes.values():
                    change["origin_batch"] = batch
            if any(published.get(key) != item for key, item in changes.items()):
                raise IntegrityError("revisions disagree with manifest")
        else:
            # Confirmation receipts point at the head when recorded, even when
            # several commits happened at the same time. Use append order, not time.
            prior = db.execute(
                """SELECT b.reference FROM observations o JOIN batches b
                   USING (dataset_id, batch_id)
                   WHERE o.dataset_id=? AND o.id<? AND b.revisions>0
                   ORDER BY o.id DESC LIMIT 1""",
                (name, observations[0]["id"]),
            ).fetchone()
            if not prior or prior["reference"] != row["reference"]:
                raise IntegrityError("confirmation points to the wrong publication")

    check = None
    if _has_checks(db):
        check = db.execute(
            "SELECT * FROM batch_checks WHERE dataset_id=? AND batch_id=?", (name, batch)
        ).fetchone()
    if require_checks and not check:
        raise IntegrityError("missing batch check")
    if check:
        params = json.loads(check["projection"])
        material = [dict(row), params, [o["revision"] for o in observations]]
        if check["checksum"] != digest(_encode(material).encode()) or (
            revisions and params != inputs[2:]
        ):
            raise IntegrityError("receipt metadata changed")
        inputs[2:] = params
    if row["request"] != digest(_encode(inputs).encode()):
        # An old DTX2 no-change receipt may have introduced its own projection
        # for the first time. The earlier manifest it points to cannot attest
        # to those arguments. Require the caller digest on Store.publish retry.
        # New checks and CSV v3 never take this compatibility branch.
        legacy = not check and not revisions and re.fullmatch("[0-9a-f]{64}", row["request"])
        if not legacy:
            raise IntegrityError("batch request disagrees with observations")
    return _receipt(row)


class Store:
    """Administrative writer. The clock supplies a trusted, aware publication time."""

    def __init__(self, root: Path, *, clock: Callable[[], datetime]) -> None:
        self.root = root.resolve()
        self.clock = clock
        self.objects = self.root / "objects"
        self.root.mkdir(parents=True, exist_ok=True)
        with _database(self.root, write=True, initialize=True):
            self.objects.mkdir(exist_ok=True)
        _objects.sync_directory(self.root)

    def receipt(
        self, dataset_id: str, batch_id: str, *, require_checks: bool = False
    ) -> Receipt | None:
        with _database(self.root) as db:
            row = _batch(db, dataset_id, batch_id)
            if row is None:
                if (
                    _has_checks(db)
                    and db.execute(
                        "SELECT 1 FROM batch_checks WHERE dataset_id=? AND batch_id=?",
                        (dataset_id, batch_id),
                    ).fetchone()
                ):
                    raise IntegrityError("missing batch receipt")
                return None
            return _checked_batch(db, row, objects=self.objects, require_checks=require_checks)

    def audit(self) -> _objects.Audit:
        # Exclude a concurrent archive step from this point-in-time admin report.
        with _database(self.root, write=True) as db:
            rows = db.execute("SELECT DISTINCT raw_digest FROM observations")
            return _objects.audit(self.objects, {row[0] for row in rows})

    def _archive(
        self, db: sqlite3.Connection, incoming: dict[str, bytes], facts: list[dict]
    ) -> None:
        for raw_digest, raw in incoming.items():
            if db.execute(
                "SELECT 1 FROM observations WHERE raw_digest = ? LIMIT 1", (raw_digest,)
            ).fetchone():
                # A missing historical object is damage, not a cache miss.
                _objects.verified(self.objects, raw_digest)
            else:
                _objects.archive(self.objects, raw_digest, raw)
        _objects.sync_directory(self.objects)
        for raw_digest in {f["raw_digest"] for f in facts}:
            _objects.verified(self.objects, raw_digest)

    def publish(
        self,
        dataset: Dataset,
        batch_id: str,
        deliveries: Sequence[Delivery],
        *,
        expected: str | None,
        projection: Projection | None = None,
        require_checks: bool = False,
    ) -> Receipt:
        require_ids(batch_id)
        if expected is not None:
            require_ids(expected)
        if type(dataset) is not Dataset:
            raise TypeError("expected an exact Dataset")
        if not dataset.archive_allowed:
            raise PermissionError("raw archive not authorized")
        items = tuple(deliveries)
        if not items:
            raise ValueError("empty batch")
        if any(type(item) is not Delivery for item in items):
            raise TypeError("expected exact Delivery instances")
        records = [_record(item) for item in items]
        inputs = [asdict(dataset), records]
        if projection is not None:
            require_ids(projection.version)
            inputs.extend((projection.version, timestamp(projection.computed_at)))
        request = digest(_encode(inputs).encode())
        name = dataset.dataset_id
        with _database(self.root, write=True) as db:
            existing = _batch(db, name, batch_id)
            if existing:
                receipt = _checked_batch(
                    db, existing, objects=self.objects, require_checks=require_checks
                )
                if existing["request"] != request:
                    raise Conflict("batch ID reused for different input")
                return receipt

            current, previous = _manifest(db, name)
            if current != expected:
                raise Conflict("stale expected snapshot")
            # _merge depends on confirmations and quarantines as well as published
            # values. Do not let changed indexed columns silently lower the high-water mark.
            if (
                _has_checks(db)
                and db.execute(
                    """SELECT 1 FROM batch_checks c WHERE c.dataset_id=? AND NOT EXISTS
                   (SELECT 1 FROM batches b WHERE b.dataset_id=c.dataset_id
                    AND b.batch_id=c.batch_id) LIMIT 1""",
                    (name,),
                ).fetchone()
            ):
                raise IntegrityError("missing batch receipt")
            for recorded in db.execute("SELECT * FROM batches WHERE dataset_id=?", (name,)):
                _checked_batch(db, recorded, require_checks=require_checks)
            _register(db, dataset, previous)
            quarantine = None
            try:
                facts, revisions = _merge(
                    db,
                    dataset,
                    previous,
                    records,
                    origin_batch=batch_id if projection else None,
                )
            except _Quarantine as exc:
                quarantine = str(exc)
                facts, revisions = [], [None] * len(records)

            count = sum(revision is not None for revision in revisions)
            extra = {}
            if count and projection is not None:
                computed = timestamp(projection.computed_at)
                if computed < previous.get("published_at", "") or any(
                    f["available_at"] > computed for f in facts
                ):
                    raise ValueError("calculation predates inputs")
                # No mutable catalog records, raw objects or write handle reach the function.
                derived = projection.build(tuple(_fact(f, None) for f in facts))
                require_ids(derived)
                extra = {
                    "derived": derived,
                    "computed_at": computed,
                    "plan": projection.version,
                }
            elif count and "derived" in previous:
                raise Conflict("cannot drop a published projection")

            incoming = {r["raw_digest"]: d.raw for r, d in zip(records, items, strict=True)}
            self._archive(db, incoming, facts)
            now = timestamp(self.clock())
            last = db.execute(
                "SELECT MAX(recorded_at) FROM batches WHERE dataset_id = ?", (name,)
            ).fetchone()[0]
            if last is not None and now < last:
                raise ValueError("batch clock moved backwards")
            if any(item["available_at"] > now for item in records):
                raise ValueError("data not yet available")

            if extra and extra["computed_at"] > now:
                raise ValueError("calculation not yet available")
            reference = None if quarantine else current
            if count:
                manifest = _encode(
                    {
                        "definition": asdict(dataset),
                        "batch_id": batch_id,
                        "previous": current,
                        "published_at": now,
                        "facts": facts,
                        **extra,
                    }
                )
                reference = digest(manifest.encode())
                db.execute(
                    "INSERT INTO snapshots(dataset_id, reference, manifest) VALUES (?, ?, ?)",
                    (name, reference, manifest),
                )
            db.execute(
                "INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    batch_id,
                    dataset.version,
                    request,
                    reference,
                    count,
                    quarantine,
                    now,
                    len(records),
                ),
            )
            _record_check(db, name, batch_id, inputs[2:], revisions)
            db.executemany(
                """INSERT INTO observations
                (dataset_id, batch_id, source, delivery_id, entity_id, fact_key,
                 sequence, raw_digest, payload, revision)
                 VALUES (:dataset_id, :batch_id, :source, :delivery_id, :entity_id, :key,
                         :sequence, :raw_digest, :payload, :revision)""",
                (
                    dict(
                        record,
                        dataset_id=name,
                        batch_id=batch_id,
                        payload=_encode(record),
                        revision=revision,
                    )
                    for record, revision in zip(records, revisions, strict=True)
                ),
            )
            return Receipt(name, batch_id, reference, count, quarantine)


def _fact(item: dict, raw: bytes | None) -> Fact:
    fields = dict(item, available_at=datetime.fromisoformat(item["available_at"]))
    return Fact(**fields, raw=raw)


class SnapshotReader:
    """Reads one committed manifest. The trusted host checks current scope on every call."""

    def __init__(self, root: Path, *, authorize: Callable[[Dataset, bool], bool]) -> None:
        self.root = root.resolve()
        self.authorize = authorize

    def latest(self, dataset_id: str, *, include_raw: bool = False) -> Snapshot:
        return self._read(dataset_id, None, None, include_raw)

    def as_of(
        self, dataset_id: str, cutoff: datetime, *, include_raw: bool = False
    ) -> Snapshot:
        timestamp(cutoff)
        return self._read(dataset_id, None, cutoff, include_raw)

    def read(
        self,
        dataset_id: str,
        *,
        reference: str,
        as_of: datetime | None = None,
        include_raw: bool = False,
    ) -> Snapshot:
        require_ids(reference)
        return self._read(dataset_id, reference, as_of, include_raw)

    def _read(
        self,
        dataset_id: str,
        reference: str | None,
        as_of: datetime | None,
        include_raw: bool,
        *,
        entities: frozenset[str] | None = None,
    ) -> Snapshot:
        # Partition readers only expose a selected subset. Existing full reads
        # continue to verify every object in their snapshot.
        require_ids(dataset_id)
        if type(include_raw) is not bool:
            raise ValueError("include_raw must be a boolean")
        cutoff = timestamp(as_of) if as_of is not None else None
        with _database(self.root) as db:
            selected, body = _manifest(db, dataset_id, reference, cutoff=cutoff)
            if selected is None:
                raise LookupError("no published snapshot")
        definition = Dataset(**body["definition"])
        if self.authorize(definition, False) is not True:
            raise PermissionError("fact access denied")
        if include_raw and self.authorize(definition, True) is not True:
            raise PermissionError("raw access denied")
        if cutoff is not None and cutoff < body["published_at"]:
            raise ValueError("snapshot published after cutoff")
        ready = body.get("computed_at", body["published_at"])
        if ready > body["published_at"]:
            raise IntegrityError("result unavailable at publication")
        facts = []
        objects = {}
        for item in body["facts"]:
            if item["available_at"] > ready:
                raise IntegrityError("fact unavailable at publication")
            if entities is not None and item["entity_id"] not in entities:
                continue
            name = item["raw_digest"]
            if name not in objects:
                raw = _objects.verified(self.root / "objects", name)
                objects[name] = raw if include_raw else None
            facts.append(_fact(item, objects[name]))
        return Snapshot(
            selected,
            body["previous"],
            definition,
            body["batch_id"],
            datetime.fromisoformat(body["published_at"]),
            tuple(facts),
            body.get("derived"),
        )
