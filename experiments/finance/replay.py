"""Offline rebuild from a fixed PDF snapshot, captured responses and optional readbacks."""

import argparse
import json
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path
from zoneinfo import ZoneInfo

from datax.reports.snapshot import commit, create, load, manifest

from . import supplement
from .archive import ORDERS, digest, read_series, require
from .capture import SHEETS
from .compare import compare_cells, compare_derived
from .fields import extras
from .statistics import summarize


def serialize(obj):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        ).encode()
        + b"\n"
    )


def observed_days(series):
    """Record transmitted and still-future event dates separately. No effective-time claim."""
    if not series.metadata:
        return {}
    instant = datetime.fromisoformat(series.metadata["observed_at"])
    observed = instant.astimezone(ZoneInfo("Asia/Shanghai")).date()
    dates, future = [], []
    for i, row in enumerate(series.extra):
        day = row.get("ENDDATE") or row.get("VARYDATE")
        if day is None:
            continue
        if date.fromisoformat(day) > observed:
            future.append({"date": day, "pointer": f"/data/records/{i}"})
        else:
            dates.append(day)
    return {
        **series.metadata,
        "data_from": min(dates, default=None),
        "data_to": max(dates, default=None),
        "future_dates_excluded": future,
    }


def firm(connections, symbol, bank, reports):
    audit = {}
    for provider, datasets in ORDERS.items():
        audit[provider] = {ds: connections[provider, ds].history() for ds in datasets}
    for ds in ("holders", "capital", "profile", "identity"):
        series = connections["cn", ds]
        audit["cn"][ds].update(rows=len(series.extra), **observed_days(series))
    profile = connections["cn", "identity"].extra
    if profile:
        require(
            all(
                src.legal_name == profile[0]["ORGNAME"] and src.company == profile[0]["SECNAME"]
                for src, _ in reports.values()
            ),
            "company identity disagrees",
        )
    return {"symbol": symbol, "bank": bank, "sources": audit}


def supplemental(result, header, connections, bank):
    day = header["effective"]
    for source in ORDERS:
        result["extras"].append(
            header | {"source": source, "fields": extras(connections, source, day, bank)}
        )
        for ds in [*SHEETS, "main"]:
            series = connections[source, ds]
            row = series.rows.get(day)
            item = header | {"source": source, "dataset": ds, "outcome": series.outcome}
            if row:
                item.update(
                    **row.packet,
                    notice=row.notice,
                    updated=row.updated,
                    report_source=row.report_source,
                    issue=row.issue,
                    pointer=row.pointer,
                    notice_matches=row.notice == header["disclosed"] if row.notice else None,
                )
            result["timing"].append(item)
    business = connections["em", "business"]
    for period, row in business.extra:
        if period != day:
            continue
        columns = row.fields
        income = columns["MAIN_BUSINESS_INCOME"]
        cost = columns["MAIN_BUSINESS_COST"]
        rate = columns["GROSS_RPOFIT_RATIO"]
        comparable = income is not None and income > 0 and cost is not None and rate is not None
        error = Decimal(income - cost) / income - rate if comparable else None
        result["business"].append(
            header
            | {
                "source": "em",
                "pointer": row.pointer,
                **row.packet,
                "category": columns["MAINOP_TYPE"],
                "segment_totals_verified": False,
                "industrial_gross_margin": "NOT_APPLICABLE" if bank else "unverified",
                "name": columns["ITEM_NAME"],
                "income": income,
                "cost": cost,
                "margin_ratio": rate,
                "unit": "元",
                "recomputed_minus_supplier_ratio": error,
                "bank": bank,
            }
        )


def emit(base, suffix, key, raw, hashes):
    name = key + suffix
    hashes[name] = digest(raw)
    create(base / name, raw)


def replay(parsed, network, output, year, banks, adjustments=None, quarters=None, trace=None):
    """Return the same bytes for the same inputs. Never refresh or modify an archive."""
    with localcontext(Context(prec=64, rounding=ROUND_HALF_UP)):
        return _replay(parsed, network, output, year, banks, adjustments, quarters, trace)


def _replay(parsed, network, output, year, banks, adjustments, quarters, trace):
    require(bool(adjustments) == bool(quarters), "supplements are a pair")
    metadata = manifest(parsed)
    pins = {"parsed": digest((parsed / "manifest").read_bytes())}
    companies = {}
    expected = {f"{year}FY", *(f"{year + 1}{kind}" for kind in ("Q1", "H1", "Q3"))}
    for info in metadata["documents"].values():
        if info["state"] != "primary":
            continue
        src = info["source"]
        if src["period"] not in expected:
            continue
        index = companies.setdefault(src["symbol"], {})
        require(src["period"] not in index, "multiple filings for one period")
        index[src["period"]] = info
    require(0 < len(companies) <= 7 and set(banks) <= companies.keys(), "unexpected sample")
    manual = supplement.indexed(adjustments, False, pins) if adjustments else {}
    bridges = supplement.indexed(quarters, True, pins) if quarters else {}
    calls, requests, history = {}, {}, []
    result = {k: [] for k in ("cells", "derived", "business", "extras", "timing")}
    for symbol, index in sorted(companies.items()):
        require(index.keys() == expected, "incomplete PDF panel")
        reports = {p: load(parsed, item) for p, item in index.items()}
        bank = symbol in banks
        connections = read_series(network, symbol, bank, year, requests, calls)
        history.append(firm(connections, symbol, bank, reports))
        for src, report in sorted(reports.values(), key=lambda pair: pair[0].effective):
            src.original()  # Verify file content, never parse or OCR.
            require(
                src.symbol == symbol and src.primary and all(report["identity"].values()),
                "unverified PDF",
            )
            header = {
                "symbol": src.symbol,
                "bank": bank,
                "company": src.company,
                "period": src.period,
                "document": src.document,
                "pdf_sha256": src.pdf_sha256,
                "effective": src.effective.isoformat(),
                "disclosed": src.disclosed_on.isoformat(),
            }
            extra = (
                supplement.prior(src, report, reports[f"{year}FY"][1], manual, bridges)
                if adjustments
                else None
            )
            cells = compare_cells(src, report, bank, connections, extra)
            result["cells"].extend(header | v for v in cells.values())
            derived = compare_derived(src, report, bank, connections, cells)
            result["derived"].extend(header | v for v in derived)
            supplemental(result, header, connections, bank)
    by_request = {}
    for file, call in calls.items():
        for request in call["requests"]:
            # A resumed SDK task may reuse the type lookup for the same symbol.
            first = calls[by_request.setdefault(request, file)]
            require(
                (first["source"], first["symbol"]) == (call["source"], call["symbol"]),
                "a response may only be shared by the same issuer and source",
            )
    require(
        {p.name for p in (network / "calls").glob("*.json")} == calls.keys()
        and {p.name for p in (network / "wire").iterdir()} == requests.keys(),
        "unaccounted network artifacts",
    )
    requests_blob = serialize({"requests": requests, "by_request": by_request, "calls": calls})
    pins["network"] = digest(requests_blob)
    require(not trace or pins["network"] == trace, "network fingerprint changed")
    summary = summarize(result, requests, by_request, calls)
    output.mkdir(mode=0o700)
    hashes = {}
    emit(output, ".json", "requests", requests_blob, hashes)
    emit(output, ".json", "history", serialize(history), hashes)
    emit(output, ".json", "summary", serialize(summary), hashes)
    for key, rows in result.items():
        emit(output, ".jsonl", key, b"".join(map(serialize, rows)), hashes)
    return commit(
        output,
        {
            "pins": pins,
            "schema": "finance.source-trial.v1",
            "files": hashes,
            "retrospective_only": True,
            "year": year,
            "banks": sorted(banks),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("parsed", "network", "output", "adjustments", "quarters"):
        parser.add_argument(
            "--" + key, type=Path, required=key in ("parsed", "network", "output")
        )
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--banks", nargs="*", required=True)
    parser.add_argument("--trace")
    args = parser.parse_args()
    print(replay(**vars(args)))


if __name__ == "__main__":
    main()
