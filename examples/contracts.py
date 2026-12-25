"""Reproduce four fixture records from actual published, authorized demo reads."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from datax.catalog import timestamp
from datax.demo import Scenario, run_demo
from datax.market import DAYS, instrument


def examples(case: Scenario) -> dict:
    before, after = case.before, case.corrected
    old, new = before.snapshot, after.snapshot
    day = DAYS[19]
    bar, corrected = before.bar("S1", day), after.bar("S1", day)
    raw = case.query.expand(old.reference, "S1", day, as_of=before.as_of)
    metric = after.metric("S1", day, "MA5")
    for ref in metric["inputs"]:
        ref["close"] = after.bar("S1", ref["day"])["strict_close"]
    impact = {}
    for name in ("MA5", "MA20", "RETURN5"):
        changed = []
        for session in DAYS:
            lhs, rhs = (view.metric("S1", session, name) for view in (before, after))
            if lhs["inputs"] != rhs["inputs"]:
                changed.append(session)
        impact[name] = {"first": changed[0], "last": changed[-1]}
    header = {
        "sample_version": "synthetic.v1",
        "contract_version": "research.draft.1",
        "dataset_id": new.definition.dataset_id,
        "dataset_version": new.definition.version,
    }
    return {
        "snapshot": {
            **header,
            "reference": new.reference,
            "previous": new.previous,
            "batch_id": new.batch_id,
            "mode": after.mode,
            "published_at": timestamp(new.published_at),
            "as_of": timestamp(after.as_of),
            "grain": new.definition.grain,
            "access_scope": new.definition.access_scope,
            "entity": asdict(instrument("S1")),
            "calendar": metric["definition"]["calendar"],
            "coverage": {
                "requested_sessions": len(DAYS),
                "valid_sessions": sum(bool(after.bar("S1", d)["strict_close"]) for d in DAYS),
            },
        },
        "metric_result": {**header, **metric, "as_of": timestamp(after.as_of)},
        "evidence_reference": {
            **header,
            "snapshot": old.reference,
            "as_of": timestamp(before.as_of),
            "mode": before.mode,
            "published_at": timestamp(old.published_at),
            "entity_id": "S1",
            "day": day,
            "locator": {"file": bar["file"], "line": bar["line"], "field": "close"},
            "raw_utf8": raw.decode(),
            **{
                key: bar[key]
                for key in (
                    "source",
                    "sequence",
                    "origin_batch",
                    "delivery_id",
                    "revision",
                    "raw_digest",
                    "observed_on",
                    "source_time",
                    "first_seen_at",
                    "fetched_at",
                    "parsed_at",
                    "available_at",
                    "flags",
                    "basis",
                    "price_unit",
                    "close",
                )
            },
        },
        "change_manifest": {
            **header,
            "cursor_from": old.reference,
            "cursor_to": new.reference,
            "published_at": timestamp(new.published_at),
            "changes": [
                {
                    "change_id": f"{new.reference}/S1/{day}/close",
                    "kind": "correction",
                    "entity_id": "S1",
                    "day": day,
                    "field": "close",
                    "before": {k: bar[k] for k in ("close", "revision", "raw_digest")},
                    "after": {k: corrected[k] for k in ("close", "revision", "raw_digest")},
                    "affected_inputs": impact,
                }
            ],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        records = examples(run_demo(Path(directory)))
    if args.check:
        folder = Path(__file__).parent / "v1"
        for name, record in records.items():
            frozen = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
            # Python equates True and 1. Compare JSON types as well as field values.
            if json.dumps(frozen, sort_keys=True) != json.dumps(record, sort_keys=True):
                raise SystemExit(f"fixture mismatch: {name}")
            print(f"{name} OK")
    else:
        print(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
