"""Second round owner review P1-01. Two independent sources can both be revision 1."""

import json
from dataclasses import replace

import pytest

from datax import metrics
from datax.market import DAILY, DAYS
from datax.quality import normalize
from datax.query import MarketQuery
from datax.source import FIRST, sample_row
from datax.storage import IntegrityError, Projection, SnapshotReader, Store


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_disputed_key_never_joins_different_source_and_locator(tmp_path, reverse, legacy):
    rows = [normalize(sample_row("S1", i)) for i in range(16, 26)]
    second = replace(normalize(sample_row("S1", 20, close=21)), source="vendor_z")
    batch = [second, *rows] if reverse else [*rows, second]

    def build(facts):
        # Simulate an already published, ambiguous v1 result for the read regression.
        if legacy:
            facts = tuple(
                f for f in facts if not (f.key == DAYS[19] and f.source == "synthetic")
            )
        return metrics.compute(facts, FIRST, through=FIRST)

    receipt = Store(tmp_path, clock=lambda: FIRST).publish(
        DAILY, "both", batch, expected=None, projection=Projection("daily.v1", FIRST, build)
    )
    query = MarketQuery(SnapshotReader(tmp_path, authorize=lambda *_: True))
    view = query.as_of(FIRST)
    day = DAYS[19]
    assert len(view.snapshot.facts) == 11
    assert view.bar("S1", day)["flags"] == ["source_conflict"]
    assert view.bar("S1", day)["strict_close"] is None
    if legacy:
        with pytest.raises(IntegrityError):
            view.metric("S1", day, "MA5")
    else:
        for n, metric in [(19, "MA5"), (22, "MA5"), (24, "RETURN5")]:
            result = view.metric("S1", DAYS[n], metric)
            assert result["value"] is None
            assert result["gaps"] == [{"day": day, "reasons": ["source_conflict"]}]
    assert view.metric("S1", DAYS[24], "MA5")["value"] == "23.00000000"
    with pytest.raises(LookupError, match="source_conflict"):
        query.expand(receipt.reference, "S1", day, as_of=FIRST)
    for source, value in [("synthetic", 20), ("vendor_z", 21)]:
        raw = query.expand(receipt.reference, "S1", day, as_of=FIRST, source=source)
        assert json.loads(raw)["close"] == value
