"""One date-only announcement, a late file, a parsed field and a later correction."""

import json
from datetime import datetime, timedelta

from .catalog import Delivery, timestamp
from .market import ZONE, encode


def notice_steps() -> list[tuple[datetime, Delivery]]:
    """Return (platform publication time, input) pairs for four separate transactions."""
    listed = datetime(2025, 4, 1, 18, tzinfo=ZONE)
    fetched = listed + timedelta(hours=17)
    parsed = fetched + timedelta(days=1)
    corrected = parsed + timedelta(days=1)
    directory = {"notice_id": "N1", "published_on": "2025-04-01", "precision": "date"}
    steps = []
    for sequence, (stage, available, seen, items) in enumerate(
        (
            ("directory", listed, listed, None),
            ("file", fetched, fetched, 100),
            ("parsed", parsed, fetched, 100),
            ("corrected", corrected, corrected, 99),
        ),
        start=1,
    ):
        raw = encode(directory if items is None else {"items": items}).encode()
        value = {
            **directory,
            "stage": stage,
            "first_seen_at": timestamp(seen),
            "fetched_at": timestamp(seen),
            "source_revision": 2 if stage == "corrected" else 1,
        }
        if stage == "corrected":
            value.update(
                original_published_on=directory["published_on"],
                published_on=corrected.date().isoformat(),
            )
        if stage in ("parsed", "corrected"):
            value.update(parsed_at=timestamp(available), items=json.loads(raw)["items"])
        delivery = Delivery(
            "synthetic",
            f"notice/{sequence}",
            "S1",
            "N1",
            sequence,
            encode(value),
            available,
            raw,
        )
        steps.append((available + timedelta(minutes=5), delivery))
    return steps
