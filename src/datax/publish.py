"""Explicit, offline publication. Query does not import this module or the calculations."""

import json
from collections.abc import Iterable
from datetime import datetime

from . import metrics
from .catalog import Delivery, Receipt, timestamp
from .market import DAILY, RETRO, encode
from .quality import normalize
from .source import Row
from .storage import Projection, SnapshotReader, Store


def publish_daily(
    store: Store,
    batch_id: str,
    rows: Iterable[Row],
    *,
    expected: str | None,
    computed_at: datetime,
) -> Receipt:
    """Every changed batch gets one full calculation over its final, merged input set."""
    return store.publish(
        DAILY,
        batch_id,
        [normalize(row) for row in rows],
        expected=expected,
        projection=Projection(
            "daily.v1",
            computed_at,
            lambda facts: metrics.compute(facts, computed_at, through=computed_at),
        ),
    )


def recompute(
    store: Store,
    reader: SnapshotReader,
    batch_id: str,
    *,
    original_as_of: datetime,
    source_reference: str,
    computed_at: datetime,
    expected: str | None,
) -> Receipt:
    """Publish a new calculation against later knowledge without advancing the daily head."""
    timestamp(computed_at)
    if reader.root != store.root:
        raise ValueError("input snapshots belong to a different catalog")
    original = reader.as_of(DAILY.dataset_id, original_as_of)
    later = reader.read(DAILY.dataset_id, reference=source_reference, as_of=computed_at)
    if later.published_at <= original_as_of:
        raise ValueError("expected later information")
    if original.definition != DAILY or later.definition != DAILY:
        raise ValueError("unsupported input definition")
    inputs = {
        "mode": "retrospective",
        "original_as_of": timestamp(original_as_of),
        "original_reference": original.reference,
        "source_reference": later.reference,
    }
    calculated = metrics.compute(later.facts, computed_at, through=original_as_of)
    result = Delivery(
        "recompute",
        batch_id,
        "research-sample",
        batch_id,
        1,
        encode({**inputs, **json.loads(calculated)}),
        computed_at,
        encode(inputs).encode(),
    )
    return store.publish(RETRO, batch_id, [result], expected=expected)
