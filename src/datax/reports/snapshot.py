"""Build and export immutable offline snapshots. The commit marker is written last."""

import gzip
import json
import os
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from time import perf_counter
from zoneinfo import ZoneInfo

from datax._objects import IntegrityError, archive, digest, sync_directory, verified
from datax.report_market import Market

from .finance import financials
from .layout import DPI, LEGACY, PARSER, SPARSE, parse, vision
from .source import Source, sources

EXCHANGE = "research.report.v1"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _ordered(*times: str) -> None:
    stamps = [datetime.fromisoformat(value) for value in times]
    if any(value.utcoffset() is None for value in stamps) or stamps != sorted(stamps):
        raise ValueError("report processing clock moved backwards or missing offset")


def check_cutoff(cutoff: date) -> None:
    if type(cutoff) is not date or cutoff > datetime.now(ZoneInfo("Asia/Shanghai")).date():
        raise ValueError("invalid or future cutoff")


def encode(obj: object) -> bytes:
    return json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    ).encode()


def create(path: Path, raw: bytes) -> None:
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def commit(root: Path, metadata: dict) -> str:
    raw = encode(metadata)
    create(root / "manifest", raw)
    sha = digest(raw)
    sync_directory(root)
    create(root / "COMMIT", sha.encode())
    sync_directory(root)
    return sha


def manifest(root: Path, *, audit: bool = False) -> dict:
    raw = (root / "manifest").read_bytes()
    if digest(raw) != (root / "COMMIT").read_text():
        raise IntegrityError("incomplete or changed manifest")
    m = json.loads(raw)
    supported = {PARSER, *LEGACY} if audit else {PARSER}
    if m["schema"] != "reports.local.v1" or m["parser"] not in supported:
        raise IntegrityError("unsupported local parse version")
    for item in m["documents"].values():
        _ordered(item["observed_at"], item["available_at"], m["published_at"])
    return m


def load(root: Path, item: dict) -> tuple[Source, dict]:
    raw = verified(root / "objects", item["sha256"])
    data = json.loads(gzip.decompress(raw))
    src = Source.model_validate(data["source"])
    if any(data[k] != item[k] for k in ("source", "state", "observed_at", "available_at")):
        raise IntegrityError("source or quality changed")
    return src, data


def process(src: Source, binary: Path | None, budget: int) -> tuple[dict, dict]:
    before = perf_counter()
    source = src.model_dump(mode="json")
    started = now()
    check_cutoff(src.disclosed_on)
    data = parse(src, src.original(), binary, budget)
    if not src.primary:
        state = "supplement_only"
    elif not all(data["identity"].values()):
        state = "identity_unverified"
    elif data["skipped"]:
        state = "incomplete"
    else:
        state = "primary"
    if state == "primary":
        data.update(financials(src, data["pages"]))
    data.update(source=source, state=state, observed_at=started, available_at=now())
    _ordered(started, data["available_at"])
    pages = data["pages"]
    ocr = [p["ocr"] for p in pages if p["ocr"]]
    summary = {
        "source": source,
        "bytes": data["bytes"],
        "observed_at": started,
        "state": state,
        "available_at": data["available_at"],
        "identity": data["identity"],
        "quality": dict(Counter(p["quality"] for p in pages)),
        "skipped": data["skipped"],
        "warnings": sum(p["warning_count"] for p in pages),
        "characters": sum(p["characters"] for p in pages),
        "replacement_count": sum(p["replacement_count"] for p in pages),
        "actualtext_mismatches": sum(p["actualtext_mismatch"] for p in pages),
        "image_pages": sum(bool(p["images"]) for p in pages),
        "ocr_pages": len(ocr),
        "ocr_text": sum(bool(o.get("lines")) for o in ocr),
        "ocr_errors": sum("failure" in o for o in ocr),
        "outline": len(data["outline"]),
        "passages": len(data["passages"]),
        "facts": len(data.get("facts", [])),
        "issues": data.get("issues", {}),
        "elapsed_ms": round((perf_counter() - before) * 1000),
    }
    return data, summary


def ingest(
    index: Path,
    output: Path,
    *,
    archive_authorized: bool = False,
    ocr: bool = False,
    appendix_budget: int = 1,
    document: str | None = None,
) -> dict:
    if archive_authorized is not True:
        raise PermissionError("local PDF and derived archive authorization required")
    if not 0 <= appendix_budget <= 5:
        raise ValueError("supplemental OCR budget must be 0..5 pages per PDF")
    raw = index.read_bytes()
    selected = [s for s in sources(raw) if document is None or s.document == document]
    if not selected:
        raise ValueError("unknown document")
    output.mkdir(mode=0o700, parents=True)
    objects = output / "objects"
    objects.mkdir(mode=0o700)
    documents = {}
    with vision(ocr) as binary:
        for src in selected:
            data, entry = process(src, binary, appendix_budget)
            obj = gzip.compress(encode(data), compresslevel=3, mtime=0)
            sha = digest(obj)
            archive(objects, sha, obj)
            documents[src.document] = {"sha256": sha, **entry}
            del data
    sync_directory(objects)
    published = now()
    for entry in documents.values():
        _ordered(entry["observed_at"], entry["available_at"], published)
    sha = commit(
        output,
        {
            "schema": "reports.local.v1",
            "index_sha256": digest(raw),
            "parser": PARSER,
            "storage": "local_research_only",
            "historical_availability": "unknown",
            "params": {
                "sparse_below": SPARSE,
                "ocr": "Vision" if ocr else None,
                "supplemental_budget": appendix_budget,
                "dpi": DPI,
            },
            "documents": documents,
            "published_at": published,
        },
    )
    return {
        "manifest_sha256": sha,
        "documents": len(documents),
        "states": dict(Counter(d["state"] for d in documents.values())),
    }


def export(
    parsed: Path,
    output: Path,
    *,
    cutoff: date,
    retrospective: bool = False,
    market: Path | None = None,
    json_symbols: tuple = (),
    document: str | None = None,
) -> dict:
    if retrospective is not True:
        raise PermissionError("only retrospective exports are supported")
    check_cutoff(cutoff)
    catalog = manifest(parsed)
    selected = {
        k: v
        for k, v in catalog["documents"].items()
        if v["state"] == "primary"
        and (document is None or k == document)
        and v["source"]["disclosed_on"] <= cutoff.isoformat()
    }
    if not selected:
        raise ValueError("no verified primary disclosed by cutoff")
    output.mkdir(mode=0o700, parents=True)
    markets = {}
    entries = {}
    for key, entry in selected.items():
        src, data = load(parsed, entry)
        if src.document != key or data["parser"] != PARSER:
            raise IntegrityError("document or parser mismatch")
        src.original()  # check the retained original before publishing any locator
        symbol = src.symbol
        if symbol not in markets:
            name = symbol + (".json" if symbol in json_symbols else "_daily.csv")
            path = market / name if market else None
            markets[symbol] = Market.read(path, symbol) if path and path.is_file() else None
        view = markets[symbol]
        result = {
            "schema": EXCHANGE,
            "symbol": symbol,
            "company": src.company,
            "document": key,
            "period": src.period,
            "effective_on": src.effective.isoformat(),
            "disclosed_on": src.disclosed_on.isoformat(),
            "cutoff": cutoff.isoformat(),
            "pdf_sha256": src.pdf_sha256,
            "parser": data["parser"],
            "available_at": data["available_at"],
            "retrospective_only": True,
            "outline": data["outline"],
            "passages": data["passages"],
            "facts": data["facts"],
            "market": view.at(src.disclosed_on, cutoff) if view else None,
        }
        result["published_at"] = now()
        _ordered(
            data["observed_at"],
            data["available_at"],
            catalog["published_at"],
            result["published_at"],
        )
        if view:
            prices = result["market"]
            _ordered(
                catalog["published_at"],
                prices["imported_at"],
                prices["computed_at"],
                result["published_at"],
            )
        raw = encode(result)
        create(output / f"{key}.json", raw)
        entries[key] = {
            "sha256": digest(raw),
            "source_object": entry["sha256"],
            "market": "attached" if view else "not_provided_or_missing",
        }
    commit_hash = commit(
        output,
        {
            "schema": "reports.exchange.v1",
            "cutoff": cutoff.isoformat(),
            "parsed_manifest_sha256": digest(encode(catalog)),
            "documents": entries,
        },
    )
    return {"manifest_sha256": commit_hash, "documents": entries}
