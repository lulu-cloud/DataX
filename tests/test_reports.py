"""End-to-end synthetic PDF, provenance, permission and disclosure boundaries."""

import json
from datetime import date, timedelta
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from datax._objects import IntegrityError, digest
from datax.reports import layout
from datax.reports.demo import CUTOFF, DOCUMENT, synthetic
from datax.reports.query import query
from datax.reports.snapshot import encode, export, ingest
from datax.reports.source import Source, sources

SCOPE = {"cutoff": CUTOFF, "retrospective": True}
DOC = {**SCOPE, "document": DOCUMENT}


@pytest.fixture
def index(tmp_path):
    return synthetic(tmp_path)


@pytest.fixture
def parsed(index, tmp_path):
    output = tmp_path / "parsed"
    receipt = ingest(index, output, archive_authorized=True)
    assert receipt["states"] == {"primary": 1}
    assert receipt["manifest_sha256"] == digest((output / "manifest").read_bytes())
    return output


def test_search_section_context_raw_and_publication(parsed, tmp_path):
    docs = query(parsed, symbol="609999.SH", **SCOPE)["documents"]
    assert len(docs) == 1 and "path" not in docs[0] and docs[0]["period"] == "2023FY"
    assert query(parsed, symbol="000000.SZ", **SCOPE)["documents"] == []
    hits = query(parsed, term="原 材料", section="管理层", **DOC)
    assert hits["total"] == 1 and not hits["truncated"]
    hit = hits["matches"][0]
    assert "原材料成本上升" in hit["text"] and hit["quality"] == "valid"
    context = query(parsed, context=hit["ref"], radius=1, **DOC)["context"]
    assert context[1] == {k: v for k, v in hit.items() if k != "count"}
    assert "交货周期" in context[0]["text"]
    outline = query(parsed, outline=True, **DOC)["outline"]
    assert any(h["page"] == 1 and "管理层" in h["section"] for h in outline)
    assert query(parsed, term="不存在的关键字", **DOC)["total"] == 0
    assert query(parsed, section="管理层", limit=1, **DOC)["truncated"]
    result = query(parsed, facts=True, **DOC)
    facts = {f["metric"]: f for f in result["facts"]}
    # Parent-only revenue 99 in the next table must not replace group revenue.
    assert facts["revenue"]["value"] == "1200000"
    assert facts["revenue_yoy"]["value"] == "20.000000"
    assert facts["gross_margin_delta"]["value"] == "-5.000000"
    assert facts["gross_margin_delta"]["unit"] == "百分点"
    assert len(set(facts["gross_margin_delta"]["lineage"])) == 4
    assert facts["net_margin"]["value"] == "15.000000"
    origin = query(parsed, locate=facts["revenue"]["locator"], raw_authorized=True, **DOC)
    assert origin["origin"]["cell"][2] == "120"
    assert result["cells"]["revenue"][0]["unit"] == "万元"
    for link in result["cells"]["revenue"][0]["headers"]:
        assert "cells" in query(parsed, locate=link, raw_authorized=True, **DOC)["origin"]
    raw_hit = query(parsed, locate=hit["locator"], raw_authorized=True, **DOC)["origin"]
    assert raw_hit["segment"]["text"] == hit["text"]
    target = tmp_path / "exchange"
    info = export(parsed, target, market=tmp_path / "empty", **DOC)
    raw = (target / (DOCUMENT + ".json")).read_bytes()
    assert info["documents"][DOCUMENT]["sha256"] == digest(raw)
    assert str(tmp_path).encode() not in raw
    payload = json.loads(raw)
    assert payload["schema"] == "research.report.v1"
    assert payload["market"] is None and payload["retrospective_only"] is True
    assert payload["available_at"] <= payload["published_at"]
    assert payload["effective_on"] == "2023-12-31"
    assert payload["disclosed_on"] == payload["cutoff"] == CUTOFF.isoformat()
    assert payload["facts"] == result["facts"]
    assert all(f["locator"] in f["lineage"] for f in payload["facts"])
    with pytest.raises(FileExistsError):
        export(parsed, target, **DOC)


def test_publication_permission_clock_and_query_boundaries(parsed, index, tmp_path):
    before = CUTOFF - timedelta(days=1)
    early = {**DOC, "cutoff": before}
    no_export = tmp_path / "future"
    assert not query(parsed, **early)["documents"]
    with pytest.raises(LookupError):
        query(parsed, facts=True, **early)
    with pytest.raises(ValueError):
        export(parsed, no_export, **early)
    with pytest.raises(ValueError):
        export(parsed, no_export, cutoff=date.max, retrospective=True)
    with pytest.raises(PermissionError):
        export(parsed, no_export, cutoff=CUTOFF)
    with pytest.raises(PermissionError):
        query(parsed, cutoff=CUTOFF)
    with pytest.raises(PermissionError):
        ingest(index, no_export)
    with pytest.raises(PermissionError):
        query(parsed, locate=f"{DOCUMENT}.pdf#page=1", **DOC)
    with pytest.raises(ValueError):
        query(parsed, locate="123.pdf#page=1", raw_authorized=True, **DOC)
    with pytest.raises(LookupError):
        query(
            parsed, locate=f"{DOCUMENT}.pdf#page=1&row=1&column=999", raw_authorized=True, **DOC
        )
    with pytest.raises(LookupError):
        query(parsed, context="unknown", **DOC)
    with pytest.raises(ValueError):
        query(parsed, term=" ", **DOC)
    assert not no_export.exists()


def test_immutable_versions_and_original_recheck(parsed, tmp_path, index):
    original = tmp_path / "synthetic.pdf"
    with pytest.raises(FileExistsError):
        ingest(index, parsed, archive_authorized=True)
    original.write_bytes(original.read_bytes() + b"changed")
    # A published parse is still readable. No raw expansion or new export without
    # rechecking the retained source, no silent reparse.
    assert query(parsed, facts=True, **DOC)["facts"]
    with pytest.raises(IntegrityError):
        query(parsed, locate=f"{DOCUMENT}.pdf#page=1", raw_authorized=True, **DOC)
    with pytest.raises(IntegrityError):
        export(parsed, tmp_path / "exchange", **DOC)
    assert not (tmp_path / "exchange" / "COMMIT").exists()
    with pytest.raises(IntegrityError):
        ingest(index, tmp_path / "next", archive_authorized=True)
    assert not (tmp_path / "next" / "COMMIT").exists()
    item = next((parsed / "objects").iterdir())
    item.write_bytes(b"damaged")
    with pytest.raises(IntegrityError):
        query(parsed, outline=True, **DOC)
    (parsed / "manifest").write_bytes(b"{}")
    with pytest.raises(IntegrityError):
        query(parsed, **DOC)


@pytest.mark.parametrize(
    "changes,state",
    [
        ({"symbol": "609998.SH"}, "identity_unverified"),
        ({"legal_name": "另一家股份有限公司"}, "identity_unverified"),
        ({"company": "其他简称"}, "identity_unverified"),
        ({"period": "2022FY"}, "identity_unverified"),
        ({"kind": "摘要"}, "supplement_only"),
        ({"period": "unknown", "kind": "审计"}, "supplement_only"),
    ],
)
def test_ineligible_document_never_exchanged(index, tmp_path, changes, state):
    candidate = json.loads(index.read_bytes())[0] | changes
    index.write_bytes(encode([candidate]))
    parsed = tmp_path / "parsed"
    receipt = ingest(index, parsed, archive_authorized=True)
    assert receipt["states"] == {state: 1}
    assert query(parsed, **SCOPE)["documents"][0]["facts"] == 0
    with pytest.raises(LookupError):
        query(parsed, facts=True, **DOC)
    with pytest.raises(ValueError):
        export(parsed, tmp_path / "out", **DOC)


def test_manifest_inputs(index, tmp_path):
    candidate = json.loads(index.read_bytes())[0]
    for change in [
        {"document": "../other"},
        {"symbol": "609999.SZ"},
        {"disclosed_on": "2023-01-01"},
        {"period": "unknown"},
        {"path": "relative.pdf"},
    ]:
        with pytest.raises(ValidationError):
            Source.model_validate(candidate | change)
    with pytest.raises(ValueError):
        sources(encode([candidate, candidate]))
    with pytest.raises(ValueError):
        sources(encode([candidate, candidate | {"document": "2"}]))
    index.write_bytes(encode([candidate | {"pages": 4}]))
    with pytest.raises(IntegrityError):
        ingest(index, tmp_path / "out", archive_authorized=True)


def test_mixed_page_ocr_is_optional_untrusted_and_bounded(monkeypatch, index, tmp_path):
    src = sources(index.read_bytes())[0]
    calls = []

    def fake(page, binary):
        calls.append(page.number)
        return {"lines": [{"text": "营业收入 999999 OCR"}]}

    monkeypatch.setattr(layout, "recognize", fake)
    with pymupdf.open(src.path) as doc:
        doc.new_page()
        doc.new_page()
        raw = doc.tobytes()
    src = src.model_copy(update={"pages": 3})
    parsed = layout.parse(src, raw, Path("offline"), 1)
    assert calls == [1, 2]
    assert all(p["quality"] == "insufficient" and p["ocr"] for p in parsed["pages"][1:])
    assert all("999999 OCR" not in p["text"] for p in parsed["passages"])
    assert all(p["page"] == 1 for p in parsed["passages"])
    calls.clear()
    layout.parse(src.model_copy(update={"kind": "审计"}), raw, Path("offline"), 1)
    assert calls == [1]
    assert Path(layout.__file__).with_name("vision.swift").is_file()


def test_ocr_error_is_recorded_not_promoted(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        inspected = layout.inspect(page, tmp_path / "missing")
    assert inspected["ocr"]["failure"] == "FileNotFoundError"
    assert inspected["quality"] == "insufficient"


def test_warning_storm_stops_early(monkeypatch, index):
    src = sources(index.read_bytes())[0]
    with pymupdf.open(src.path) as doc:
        doc.new_page()
        raw = doc.tobytes()
    original = layout.inspect

    def inspect(page, binary):
        return original(page, binary) | {"warning_count": 1000, "quality": "insufficient"}

    monkeypatch.setattr(layout, "inspect", inspect)
    result = layout.parse(src.model_copy(update={"pages": 2}), raw, None, 0)
    assert result["skipped"] == 1 and len(result["pages"]) == 1
