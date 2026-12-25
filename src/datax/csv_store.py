"""Write-only decisions and indicators for a deliberately bounded CSV trial."""

import json
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from time import perf_counter

from ._objects import IntegrityError, digest
from .catalog import Delivery, Fact, Receipt, in_utc, timestamp
from .csv_partition import (
    BASES,
    COLUMNS,
    WINDOWS,
    definition,
    descriptor,
    engine,
    pack,
    processing,
    split_facts,
)
from .csv_source import SESSIONS, WINDOW_END, CsvInput, identity, parse
from .market import encode
from .metrics import calculate
from .storage import Conflict, SnapshotReader, Store


@dataclass(frozen=True)
class Imported:
    receipt: Receipt
    calculation_seconds: float
    partitions_built: int


def _reasons(candidates: list[dict], basis: str) -> list[str]:
    if not candidates:
        return ["missing"]
    if len(candidates) > 1:
        channels = {bar["locator"]["channel"] for bar in candidates}
        return ["source_conflict" if len(channels) > 1 else "duplicate_record"]
    bar = candidates[0]
    flags = list(bar["flags"])
    if bar.get("basis") != basis:
        flags.append("incompatible_basis")
    # Explicit retrospective price-only mode. No return uses converted volume/amount.
    if basis == "forward" and "unknown_units" in flags:
        flags.remove("unknown_units")
    return flags


def _project(groups: dict[str, list[dict]]) -> list[tuple]:
    # Preserve all candidates even when a session has no selectable price.
    history = {basis: [] for basis in BASES}
    rows = []
    for day in SESSIONS:
        candidates = groups.get(day, [])
        reasons = {basis: _reasons(candidates, basis) for basis in BASES}
        result = [day]
        for basis in BASES:
            bar = None if reasons[basis] else candidates[0]
            result.append(bar["close"] if bar else None)
            prices = history[basis]
            prices.append(
                (bar["locator"]["channel"], bar["reported_source"], Decimal(bar["close"]))
                if bar
                else None
            )
            for name, size in WINDOWS.items():
                window = prices[-size:]
                value = None
                if len(window) == size and None not in window:
                    if len({p[:2] for p in window}) == 1:
                        value = format(calculate(name, tuple(p[2] for p in window)), "f")
                result.append(value)
        result.append(encode({"candidates": candidates, "reasons": reasons}))
        rows.append(tuple(result))
    return rows


class CsvWriter:
    """The trusted caller supplies complete replacement files for each changed symbol."""

    def __init__(self, store: Store, *, layout: str, archive_allowed: bool):
        if archive_allowed is not True:
            raise PermissionError("explicit permission to archive local slices required")
        self.store = store
        self.layout = layout
        self.dataset = definition(layout)

    def _prior(
        self, expected: str, inputs: set[tuple[str, str]]
    ) -> tuple[datetime, dict[str, list[Fact]]]:
        prior = SnapshotReader(self.store.root, authorize=lambda d, _: d == self.dataset)
        entities = frozenset(entity for entity, _ in inputs)
        snapshot = prior._read(self.dataset.dataset_id, expected, None, True, entities=entities)
        facts = defaultdict(list)
        for fact in snapshot.facts:
            if fact.key == "csv" and (fact.entity_id, fact.source) not in inputs:
                raise Conflict("resubmit every existing source for each replaced symbol")
            facts[fact.entity_id].append(fact)
        return in_utc(snapshot.published_at), facts

    @staticmethod
    def _unchanged(files: list[CsvInput], prior: dict[str, Fact]) -> bool:
        for file in files:
            source = prior.get(file.channel)
            if not source:
                return False
            manifest = json.loads(source.value)
            if manifest != dict(
                file.manifest(),
                archive_digest=source.raw_digest,
                session_presence=manifest["session_presence"],
            ):
                return False
        return True

    def _retry(self, batch: str, keys: set, by_entity: dict) -> Receipt | None:
        receipt = self.store.receipt(self.dataset.dataset_id, batch, require_checks=True)
        if receipt and receipt.reference:
            # The storage contract verifies its own receipt. The CSV layer must
            # also verify that the receipt resolves to these inputs and matrix.
            _, saved = self._prior(receipt.reference, keys)
            for entity, files in by_entity.items():
                if not saved.get(entity):
                    raise IntegrityError("receipt missing input entity")
                _, sources, _ = split_facts(files[0].symbol, saved[entity])
                if not self._unchanged(files, sources):
                    raise IntegrityError("receipt belongs to other CSV inputs")
        return receipt

    def publish(
        self, files: list[CsvInput], *, edition: int | None, expected: str | None
    ) -> Imported:
        """Edition is supplied evidence of ordering, never a file mtime or a trade date."""
        if not files or any(type(file) is not CsvInput for file in files):
            raise ValueError("expected authorized CSV inputs")
        if edition is not None and (type(edition) is not int or not 0 <= edition < 2**63):
            raise ValueError("invalid bundle edition")
        files = sorted(files, key=lambda f: (f.symbol, f.channel))
        keys = {(identity(f.symbol), f.channel) for f in files}
        if len(keys) != len(files):
            raise ValueError("at most one file per source and symbol in a bundle")

        name = self.dataset.dataset_id
        request = encode([name, edition, descriptor([f.manifest() for f in files])])
        batch = "csv-" + digest(request.encode())
        by_entity = defaultdict(list)
        for file in files:
            by_entity[identity(file.symbol)].append(file)
        if receipt := self._retry(batch, keys, by_entity):
            return Imported(receipt, 0.0, 0)
        published, prior = self._prior(expected, keys) if expected is not None else (None, {})

        imported = in_utc(self.store.clock())
        if imported < WINDOW_END:
            raise ValueError("trial requires a completed calendar window")
        # A replacement may retain older channels. Waiting until commit to check
        # the clock could put the new matrix before one of its retained inputs.
        if published is not None and imported < published:
            raise ValueError("processing clock moved backwards since prior publication")
        prepared = []
        # Confirmations must advance the observed order in Store._merge, but must
        # not create a new copy of the matrix just because the clock advanced.
        changed = {}
        timings = {}
        origins: dict[str, dict[str, Fact | Delivery]] = defaultdict(dict)
        for entity, sources in by_entity.items():
            if previous := prior.get(entity):
                matrix, existing, _ = split_facts(sources[0].symbol, previous)
                origins[entity].update(existing)
                if self._unchanged(sources, existing):
                    for fact in [*existing.values(), matrix]:
                        prepared.append(
                            (
                                fact.source,
                                entity,
                                fact.key,
                                fact.value,
                                fact.raw,
                                fact.processing,
                            )
                        )
                    continue
            changed[entity] = sources
        calculation = 0.0
        computed = imported
        with engine(self.layout) if changed else nullcontext() as db:
            for entity, sources in changed.items():
                groups, issues, manifests = defaultdict(list), [], []
                for file in sources:
                    raw, bars = parse(file, imported)
                    if not bars:
                        raise ValueError("no records in the requested calendar window")
                    # A one-line patch is not a complete replacement. Require an explicit
                    # missing/withdrawn row to remove a previously observed session.
                    days = {bar["day"] for bar in bars}
                    present = "".join("1" if day in days else "0" for day in SESSIONS)
                    prior_file = origins[entity].get(file.channel)
                    old = (
                        json.loads(prior_file.value)["session_presence"] if prior_file else None
                    )
                    if old and any(was > now for was, now in zip(old, present, strict=True)):
                        raise Conflict("replacement omitted previously observed sessions")
                    manifest = dict(
                        file.manifest(), archive_digest=digest(raw), session_presence=present
                    )
                    manifests.append(manifest)
                    prepared.append((file.channel, entity, "csv", encode(manifest), raw, None))
                    for bar in bars:
                        if bar["day"] in SESSIONS:
                            groups[bar["day"]].append(bar)
                        else:
                            issues.append(bar)
                parsed = in_utc(self.store.clock())
                if parsed < computed:
                    raise ValueError("processing clock moved backwards")
                started = perf_counter()
                rows = _project(groups)
                calculation += perf_counter() - started
                computed = in_utc(self.store.clock())
                if not imported <= parsed <= computed:
                    raise ValueError("processing clock moved backwards")
                timings[entity] = {
                    "imported_at": timestamp(imported),
                    "parsed_at": timestamp(parsed),
                    "computed_at": timestamp(computed),
                }
                rows.append(("", *(None for _ in COLUMNS[1:-1]), encode({"issues": issues})))
                matrix = pack(db, rows)
                value = descriptor(manifests)
                prepared.append(("datax", entity, "bars", value, matrix, None))
        available = in_utc(self.store.clock())
        if computed > available:
            raise ValueError("calculation not yet available")
        deliveries = []
        for channel, entity, key, value, raw, proof in prepared:
            item = Delivery(
                channel,
                f"{batch}/{entity}/{key}",
                entity,
                key,
                edition,
                value,
                available,
                raw,
                proof,
            )
            if key == "csv":
                # Store._merge retains equal values, including their original delivery.
                previous = origins[entity].get(channel)
                if previous is None or previous.value != value:
                    origins[entity][channel] = item
            elif proof is None:
                # All channels for this entity precede its matrix. A confirmation
                # keeps its existing proof because it creates no new materialization.
                item = replace(
                    item, processing=processing(item, timings[entity], origins[entity])
                )
            deliveries.append(item)
        try:
            receipt = self.store.publish(
                self.dataset, batch, deliveries, expected=expected, require_checks=True
            )
        except Conflict:
            # Concurrent retries can have different processing timestamps. Only the
            # deterministic input identity, never wall time, defines the same request.
            receipt = self._retry(batch, keys, by_entity)
            if receipt is None:
                raise
        return Imported(receipt, calculation, len(changed))
