"""Disjoint tallies. All rates can be reconstructed with the sample and route filters."""

from collections import Counter, defaultdict
from statistics import median

from .archive import ORDERS


def metrics(items, source, method):
    status = Counter()
    for row in items:
        value = row["source"][source]
        status[(value[method] if method else value)["status"]] += 1
    matches = status["equal"] + status["display_precision"]
    return {
        "denominator": sum(status.values()),
        "comparable": matches + status["unexplained"],
        "matched": matches,
        "status": status,
    }


def breakdown(items, source, method):
    return metrics(items, source, method) | {
        "companies": {
            k: metrics([r for r in items if r["symbol"] == k], source, method)
            for k in sorted({r["symbol"] for r in items})
        },
        "metrics": {
            k: metrics([r for r in items if r["metric"] == k], source, method)
            for k in sorted({r["metric"] for r in items})
        },
    }


def summarize(data, requests, by_request, calls):
    c = [r for r in data["cells"] if r["sample"] == "R4"]
    d = [r for r in data["derived"] if r["sample"] == "R4"]
    extra = [r for r in data["derived"] if r["sample"] == "supplement"]
    unique = {(r["symbol"], r["metric"], r["period_end"]) for r in c}
    result = {
        "samples": {k: Counter(r["sample"] for r in data[k]) for k in ("cells", "derived")},
        "distinct_input_keys": len(unique),
        "providers": {},
    }
    for source in ORDERS:
        wire = [r for key, r in requests.items() if calls[by_request[key]]["source"] == source]
        service = [a for a in calls.values() if a["source"] == source]
        durations = [a["ms"] for a in wire]
        subjects = set()
        periods = set()
        for row in c:
            if row["role"] == "current" and row["source"][source]["status"] in (
                "equal",
                "display_precision",
                "unexplained",
            ):
                subjects.add(row["symbol"])
                periods.add(row["document"])
        extras = defaultdict(Counter)
        for row in data["extras"]:
            if row["source"] == source:
                for metric, obs in row["fields"].items():
                    extras[metric][obs.get("issue", "non_null")] += 1
        timing = [entry for entry in data["timing"] if entry["source"] == source]
        result["providers"][source] = {
            "requests": {
                "count": len(wire),
                "http_ok": sum(a["status"] == 200 for a in wire),
                "bytes": sum(a.get("bytes", 0) for a in wire),
                "ms": round(sum(durations), 3),
                "median_ms": median(durations) if durations else None,
                "max_ms": max(durations, default=None),
                "tasks": Counter(a["outcome"] for a in service),
            },
            "companies": len(subjects),
            "reports": len(periods),
            "raw": breakdown(c, source, None),
            "current": breakdown([r for r in c if r["role"] == "current"], source, None),
            "comparison": breakdown([r for r in c if r["role"] == "comparison"], source, None),
            "direct": breakdown(d, source, "direct"),
            "recomputed": breakdown(d, source, "recomputed"),
            "added_comparison": metrics(
                [r for r in data["cells"] if r["sample"] == "supplement"], source, None
            ),
            "added_direct": metrics(extra, source, "direct"),
            "added_recomputed": metrics(extra, source, "recomputed"),
            "extras": extras,
            "timing": {
                "positions": len(timing),
                "dates": sum(bool(a.get("notice")) for a in timing),
                "updates": sum(bool(a.get("updated")) for a in timing),
                "same_day": sum(a.get("notice_matches") is True for a in timing),
            },
        }
    return result
