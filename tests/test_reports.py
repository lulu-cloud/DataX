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
from datax.reports.snapshot import encode, export, ingest, manifest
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


def test_pdf_actualtext_cannot_override_visible_glyphs():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 95), "VISIBLE ORIGINAL WORDS " * 3)
        stream = page.get_contents()[0]
        doc.update_stream(
            stream,
            b"/Span << /ActualText (FAKE 999,888) >> BDC\n"
            + doc.xref_stream(stream)
            + b"\nEMC",
        )
        page = doc.reload_page(page)
        assert "FAKE" in page.get_text()
        checked = layout.inspect(page, None)
        assert checked["quality"] == "insufficient"
        assert checked["actualtext_mismatch"] is True
        assert "VISIBLE ORIGINAL" in checked["rows"][0][1][0][2]
        assert "FAKE" not in str(checked["rows"])


@pytest.mark.parametrize(
    "times",
    [
        ["04:04", "04:03", "04:02", "04:01"],  # observed > available
        ["04:01", "04:04", "04:03", "04:05"],  # available > snapshot
        ["04:01", "04:02", "04:05", "04:04"],  # snapshot > export
    ],
)
def test_clock_rollback_prevents_commit(tmp_path, index, monkeypatch, times):
    from datax.reports import snapshot

    clock = iter(f"2025-01-01T{t}:00+00:00" for t in times)
    monkeypatch.setattr(snapshot, "now", lambda: next(clock))
    parsed = tmp_path / "parsed2"
    out = tmp_path / "new"
    with pytest.raises(ValueError, match="clock"):
        ingest(index, parsed, archive_authorized=True)
        export(parsed, out, **DOC)
    assert (parsed / "COMMIT").exists() == (times[0] <= times[1] <= times[2])
    assert not (out / "COMMIT").exists()


def test_future_input_and_consistent_cutoff(index, parsed, tmp_path):
    metadata = json.loads(index.read_bytes())[0]
    metadata["disclosed_on"] = "2099-01-01"
    index.write_bytes(encode([metadata]))
    with pytest.raises(ValueError, match="future"):
        ingest(index, tmp_path / "future", archive_authorized=True)
    with pytest.raises(ValueError, match="future"):
        query(parsed, retrospective=True, cutoff=date.max)
    with pytest.raises(ValueError, match="future"):
        export(parsed, tmp_path / "future-out", retrospective=True, cutoff=date.max)


def test_exchange_must_follow_market_computation(parsed, tmp_path, monkeypatch):
    from datax.reports import snapshot

    class ClockMismatch:
        def at(self, *args):
            return {
                "imported_at": "2099-01-01T00:00:00Z",
                "computed_at": "2099-01-01T00:00:01Z",
            }

    monkeypatch.setattr(snapshot.Market, "read", lambda *args: ClockMismatch())
    (tmp_path / "609999.SH_daily.csv").touch()
    with pytest.raises(ValueError, match="clock"):
        export(parsed, tmp_path / "out", market=tmp_path, **DOC)
    assert not (tmp_path / "out" / "COMMIT").exists()


def test_wrapped_table_comment_stays_searchable_but_needs_context(index, tmp_path):
    meta = json.loads(index.read_bytes())
    path = Path(meta[0]["path"])
    with pymupdf.open(path) as doc:
        page = doc[0]
        for x, y, text in [
            (335, 585, "主要系提前收取客户"),
            (60, 592, "其他应付款"),
            (240, 592, "56.78"),
            (335, 599, "定金增加了若干万元。"),
        ]:
            page.insert_text((x, y), text, fontname="china-s", fontsize=10)
        doc.saveIncr()
    meta[0]["pdf_sha256"] = digest(path.read_bytes())
    index.write_bytes(encode(meta))
    parsed = tmp_path / "parsed"
    ingest(index, parsed, archive_authorized=True)
    (hit,) = query(parsed, term="定金增加", **DOC)["matches"]
    assert hit["quality"] == "insufficient"
    nearby = query(parsed, context=hit["ref"], radius=2, **DOC)["context"]
    assert nearby[0]["text"] == "主要系提前收取客户"
    assert "56.78" in nearby[1]["text"] and "56.78" not in hit["text"]
    origin = query(parsed, locate=hit["locator"], raw_authorized=True, **DOC)["origin"]
    assert origin["segment"]["continuation"]
    out = tmp_path / "out"
    export(parsed, out, **DOC)
    data = json.loads((out / (DOCUMENT + ".json")).read_bytes())
    expected = {k: v for k, v in hit.items() if k != "count"}
    assert expected in data["passages"]


@pytest.mark.parametrize(
    "old_version",
    [
        "pymupdf-1.28.2.layout2",
        "pymupdf-1.28.2.layout3",
        "pymupdf-1.28.2.layout4",
        "pymupdf-1.28.2.layout5",
        "pymupdf-1.28.2.layout6",
        "pymupdf-1.28.2.layout7",
        "pymupdf-1.28.2.layout8",
        "pymupdf-1.28.2.layout9",
    ],
)
def test_legacy_snapshot_for_locating_archived_sources(parsed, tmp_path, old_version):
    import gzip

    meta = manifest(parsed)
    item = meta["documents"][DOCUMENT]
    raw = (parsed / "objects" / item["sha256"]).read_bytes()
    obj = json.loads(gzip.decompress(raw))
    obj["parser"] = meta["parser"] = old_version
    old = gzip.compress(encode(obj))
    item["sha256"] = digest(old)
    (parsed / "objects" / digest(old)).write_bytes(old)
    (parsed / "manifest").write_bytes(encode(meta))
    (parsed / "COMMIT").write_text(digest(encode(meta)))
    assert query(parsed, locate="90001.pdf#page=1", raw_authorized=True, **DOC)[
        "legacy_audit_only"
    ]
    with pytest.raises(LookupError, match="legacy"):
        query(parsed, facts=True, **DOC)
    with pytest.raises(IntegrityError):
        export(parsed, tmp_path / "out", **DOC)


@pytest.mark.parametrize(
    "x,y,size",
    [
        (363.15, 300, 6),  # separate text block, unflagged superscript
        (363.15, 300, 11),  # raised but not reduced
        (363.15, 304, 6),  # reduced but same baseline
        (363.15, 307, 7),  # subscript
        (488.15, 300, 6),  # prior year
    ],
)
def test_displaced_or_reduced_digit_must_not_extend_amount(index, tmp_path, x, y, size):
    meta = json.loads(index.read_bytes())
    path = Path(meta[0]["path"])
    with pymupdf.open(path) as doc:
        page = doc[0]
        page.insert_text((x, y), "1", fontname="helv", fontsize=size)
        page.insert_text((247.15, 188), "1", fontname="helv", fontsize=6)
        doc.saveIncr()
    meta[0]["pdf_sha256"] = digest(path.read_bytes())
    index.write_bytes(encode(meta))
    parsed = tmp_path / "parsed"
    ingest(index, parsed, archive_authorized=True)
    out = tmp_path / "out"
    export(parsed, out, **DOC)
    payload = json.loads((out / (DOCUMENT + ".json")).read_bytes())
    metrics = {f["metric"] for f in payload["facts"]}
    assert not {"revenue", "revenue_yoy", "gross_margin", "gross_margin_delta"} & metrics
    assert {p["quality"] for p in payload["passages"] if "原材料" in p["text"]} == {
        "insufficient"
    }


@pytest.mark.parametrize("separate", [True, False])
@pytest.mark.parametrize("rise", [2, 3, 3.5, 4, 4.5, 5])
@pytest.mark.parametrize(
    "metric,comparison,x,y,amount",
    [
        ("revenue", 0, 330, 304, "120"),
        ("revenue", 0, 330, 304, "120.00"),
        ("revenue", 1, 455, 304, "100.00"),
        ("cost", 0, 330, 332, "90.00"),
        ("profit", 0, 330, 388, "15.00"),
    ],
)
def test_marker_near_entire_or_fractional_amount(
    index, tmp_path, metric, comparison, x, y, amount, rise, separate
):
    # Generate visual superscripts, with/without intervening unrelated text.
    # A 5pt displacement falls outside the native row clustering threshold.
    meta = json.loads(index.read_bytes())
    path = Path(meta[0]["path"])
    with pymupdf.open(path) as doc:
        page = doc[0]
        page.add_redact_annot((x, y - 11, x + 34, y + 1))
        page.apply_redactions()
        page.insert_text((x, y), amount, fontsize=11, fontname="helv")
        if separate:
            page.insert_text((64, 704), "appendix", fontsize=11, fontname="helv")
        right = x + pymupdf.get_text_length(amount, fontsize=11, fontname="helv")
        page.insert_text((right + 0.12, y - rise), "1", fontsize=6, fontname="helv")
        doc.saveIncr()
    meta[0]["pdf_sha256"] = digest(path.read_bytes())
    index.write_bytes(encode(meta))
    parsed = tmp_path / "parsed"
    ingest(index, parsed, archive_authorized=True)
    result = query(parsed, facts=True, **DOC)
    pair = result["cells"].get(metric)
    if rise < 4.75:
        assert not pair
    elif pair:
        assert pair[comparison]["raw"] == amount


@pytest.mark.parametrize("tail", ["（万元）", "（美元）", "（%）", "同比增长率", ""])
def test_vertical_label_suffix_in_same_box_as_aligned_amount(index, tmp_path, tail):
    meta = json.loads(index.read_bytes())
    path = Path(meta[0]["path"])
    with pymupdf.open(path) as doc:
        page = doc[0]
        page.add_redact_annot((40, 230, 560, 550))
        page.apply_redactions()
        for y, row in (
            (248, ["单位：元"]),
            (276, ["项目", "2023年度", "2022年度"]),
            (304, ["归属于母公司股东的净利润", "150", "100"]),
            (317, [tail]),
            (332, ["营业成本", "90", "70"]),
        ):
            for j, field in enumerate(row):
                if field:
                    page.insert_text(
                        ((60, 330, 455)[j], y), field, fontname="china-s", fontsize=11
                    )
        for y in (258, 288, 320, 344):
            page.draw_line((50, y), (540, y))
        for x in (50, 212, 405, 540):
            page.draw_line((x, 258), (x, 344))
        doc.saveIncr()
    meta[0]["pdf_sha256"] = digest(path.read_bytes())
    index.write_bytes(encode(meta))
    parsed = tmp_path / "parsed"
    ingest(index, parsed, archive_authorized=True)
    out = tmp_path / "out"
    export(parsed, out, **DOC)
    packet = json.loads((out / (DOCUMENT + ".json")).read_bytes())
    metrics = {f["metric"]: f["value"] for f in packet["facts"]}
    if tail:
        assert "profit" not in metrics and "profit_yoy" not in metrics
        local = query(parsed, facts=True, **DOC)
        assert "ambiguous_label_continuation" in local["issues"].values()
    else:
        assert metrics["profit"] == "150" and metrics["profit_yoy"] == "50.000000"
    if tail == "（美元）":
        # The inherited currency cannot be trusted for later rows either.
        assert "cost" not in metrics
    else:
        assert metrics["cost"] == "90"
