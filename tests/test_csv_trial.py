"""The same contract is exercised on both physical representations."""

from dataclasses import replace
from datetime import timedelta

import pytest

from datax.catalog import timestamp
from datax.csv_demo import FIRST, SECOND, SYMBOL, sample
from datax.csv_query import CsvQuery
from datax.csv_source import SESSIONS
from datax.csv_store import CsvWriter
from datax.storage import Conflict, Store

DAY = SESSIONS[19]
OTHER = "009901.SZ"


@pytest.fixture(params=["sqlite", "parquet"])
def trial(tmp_path, request):
    state = {"time": FIRST, "read": True, "raw": True}
    writer = CsvWriter(
        Store(tmp_path, clock=lambda: state["time"]), layout=request.param, archive_allowed=True
    )

    def authorize(dataset, raw):
        return dataset == writer.dataset and state["raw" if raw else "read"]

    return writer, CsvQuery(tmp_path, layout=request.param, authorize=authorize), state


def subset(file, *indices):
    lines = file.content.splitlines(True)
    return replace(file, content=b"".join(lines[n] for n in (0, *indices)))


def test_correction_reuses_unchanged_entities_and_replays_exact_bytes(trial):
    writer, query, state = trial
    first, other = sample(), sample(OTHER)
    old = writer.publish([first, other], edition=1, expected=None).receipt
    retry = writer.publish([other, first], edition=1, expected=None)
    assert retry.receipt == old and retry.partitions_built == 0
    assert old.revisions == 4
    state["time"] = SECOND
    change = sample(correct=DAY)
    updated = writer.publish([change], edition=2, expected=old.reference)
    assert updated.partitions_built == 1 and updated.receipt.revisions == 2
    assert writer.publish([first, other], edition=1, expected=None).receipt == old
    assert query.bar(SYMBOL, DAY, as_of=FIRST)["close"] == "20"
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "21"
    assert query.cross_section([SYMBOL, OTHER], DAY, "MA5", as_of=SECOND)["values"] == {
        SYMBOL: "18.20000000",
        OTHER: "18.00000000",
    }
    assert query.series(OTHER, "MA20", start=DAY, end=DAY, as_of=SECOND)["values"] == {
        DAY: "10.50000000"
    }
    for name, expected in (
        ("MA5", ["18.00000000", "18.20000000"]),
        ("MA20", ["10.50000000", "10.55000000"]),
        ("RETURN5", ["0.33333333", "0.40000000"]),
    ):
        for i, when in enumerate((FIRST, SECOND)):
            result = query.metric(SYMBOL, DAY, name, as_of=when)
            assert result["value"] == expected[i]
            last = result["inputs"][-1]
            assert last["close"] == ("20", "21")[i]
            locator = last["locator"]
            assert locator["file_revision"] == i + 1
            assert locator["line"] == 21
            assert (
                query.expand(locator, as_of=SECOND)
                == (first, change)[i].content.splitlines(True)[20]
            )
    pinned = query.metric(SYMBOL, DAY, "MA5", as_of=SECOND, reference=old.reference)
    assert pinned["value"] == "18.00000000"
    assert query.metric(SYMBOL, SESSIONS[3], "MA5", as_of=SECOND)["warmup"]
    assert query.metric(SYMBOL, SESSIONS[4], "MA5", as_of=SECOND)["value"] == "3.00000000"
    issue = pinned["issues"][0]
    assert "invalid_date" in issue["flags"]
    assert query.expand(issue["locator"], as_of=SECOND).startswith(b"invalid,")
    assert not any(vars(writer.store.audit()).values())


def test_eight_times_are_distinct_and_unknown_is_preserved(trial):
    writer, query, state = trial
    values = [FIRST + timedelta(minutes=i) for i in range(5)]
    writer.store.clock = iter(values).__next__
    file = replace(
        sample(),
        source_published_at=FIRST - timedelta(days=2),
        first_seen_at=FIRST - timedelta(days=1),
    )
    ref = writer.publish([file], edition=1, expected=None).receipt.reference
    with pytest.raises(LookupError):
        query.bar(SYMBOL, DAY, as_of=values[3])
    with pytest.raises(ValueError, match="cutoff"):
        query.bar(SYMBOL, DAY, as_of=values[3], reference=ref)
    result = query.bar(SYMBOL, DAY, as_of=values[-1])
    assert result["day"] == DAY
    candidate = result["candidates"][0]
    assert candidate["source_published_at"] == timestamp(file.source_published_at)
    assert candidate["first_seen_at"] == timestamp(file.first_seen_at)
    assert candidate["fetched_at"] is None and candidate["quote_time"] is None
    assert [
        result[field]
        for field in ("imported_at", "parsed_at", "computed_at", "available_at", "published_at")
    ] == [timestamp(t) for t in values]
    with pytest.raises(ValueError, match="cutoff"):
        query.expand(candidate["locator"], as_of=values[3])


def test_untrusted_edition_out_of_order_and_partial_patch_do_not_update(trial):
    writer, query, _ = trial
    file = sample()
    ref = writer.publish([file], edition=4, expected=None).receipt.reference
    correction = sample(correct=DAY)
    for order, reason in (
        (None, "untrusted_sequence"),
        (3, "out_of_order"),
        (4, "sequence_conflict"),
    ):
        refusal = writer.publish([correction], edition=order, expected=ref).receipt
        assert refusal.reference is None and refusal.quarantine == reason
        assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "20"
    with pytest.raises(Conflict, match="omitted"):
        writer.publish([subset(correction, 20)], edition=5, expected=ref)
    with pytest.raises(Conflict, match="stale"):
        writer.publish([correction], edition=5, expected=None)
    assert writer.publish([correction], edition=5, expected=ref).receipt.reference != ref


def test_two_distinct_sources_no_order_wins_and_each_raw_row_survives(trial):
    writer, query, _ = trial
    first = sample()
    second = replace(subset(sample(correct=DAY), 20), channel="other")
    ref = writer.publish([second, first], edition=1, expected=None).receipt.reference
    result = query.bar(SYMBOL, DAY, as_of=FIRST)
    assert result["reasons"] == ["source_conflict"] and result["close"] is None
    assert len(result["candidates"]) == 2
    for bar in result["candidates"]:
        locator = bar["locator"]
        raw = query.expand(locator, as_of=FIRST)
        original = first if locator["channel"] == "teaching" else second
        assert raw == original.content.splitlines(True)[locator["line"] - 1]
        assert raw.split(b",")[5].decode() == bar["close"]
    metric = query.metric(SYMBOL, DAY, "MA5", as_of=FIRST)
    assert metric["value"] is None and len(metric["inputs"]) == 4
    assert metric["gaps"] == [{"day": DAY, "reasons": ["source_conflict"]}]
    with pytest.raises(Conflict, match="every existing source"):
        writer.publish([first], edition=2, expected=ref)


@pytest.mark.parametrize("identical", [True, False])
def test_two_same_channel_rows_never_coalesce(trial, identical):
    writer, query, _ = trial
    fragment = subset(sample(), 20)
    extra = sample() if identical else sample(correct=DAY)
    duplicated = replace(
        fragment, content=fragment.content + extra.content.splitlines(True)[20]
    )
    writer.publish([duplicated], edition=1, expected=None)
    result = query.bar(SYMBOL, DAY, as_of=FIRST)
    assert result["reasons"] == ["duplicate_record"]
    assert [b["locator"]["line"] for b in result["candidates"]] == [2, 3]
    for b in result["candidates"]:
        assert query.expand(b["locator"], as_of=FIRST).split(b",")[5].decode() == b["close"]


def test_never_join_prices_across_delivery_channels(trial):
    writer, query, _ = trial
    first = subset(sample(), 16, 17, 18, 19)
    second = replace(subset(sample(), 20, 21, 22, 23, 24), channel="alternate")
    writer.publish([first, second], edition=1, expected=None)
    result = query.metric(SYMBOL, DAY, "MA5", as_of=FIRST)
    assert result["mixed_sources"] and result["value"] is None
    assert query.metric(SYMBOL, SESSIONS[23], "MA5", as_of=FIRST)["value"] == "22.00000000"


def test_forward_only_inspection_keeps_warnings_and_rejects_unknown_basis(trial):
    writer, query, _ = trial
    file = subset(sample(), 16, 17, 18, 19, 20, 21)
    data = file.content.replace(b",lots,", b",,").replace(b",3,1,,", b",2,1,,", 5)
    file = replace(file, profile="archive", content=data.replace(b",3,1,,", b",,1,,"))
    writer.publish([file], edition=1, expected=None)
    result = query.metric(SYMBOL, DAY, "MA5", as_of=FIRST, basis="forward")
    assert result["value"] == "18.00000000"
    assert result["retrospective_only"] and result["simulated"]
    assert all("unknown_units" in x["flags"] for x in result["inputs"])
    assert query.metric(SYMBOL, DAY, "MA5", as_of=FIRST)["value"] is None
    next_day = query.metric(SYMBOL, SESSIONS[20], "MA5", as_of=FIRST, basis="forward")
    assert next_day["value"] is None
    assert "unknown_basis" in next_day["gaps"][0]["reasons"]


def test_higher_confirmation_reuses_all_bytes_but_advances_order(trial):
    writer, query, state = trial
    files = [sample(), sample(OTHER)]
    old = writer.publish(files, edition=1, expected=None).receipt
    objects = set(writer.store.objects.iterdir())
    for edition in (2, 3, 4):
        state["time"] += timedelta(minutes=1)
        result = writer.publish(files, edition=edition, expected=old.reference)
        assert result.receipt.revisions == result.partitions_built == 0
        assert result.calculation_seconds == 0 and result.receipt.reference == old.reference
        assert set(writer.store.objects.iterdir()) == objects
    change = sample(correct=DAY)
    older = writer.publish([change], edition=3, expected=old.reference)
    assert older.receipt.quarantine == "out_of_order"
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "20"
    mixed = writer.publish([change, files[1]], edition=5, expected=old.reference)
    assert mixed.partitions_built == 1 and mixed.receipt.revisions == 2
    assert query.bar(OTHER, DAY, as_of=SECOND)["imported_at"] == timestamp(FIRST)
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["close"] == "21"


def test_same_file_different_metadata_must_be_processed(trial):
    writer, query, state = trial
    prior = writer.publish([sample()], edition=1, expected=None).receipt
    state["time"] = SECOND
    changed = replace(sample(), fetched_at=FIRST)
    result = writer.publish([changed], edition=2, expected=prior.reference)
    assert result.partitions_built == 1 and result.receipt.reference != prior.reference
    assert query.bar(SYMBOL, DAY, as_of=SECOND)["candidates"][0]["fetched_at"] == timestamp(
        FIRST
    )


def test_authorization_and_full_locator_are_checked_each_time(trial):
    writer, query, state = trial
    writer.publish([sample()], edition=1, expected=None)
    locator = query.metric(SYMBOL, DAY, "MA5", as_of=FIRST)["inputs"][-1]["locator"]
    state["raw"] = False
    assert query.bar(SYMBOL, DAY, as_of=FIRST)["close"] == "20"
    with pytest.raises(PermissionError, match="raw"):
        query.expand(locator, as_of=FIRST)
    state.update(read=False, raw=True)
    with pytest.raises(PermissionError, match="fact"):
        query.expand(locator, as_of=FIRST)
    with pytest.raises(PermissionError):
        query.series(SYMBOL, "close", as_of=FIRST)
    state["read"] = True
    for key, value in (
        ("line", 20),
        ("offset", 0),
        ("channel", "changed"),
        ("file_revision", True),
        ("row_digest", "0" * 64),
        ("day", SESSIONS[0]),
        ("file", "wrong"),
    ):
        with pytest.raises(LookupError):
            query.expand({**locator, key: value}, as_of=FIRST)
    with pytest.raises(ValueError):
        query.expand(dict(locator, snapshot=None), as_of=FIRST)


def test_single_stock_never_loads_other_objects_or_recomputes(trial, monkeypatch):
    from pathlib import Path

    from datax import csv_store
    from datax.csv_source import identity
    from datax.storage import SnapshotReader

    writer, query, _ = trial
    writer.publish([sample(), sample(OTHER)], edition=1, expected=None)
    root = writer.store.root
    snap = SnapshotReader(root, authorize=lambda *_: True).latest(writer.dataset.dataset_id)
    selected = {f.raw_digest for f in snap.facts if f.entity_id == identity(SYMBOL)}
    sizes = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    hits = set()
    original = Path.read_bytes

    def watch(path):
        if path.parent == writer.store.objects:
            hits.add(path.name)
        return original(path)

    def forbidden(*args):
        pytest.fail("unexpected import or calculation on a read path")

    monkeypatch.setattr(Path, "read_bytes", watch)
    monkeypatch.setattr(csv_store, "calculate", forbidden)
    monkeypatch.setattr(csv_store, "parse", forbidden)
    assert query.series(SYMBOL, "MA20", as_of=FIRST)["values"][DAY] == "10.50000000"
    assert hits == selected and len(hits) == 2
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == sizes


@pytest.mark.parametrize("target", ["bars", "csv"])
def test_target_integrity_checked_on_every_read_and_before_confirmation(trial, target):
    from datax.csv_source import identity
    from datax.storage import IntegrityError, SnapshotReader

    writer, query, _ = trial
    writer.publish([sample(), sample(OTHER)], edition=1, expected=None)
    full = SnapshotReader(writer.store.root, authorize=lambda *_: True)
    snap = full.latest(writer.dataset.dataset_id)
    damaged = next(f for f in snap.facts if f.entity_id == identity(SYMBOL) and f.key == target)
    assert query.bar(SYMBOL, DAY, as_of=FIRST)["close"] == "20"
    (writer.store.objects / damaged.raw_digest).write_bytes(b"bad")
    with pytest.raises(IntegrityError):
        query.bar(SYMBOL, DAY, as_of=FIRST)
    with pytest.raises(IntegrityError):
        writer.publish([sample()], edition=2, expected=snap.reference)
    with pytest.raises(IntegrityError):
        full.latest(writer.dataset.dataset_id)
    assert query.bar(OTHER, DAY, as_of=FIRST)["close"] == "20"
    with pytest.raises(IntegrityError):
        query.cross_section([SYMBOL, OTHER], DAY, "MA5", as_of=FIRST)


def test_low_level_source_replacement_without_matching_matrix_is_rejected(trial):
    import json

    from datax.catalog import Delivery
    from datax.storage import IntegrityError, SnapshotReader

    writer, query, _ = trial
    writer.publish([sample()], edition=1, expected=None)
    snap = SnapshotReader(writer.store.root, authorize=lambda *_: True).latest(
        writer.dataset.dataset_id
    )
    source = next(f for f in snap.facts if f.key == "csv")
    manifest = json.loads(source.value)
    manifest["file_digest"] = "0" * 64
    changed = Delivery(
        source.source,
        "foreign",
        source.entity_id,
        "csv",
        2,
        json.dumps(manifest),
        FIRST,
        sample().content,
    )
    writer.store.publish(writer.dataset, "foreign", [changed], expected=snap.reference)
    with pytest.raises(IntegrityError):
        query.series(SYMBOL, "close", as_of=FIRST)


def test_input_policy_and_future_visibility(trial):
    writer, query, state = trial
    with pytest.raises(PermissionError):
        CsvWriter(writer.store, layout=writer.layout, archive_allowed=False)
    with pytest.raises(ValueError):
        writer.publish([sample(), sample()], edition=1, expected=None)
    with pytest.raises(ValueError):
        writer.publish([sample()], edition=True, expected=None)
    state["time"] = FIRST - timedelta(days=30)
    with pytest.raises(ValueError, match="completed calendar"):
        writer.publish([sample()], edition=1, expected=None)
    state["time"] = FIRST
    writer.publish([sample()], edition=1, expected=None)
    with pytest.raises(ValueError):
        query.series(SYMBOL, "close", as_of=None)
    with pytest.raises(ValueError):
        query.bar(SYMBOL, "2025-10-01", as_of=FIRST)
    with pytest.raises(ValueError):
        query.metric(SYMBOL, DAY, "OTHER", as_of=FIRST)
    with pytest.raises(ValueError):
        query.series(SYMBOL, "close", basis="backward", as_of=FIRST)
    with pytest.raises(LookupError):
        query.bar(OTHER, DAY, as_of=FIRST)


def test_concurrent_identical_requests_get_one_published_receipt(trial):
    from concurrent.futures import ThreadPoolExecutor

    writer, _, _ = trial
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [
            pool.submit(writer.publish, [sample()], edition=1, expected=None) for _ in range(2)
        ]
        first, second = (call.result().receipt for call in calls)
    assert first == second and first.revisions == 2
    assert len(list(writer.store.objects.iterdir())) == 2
