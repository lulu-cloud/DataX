"""Read-only search and reference expansion over one committed local snapshot."""

import re
from datetime import date
from pathlib import Path

from datax._objects import digest

from .layout import LEGACY
from .snapshot import check_cutoff, encode, load, manifest
from .source import compact

_LOCATOR = re.compile(
    r"([0-9]+)\.pdf#page=([1-9]\d*)"
    r"(?:&paragraph=([1-9]\d*)|&row=([1-9]\d*)(?:&column=([1-9]\d*))?)?"
)


def _index(items: list, n: int):
    if not 1 <= n <= len(items):
        raise LookupError("outside parsed range")
    return items[n - 1]


def _match(data: dict, term: str | None, section: str | None, limit: int) -> dict:
    needle = compact(term or "").casefold()
    heading = compact(section or "").casefold()
    if not needle and not heading or not 1 <= limit <= 100:
        raise ValueError("provide a term or section and a limit from 1 to 100")
    hits = []
    for p in data["passages"]:
        text = compact(p["text"]).casefold()
        title = compact(p["section"]).casefold()
        if heading not in title or needle not in text:
            continue
        # A count, not an assessment. A normalized offset is not a raw quote.
        hits.append({"count": text.count(needle) if needle else 0, **p})
    hits.sort(key=lambda h: (h["quality"] != "valid", -h["count"]))
    return {"matches": hits[:limit], "total": len(hits), "truncated": len(hits) > limit}


def _context(data: dict, ref: str, radius: int) -> list:
    if not 0 <= radius <= 8:
        raise ValueError("context radius outside 0..8")
    all_text = [
        p
        for p in data["passages"]
        if p["ref"] == ref
        or data["pages"][p["page"] - 1]["segments"][p["paragraph"] - 1]["kind"]
        not in ("margin", "footnote")
    ]
    for i, p in enumerate(all_text):
        if p["ref"] == ref:
            return all_text[max(i - radius, 0) : i + radius + 1]
    raise LookupError("unknown passage")


def _expand(src, data: dict, locator: str, raw_authorized: bool) -> dict:
    if raw_authorized is not True:
        raise PermissionError("raw source authorization required")
    m = _LOCATOR.fullmatch(locator)
    if not m or m[1] != src.document:
        raise ValueError("invalid or foreign locator")
    src.original()
    page = _index(data["pages"], int(m[2]))
    result = {
        "pdf": str(src.path),
        "url": src.url,
        "pdf_sha256": src.pdf_sha256,
        "page": page["page"],
        "size": page["size"],
        "quality": page["quality"],
    }
    if m[3]:
        segment = _index(page["segments"], int(m[3]))
        result.update(
            segment=segment, rows=page["rows"][segment["first"] - 1 : segment["last"]]
        )
    elif m[4]:
        y, cells = _index(page["rows"], int(m[4]))
        result.update(baseline=y, cells=cells)
        if m[5]:
            result["cell"] = _index(cells, int(m[5]))
    else:
        result["parsed_page"] = page
    return result


def query(
    parsed: Path,
    *,
    cutoff: date,
    retrospective: bool = False,
    symbol: str | None = None,
    document: str | None = None,
    outline: bool = False,
    facts: bool = False,
    term: str | None = None,
    section: str | None = None,
    limit: int = 10,
    context: str | None = None,
    radius: int = 2,
    locate: str | None = None,
    raw_authorized: bool = False,
) -> dict:
    if retrospective is not True:
        raise PermissionError("only retrospective reads are supported")
    check_cutoff(cutoff)
    m = manifest(parsed, audit=True)
    entries = {
        k: v
        for k, v in m["documents"].items()
        if v["source"]["disclosed_on"] <= cutoff.isoformat()
        and (symbol is None or v["source"]["symbol"] == symbol)
        and (document is None or k == document)
    }
    result = {
        "snapshot": digest(encode(m)),
        "legacy_audit_only": m["parser"] in LEGACY,
        "retrospective_only": True,
        "cutoff": cutoff.isoformat(),
    }
    if not any([outline, facts, context, locate, term is not None, section is not None]):
        result["documents"] = [
            {
                **{k: v for k, v in item["source"].items() if k not in {"path", "url"}},
                "state": item["state"],
                "facts": item["facts"],
                "quality": item["quality"],
                "skipped": item["skipped"],
            }
            for item in entries.values()
        ]
        return result
    if not document or document not in entries:
        raise LookupError("specify a visible document")
    src, data = load(parsed, entries[document])
    result.update(
        document=document,
        state=data["state"],
        parser=data["parser"],
        pdf_sha256=src.pdf_sha256,
        source_object=entries[document]["sha256"],
    )
    if data["parser"] != m["parser"] or src.document != document:
        raise ValueError("document or parser mismatch")
    if locate:
        result["origin"] = _expand(src, data, locate, raw_authorized)
    elif m["parser"] in LEGACY:
        raise LookupError("legacy snapshot for raw position audit only; re-parse to query")
    elif data["state"] != "primary":
        raise LookupError("not an identity-verified primary; raw audit only")
    elif facts:
        result.update({key: data[key] for key in ("facts", "rules", "cells", "issues")})
    elif outline:
        result["outline"] = data["outline"]
    elif context:
        result["context"] = _context(data, context, radius)
    else:
        result.update(_match(data, term, section, limit))
    return result
