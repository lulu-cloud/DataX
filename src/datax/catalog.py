"""Minimal catalog and publication types for already normalized synthetic facts."""

from dataclasses import dataclass
from datetime import UTC, datetime


def in_utc(value: datetime) -> datetime:
    """Compare instants in UTC. Local wall time can repeat when DST ends."""
    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("a timezone-aware datetime is required")
    return value.astimezone(UTC)


def timestamp(value: datetime) -> str:
    return in_utc(value).isoformat(timespec="microseconds")


def require_ids(*values: str) -> None:
    if any(type(v) is not str or not v.strip() for v in values):
        raise ValueError("identifiers must be nonempty strings")


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    grain: str
    version: int
    unit: str
    access_scope: str
    archive_allowed: bool

    def __post_init__(self) -> None:
        require_ids(self.dataset_id, self.grain, self.unit, self.access_scope)
        if type(self.version) is not int or not 0 < self.version < 2**63:
            raise ValueError("invalid definition version")
        if type(self.archive_allowed) is not bool:
            raise ValueError("explicit archival permission is required")


@dataclass(frozen=True)
class Delivery:
    source: str
    delivery_id: str
    entity_id: str
    key: str
    sequence: int | None
    value: str
    available_at: datetime
    raw: bytes
    # Opaque evidence about this materialization, separate from the business value.
    processing: str | None = None

    def __post_init__(self) -> None:
        require_ids(self.source, self.delivery_id, self.entity_id, self.key, self.value)
        if self.sequence is not None and (
            type(self.sequence) is not int or not 0 <= self.sequence < 2**63
        ):
            raise ValueError("invalid source sequence")
        if type(self.raw) is not bytes:
            raise ValueError("expected immutable raw bytes")
        if self.processing is not None:
            require_ids(self.processing)
        timestamp(self.available_at)


@dataclass(frozen=True)
class Fact:
    source: str
    delivery_id: str
    entity_id: str
    key: str
    sequence: int
    value: str
    available_at: datetime
    raw_digest: str
    revision: int
    raw: bytes | None
    origin_batch: str | None = None
    processing: str | None = None


@dataclass(frozen=True)
class Snapshot:
    reference: str
    previous: str | None
    definition: Dataset
    batch_id: str
    published_at: datetime
    facts: tuple[Fact, ...]
    derived: str | None = None


@dataclass(frozen=True)
class Receipt:
    dataset_id: str
    batch_id: str
    reference: str | None
    revisions: int
    quarantine: str | None
