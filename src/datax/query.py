"""Read-only selection, projection and evidence expansion for the synthetic sample."""

import json
from copy import deepcopy
from datetime import datetime

from .catalog import Snapshot, timestamp
from .market import DAILY, NOTICE, RETRO, close_at, daily_index, definitions, instrument
from .storage import IntegrityError, SnapshotReader


class DailyView:
    """One authorized, detached result. Its inputs never follow a newer head."""

    def __init__(
        self, publication: Snapshot, source: Snapshot, body: dict, mode: str, as_of: datetime
    ) -> None:
        if source.definition != DAILY or any(
            body.get(k) != v for k, v in definitions().items()
        ):
            raise ValueError("unsupported market definition")
        if (
            not body["computed_at"]
            == body["available_at"]
            <= timestamp(publication.published_at)
        ):
            raise IntegrityError("invalid result availability")
        self.snapshot = publication
        self.source_reference = source.reference
        self.original_as_of = body.get("original_as_of")
        self.as_of = as_of
        self.mode = mode
        self._body = body
        self._facts = daily_index(source.facts)

    def bar(self, entity_id: str, day: str) -> dict:
        instrument(entity_id)
        close_at(day)
        if day not in self._body["results"][entity_id]:
            raise LookupError("session not published")
        fact = self._facts.get((entity_id, day))
        if not fact:
            return {
                "expected_on": day,
                "flags": ["source_conflict" if (entity_id, day) in self._facts else "missing"],
                "close": None,
                "strict_close": None,
            }
        bar = json.loads(fact.value)
        return {
            **bar,
            "strict_close": None if bar["flags"] else bar["close"],
            "source": fact.source,
            "origin_batch": fact.origin_batch,
            "delivery_id": fact.delivery_id,
            "sequence": fact.sequence,
            "revision": fact.revision,
            "raw_digest": fact.raw_digest,
            # The synthetic row is decoded at receipt, with no delayed processing.
            "fetched_at": timestamp(fact.available_at),
            "first_seen_at": timestamp(fact.available_at),
            "parsed_at": timestamp(fact.available_at),
            "available_at": timestamp(fact.available_at),
        }

    def cross_section(self, entities: list[str], day: str) -> dict:
        bars = {entity: self.bar(entity, day) for entity in entities}
        return {
            "requested": len(entities),
            "duplicates": len(entities) - len(bars),
            "eligible": {e: b["strict_close"] for e, b in bars.items() if not b["flags"]},
            "excluded": {e: b["flags"] for e, b in bars.items() if b["flags"]},
        }

    def metric(self, entity_id: str, day: str, name: str, *, basis: str = "unadjusted") -> dict:
        if name not in ("MA5", "MA20", "RETURN5"):
            raise PermissionError("only published research metrics are allowed")
        if basis != "unadjusted":
            raise ValueError("no verified adjustment factors")
        item = instrument(entity_id)
        close_at(day)
        record = self._body["results"][entity_id].get(day, {}).get(name)
        if record is None:
            raise LookupError("metric not published")
        result = deepcopy(record)
        inputs = []
        for key, revision in result["inputs"]:
            fact = self._facts.get((entity_id, key))
            if fact is None or fact.revision != revision:
                raise IntegrityError("missing or mismatched metric input")
            inputs.append(
                {
                    "day": key,
                    "revision": revision,
                    "source": fact.source,
                    "delivery_id": fact.delivery_id,
                    "origin_batch": fact.origin_batch,
                    "sequence": fact.sequence,
                    "available_at": timestamp(fact.available_at),
                    "raw_digest": fact.raw_digest,
                }
            )
        definition = self._body["metrics"][name]
        return {
            **result,
            "inputs": inputs,
            "source_reference": self.source_reference,
            "snapshot": self.snapshot.reference,
            "mode": self.mode,
            "entity_id": entity_id,
            "day": day,
            "definition": deepcopy(definition),
            "unit": "ratio" if definition["unit"] == "ratio" else item.price_unit,
            "computed_at": self._body["computed_at"],
            "available_at": self._body["available_at"],
            "published_at": timestamp(self.snapshot.published_at),
        }


class MarketQuery:
    def __init__(self, reader: SnapshotReader) -> None:
        self.reader = reader

    def as_of(self, cutoff: datetime) -> DailyView:
        snapshot = self.reader.as_of(DAILY.dataset_id, cutoff)
        return self._daily(snapshot, "strict", cutoff)

    def replay(self, reference: str, *, as_of: datetime) -> DailyView:
        timestamp(as_of)
        snapshot = self.reader.read(DAILY.dataset_id, reference=reference, as_of=as_of)
        return self._daily(snapshot, "replay", as_of)

    @staticmethod
    def _daily(snapshot: Snapshot, mode: str, as_of: datetime) -> DailyView:
        if not snapshot.derived:
            raise LookupError("daily results not published")
        return DailyView(snapshot, snapshot, json.loads(snapshot.derived), mode, as_of)

    def retrospective(self, reference: str, *, as_of: datetime) -> DailyView:
        timestamp(as_of)
        run = self.reader.read(RETRO.dataset_id, reference=reference, as_of=as_of)
        if run.definition != RETRO:
            raise ValueError("unsupported recompute definition")
        fact = next(f for f in run.facts if f.key == run.batch_id)
        body = json.loads(fact.value)
        if body["mode"] != "retrospective":
            raise IntegrityError("invalid calculation mode")
        source = self.reader.read(
            DAILY.dataset_id, reference=body["source_reference"], as_of=fact.available_at
        )
        self.reader.read(
            DAILY.dataset_id,
            reference=body["original_reference"],
            as_of=datetime.fromisoformat(body["original_as_of"]),
        )
        return DailyView(run, source, body, body["mode"], as_of)

    def expand(
        self,
        reference: str,
        entity_id: str,
        day: str,
        *,
        as_of: datetime,
        source: str | None = None,
    ) -> bytes:
        timestamp(as_of)
        snapshot = self.reader.read(
            DAILY.dataset_id, reference=reference, as_of=as_of, include_raw=True
        )
        matches = daily_index(
            tuple(f for f in snapshot.facts if source is None or f.source == source)
        )
        key = entity_id, day
        if key in matches and matches[key] is None:
            raise LookupError("source_conflict: specify a source to inspect a candidate")
        fact = matches.get(key)
        if fact and fact.raw is not None:
            return fact.raw
        raise LookupError("source row not found")

    def notice(
        self, as_of: datetime, *, reference: str | None = None, include_raw: bool = False
    ) -> Snapshot:
        timestamp(as_of)
        if reference is None:
            return self.reader.as_of(NOTICE.dataset_id, as_of, include_raw=include_raw)
        return self.reader.read(
            NOTICE.dataset_id, reference=reference, as_of=as_of, include_raw=include_raw
        )
