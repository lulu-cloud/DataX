"""Local extraction. Page, row, cell and paragraph numbers are always one-based."""

import json
import platform
import re
import subprocess
from collections import deque
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf as pdf

from datax._objects import IntegrityError

from .source import Source, compact

LEGACY = frozenset(f"pymupdf-1.28.2.layout{i}" for i in range(2, 10))
PARSER = f"pymupdf-{pdf.VersionBind}.layout10"
DPI = 144
SPARSE = 50
TITLE = re.compile(
    r"^(第[一二三四五六七八九十百\d]+[章节篇部]|[一二三四五六七八九十]+、"
    r"|[（(][一二三四五六七八九十]+[）)]|\d+[\.)、]\D)"
)
STOP = re.compile(r"[；。！？：:;][”）]?$")
SPLIT = 960
NUMBERED_YEAR = re.compile(r"^([1-9]\d?(?:\.\d{1,2}){1,3})(?=20\d\d年)")


@contextmanager
def vision(enabled: bool):
    if not enabled:
        yield None
        return
    if platform.system() != "Darwin":
        raise RuntimeError("Vision OCR requires macOS")
    with TemporaryDirectory() as tmp:
        binary = Path(tmp) / "vision"
        subprocess.run(
            ["swiftc", Path(__file__).with_name("vision.swift"), "-o", binary],
            check=True,
            timeout=120,
        )
        yield binary


def recognize(page: pdf.Page, binary: Path) -> dict:
    # The OCR worker receives pixels, has no API credentials and cannot choose a path.
    if page.rect.get_area() * (DPI / 72) ** 2 > 12_000_000:
        return {"failure": "raster_budget"}
    try:
        png = page.get_pixmap(dpi=DPI, alpha=False).tobytes("png")
        run = subprocess.run([binary], input=png, capture_output=True, timeout=90, check=True)
        data = json.loads(run.stdout)
        return {"engine": "Vision", "os": platform.mac_ver()[0], "dpi": DPI, **data}
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
        return {"failure": type(e).__name__}


def _raised_digit(spans: list) -> bool:
    """Superscript flags can disappear at a PDF text block boundary.

    Retain the original text and flag the whole baseline for inspection. Never
    strip a suspected footnote to guess a value (it may be a decimal digit).
    """
    for _, _, _, _, text, flags in spans:
        if re.search(r"[⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]", text) or (
            flags & pdf.TEXT_FONT_SUPERSCRIPT and re.search(r"\d", text)
        ):
            return True
    for left, right in zip(spans, spans[1:], strict=False):
        y1, _, end, size1, first, _ = left
        y2, start, _, size2, last, _ = right
        if start - end > max(2, size1 / 2, size2 / 2):
            continue
        if not (compact(first)[-1].isdigit() or compact(last)[0].isdigit()):
            continue
        if abs(y1 - y2) > 1 or min(size1, size2) < 0.85 * max(size1, size2):
            return True
    return False


def rows(text_page: pdf.TextPage, markers: list[int] | None = None) -> list:
    """MuPDF sometimes splits a financial row into a block per column."""
    blocks = text_page.extractDICT()["blocks"]
    spans = sorted(
        (s["origin"][1], s["bbox"][0], s["bbox"][2], s["size"], s["text"], s["flags"])
        for block in blocks
        if block["type"] == 0
        for line in block["lines"]
        for s in line["spans"]
        if s["text"].strip()
    )
    groups = []
    for s in spans:
        if groups and s[0] - groups[-1][0][0] < 4.75:
            groups[-1].append(s)
        else:
            groups.append([s])
    output = []
    for group in groups:
        cells = []
        ordered = sorted(group, key=lambda span: span[1])
        if markers is not None and _raised_digit(ordered):
            markers.append(len(output) + 1)
        for _, left, right, size, text, _ in ordered:
            if cells and left - cells[-1][1] < max(2, size / 2):
                cells[-1][1] = max(cells[-1][1], right)
                cells[-1][2] += text
            else:
                cells.append([left, right, text])
        output.append(
            [round(group[0][0], 2), [[round(x, 2), round(r, 2), text] for x, r, text in cells]]
        )
    return output


def inspect(page: pdf.Page, binary: Path | None) -> dict:
    n = page.number + 1
    pdf.TOOLS.reset_mupdf_warnings()
    errors = []
    content, images = [], []
    markers = []
    disagreement = False
    try:
        # /ActualText is an accessibility replacement. Some tagged PDFs reuse
        # unrelated numbers from a different physical page without warnings.
        glyphs = page.get_textpage(flags=pdf.TEXTFLAGS_TEXT | pdf.TEXT_IGNORE_ACTUALTEXT)
        tagged = page.get_textpage(flags=pdf.TEXTFLAGS_TEXT)
        content = rows(glyphs, markers)
        # The plain-text view can contain substitutions absent from the
        # positioned spans. Conversely a moved cell can leave plain text intact.
        disagreement = compact(glyphs.extractText()) != compact(
            tagged.extractText()
        ) or content != rows(tagged)
        if disagreement:
            errors.append("actualtext_mismatch")
        images = [
            [round(c, 2) for c in box]
            for kind, box in page.get_bboxlog()
            if kind == "fill-image"
        ]
    except (RuntimeError, ValueError, pdf.mupdf.FzErrorBase) as exc:
        errors.append(type(exc).__name__)
    warnings = pdf.TOOLS.mupdf_warnings(reset=True)
    if warnings:
        errors.append("pdf_warning")
    text = "".join(compact(c[2]) for _, cells in content for c in cells)
    garbled = text.count("\ufffd")
    sparse = len(text) < SPARSE
    ocr = None
    if sparse or garbled or errors:
        if binary is not None:
            ocr = recognize(page, binary)
        else:
            errors.append("unreadable_or_sparse:ocr_not_requested")
    return {
        "page": n,
        "size": [page.rect.width, page.rect.height],
        "rows": content,
        "superscript_rows": markers,
        "images": images,
        "characters": len(text),
        "replacement_count": garbled,
        "actualtext_mismatch": disagreement,
        "sparse": sparse,
        "ocr": ocr,
        "errors": errors,
        "warning_count": warnings.count("\n") + bool(warnings),
        "warning": warnings[:300],
        "quality": "insufficient" if errors or sparse or garbled else "valid",
    }


@contextmanager
def quiet():
    # MuPDF emits many identical messages on one damaged supplemental PDF.
    tools = pdf.TOOLS
    previous = tools.mupdf_display_errors(), tools.mupdf_display_warnings()
    tools.mupdf_display_errors(False)
    tools.mupdf_display_warnings(False)
    try:
        yield
    finally:
        tools.reset_mupdf_warnings()
        tools.mupdf_display_errors(previous[0])
        tools.mupdf_display_warnings(previous[1])


def parse(src: Source, raw: bytes, binary: Path | None, appendix_budget: int) -> dict:
    with quiet(), pdf.open(stream=raw, filetype="pdf") as doc:
        if doc.needs_pass or len(doc) != src.pages:
            raise IntegrityError("locked PDF or page count mismatch")
        bookmarks = doc.get_toc()
        pages = []
        for page in doc:
            if pages and pages[-1]["warning_count"] >= 1000:
                # Adjacent pages sharing the same malformed xref can generate
                # millions of identical diagnostics. Record the unparsed tail.
                break
            p = inspect(page, binary if src.primary or appendix_budget > 0 else None)
            pages.append(p)
            if p["ocr"]:
                appendix_budget -= 1
    identity = src.identity(pages)
    outline, passages = structure(src, bookmarks, pages)
    return {
        "parser": PARSER,
        "bookmarks": bookmarks,
        "skipped": src.pages - len(pages),
        "pages": pages,
        "identity": identity,
        "outline": outline,
        "passages": passages,
        "bytes": len(raw),
    }


def heading(text: str, bookmarks: dict[str, int]) -> int:
    if not 2 <= len(text) <= 60 or ".." in text or "……" in text or STOP.search(text):
        return 0
    ordinal = re.match(r"^[1-9]\d?(?:\.\d{1,2}){1,3}(?=[一-龥]|20\d\d年)", text)
    if ordinal and not re.search(r"[，；%％]|百分点", text):
        return ordinal[0].count(".") + 1
    if text in bookmarks:
        return bookmarks[text]
    if text in ("目录", "重要提示", "管理层讨论与分析", "管理层分析与讨论"):
        return 1
    if TITLE.match(text) and not re.search(r"(?:，|,|\d{3,}$)", text):
        if text[0] == "第":
            return 1
        return 2 if "、" in text else 3
    return 0


def explanations(page: dict) -> list:
    """Conservative single-column recovery in quarterly variance tables.

    Rows can contain unrelated monetary columns and a tall merged explanation
    cell. Never concatenate the numeric columns into a management statement.
    """
    result = []
    header = left = last_y = None
    selected = []
    for i, (y, cells) in enumerate(page["rows"], 1):
        if i in page.get("superscript_rows", []):
            selected = []
            continue
        x, _, text = cells[-1]
        text = text.strip()
        if compact(text) in ("主要原因", "变动原因说明") and x > page["size"][0] / 2:
            header = i
            selected = []
            continue
        if not header or x < page["size"][0] * 0.45 or not re.search("[一-龥]", text):
            continue
        if not selected or abs(x - left) > 5 or y - last_y > 30:
            selected = []
            if not re.match(r"^(?:\d{1,2}[、）)]|主要(?:系|为|是))", text):
                continue
            left = x
        selected.append((i, len(cells), text))
        last_y = y
        if text.endswith("。"):
            sentence = "".join(c[2] for c in selected)
            if 12 <= len(sentence) <= SPLIT:
                result.append(
                    {
                        "first": selected[0][0],
                        "last": i,
                        "text": sentence,
                        "kind": "explanation",
                        "section": "主要会计数据变动原因（说明栏）",
                        "header_row": header,
                        "origin_cells": [[rn, col] for rn, col, _ in selected],
                    }
                )
            selected = []
    return result


def _same_grid(rows: list, index: int) -> bool:
    """Aligned columns repeated on the prior row outweigh a narrow gutter."""
    if index < 2:
        return False
    baseline, row = rows[index - 1]
    y, previous = rows[index - 2]
    return (
        baseline - y <= 20
        and len(previous) == len(row)
        and all(abs(a[0] - b[0]) <= 5 for a, b in zip(row, previous, strict=True))
    )


def _raised_gap(page: dict, index: int) -> bool:
    """An elevated note number may leave a gap in the preceding baseline."""
    rows = page["rows"]
    if index < 2 or index - 1 not in page.get("superscript_rows", []):
        return False
    y, cells = rows[index]
    baseline, runs = rows[index - 1]
    raised, marks = rows[index - 2]
    return (
        baseline - raised <= 10
        and y - baseline < 32
        and len(marks) == 1
        and abs(runs[0][0] - cells[0][0]) <= 5
        and any(
            abs(a[1] - marks[0][0]) <= 5 and abs(b[0] - marks[0][1]) <= 5
            for a, b in pairwise(runs)
        )
        and not STOP.search(compact(runs[-1][2]))
    )


def _value_below_label(rows: list, part: dict) -> bool:
    """A colon-ending label can give the next line's rate its meaning."""
    index = part["last"]
    if index == len(rows) or not part["text"].endswith(("：", ":")):
        return False
    y, cells = rows[index - 1]
    baseline, following = rows[index]
    return baseline - y < 32 and any(
        abs(x - cells[0][0]) <= 5
        and re.match(
            r"[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[%％]|[万亿]?元)(?:[。；;]|$)", compact(t)
        )
        for x, _, t in following
    )


def _adjacent_tail(rows: list, index: int, width: float) -> bool:
    """A wrapping description can precede numeric or text columns.

    Limit this check to close, aligned lines. A short caption or a summary
    row separated from the prose is not sufficient evidence of a wrap.
    """
    if not index:
        return False
    y, cells = rows[index]
    baseline, preceding = rows[index - 1]
    if y - baseline > 20:
        return False
    if len(preceding) > 1:
        # The last cell and tightly spaced runs are checked by _column_tail.
        if not _same_grid(rows, index) and _wrapped_prose(preceding, cells[0][0], width):
            return False
        candidates = preceding[:-1]
    else:
        candidates = preceding
    for x, _, raw in candidates:
        if abs(x - cells[0][0]) > 5:
            continue
        value = compact(raw)
        if len(preceding) == 1:
            # Long numbered clauses can look like headings.
            if not TITLE.match(value) or not re.search("[：:，]", value):
                return False
        return len(value) >= 8 and bool(re.search("[一-龥]", value)) and not STOP.search(value)
    return False


def _staggered_tail(rows: list, index: int) -> bool:
    """Look for another line of the same cell in densely staggered columns.

    Even a numbered heading may belong to a neighboring column. Use the
    physical lines here, before the grouping and heading decisions. A normal
    paragraph break or a new cell at this position ends the search.
    """
    y, cells = rows[index]
    left = cells[0][0]
    for i in range(index - 1, -1, -1):
        baseline, candidates = rows[i]
        gap = rows[i + 1][0] - baseline
        if y - baseline >= 32 or gap > 15:
            break
        # For looser rows, require a genuine gap between the columns.
        # Ordinary notes aligned at the left often overlap the next row.
        if (
            gap > 10
            and i == index - 1
            and any(x < cells[0][1] + 5 and end > left - 5 for x, end, _ in candidates)
        ):
            break
        for x, end, text in candidates:
            if abs(x - left) <= 5:
                return (
                    i < index - 1
                    and bool(re.search("[一-龥]", text))
                    and not STOP.search(compact(text))
                )
            if x < left < end:
                return False
    return False


def _unclosed(text: str) -> bool:
    return text.count("(") + text.count("（") > text.count(")") + text.count("）")


def _parenthetical_tail(history: deque, text: str) -> bool:
    """A comparison year can end in a colon inside an open parenthesis."""
    if not history or not re.match(r"^[^()（）]*[)）]", text):
        return False
    previous = "".join(c[2] for c in history[-1])
    return _unclosed(previous)


def _page_number(src: Source, key: str, cells: list) -> bool:
    if re.fullmatch(r"[-—]?\d+(?:/\d+)?[-—]?", key):
        return True
    if len(cells) != 2:
        return False
    # A footnote mentioning a report, a count of zero and a counterparty
    # followed by an amount are all possible near the bottom of a page.
    for pos in (0, 1):
        if not re.fullmatch(r"[-—]?[1-9]\d*(?:/[1-9]\d*)?[-—]?", compact(cells[pos][2])):
            continue
        title = compact(cells[1 - pos][2])
        if title == compact(src.legal_name) or re.fullmatch(
            r"[\w·（）()]{0,90}(?:半?年度|第?[一二三四]季度)报告"
            r"(?:摘要|全文)?(?:[（(]\w{1,8}[)）])?",
            title,
        ):
            return True
    return False


def _unit_row(cells: list) -> bool:
    """A table can end below a numbered item in the page's footnote zone."""
    return (
        len(cells) == 2
        and bool(re.match("[一-龥]", compact(cells[0][2])))
        and bool(re.search(r"[（(](?:个|项|件|股|元|万元|亿元|%)[)）]$", compact(cells[0][2])))
        and bool(re.fullmatch(r"-?\d+(?:,\d{3})*(?:\.\d+)?", compact(cells[1][2])))
    )


def _wrapped_prose(cells: list, left: float, width: float) -> bool:
    """Extra spacing around a date or amount can split a line into several runs."""
    return (
        abs(cells[0][0] - left) <= 30
        and (cells[-1][1] - cells[0][0] >= width * 0.6 or len(compact(cells[0][2])) >= 8)
        and all(b[0] - a[1] <= 12 for a, b in pairwise(cells))
        and sum(len(re.findall("[一-龥]", cell[2])) for cell in cells) >= 12
    )


def _column_tail(history: deque, left: float, width: float) -> bool:
    """A tall cell can wrap around baselines occupied by other columns.

    Follow the closest matching column through both single and multi-cell
    rows. Never join physical cells here: an ambiguous tail stays available
    as context. Contiguous prose in a single column is handled by structure.
    """
    for distance, cells in enumerate(reversed(history)):
        x, end, raw = cells[-1]
        text = compact(raw)
        if len(cells) == 1:
            if abs(x - left) <= 30:
                return distance > 0 and not STOP.search(text)
            if x < left < end:
                return False
            continue
        if _wrapped_prose(cells, left, width):
            return not STOP.search(text)
        # A short numbered subheading can look like a two-column table.
        # A bullet running to the right margin is still a possible wrap.
        if len(cells) == 2 and x < width * 0.3 and end < width * 0.8:
            label = compact(cells[0][2])
            if re.fullmatch(r"[\WA-Za-z0-9一二三四五六七八九十]{1,8}", label):
                if left <= end + 30 and re.search("[一-龥]", text):
                    return False
                continue
            if label.endswith("适用") and text.endswith("不适用"):
                return False
        # A rate and the next column may touch in the text layer. The
        # trailing cell then starts left of the column it continues.
        if (abs(x - left) <= 30 or x < left < end) and re.search("[一-龥]", text):
            return not STOP.search(text)
        # A new labelled row in this column supersedes an old table stub.
        if any(abs(x - left) <= 30 and re.search("[一-龥]", t) for x, _, t in cells[:-1]):
            return False
    return False


def structure(src: Source, bookmarks: list, pages: list[dict]) -> tuple[list, list]:
    # Keep the untouched page-local rows for exact expansion. Join only adjacent
    # prose; an aligned row with several cells is never appended to a sentence.
    by_page = {}
    for level, name, n in bookmarks:
        by_page.setdefault(n, {})[compact(name)] = level
    outline, passages = [], []
    section = "卷首"
    unfinished = False
    # Retain a bounded run of neighboring rows, even on a very long table.
    history = deque(maxlen=16)
    previous = None
    for p in pages:
        n = p["page"]
        parts = []
        in_notes = False
        for i, (y, cells) in enumerate(p["rows"], 1):
            line = " ".join(c[2].strip() for c in cells)
            key = compact(line)
            single = len(cells) == 1
            # A small numbered footnote below the text region can sit on the
            # very next baseline, even when the body ends in a decimal amount.
            if y > p["size"][1] * 0.88 and re.match(
                r"^(?:[①-⑳]|注[：:]|[（(]?\d{1,2}[)）]?[一-龥])", key
            ):
                in_notes = True
            level = heading(key, by_page.get(n, {})) if single and not in_notes else 0
            if level:
                # Preserve the native row. Separate a heading number from the
                # following year in its display title, never as quoted prose.
                display = NUMBERED_YEAR.sub(r"\1 ", line)
                section = display[:150]
                outline.append({"section": section, "page": n, "level": level})
            kind = "heading" if level else ("text" if single else "row")
            if (
                y < 42
                or y > p["size"][1] - 28
                or y < 78
                and ("报告" in key or "股份有限公司" in key)
                or y > p["size"][1] - 85
                and _page_number(src, key, cells)
            ):
                kind = "margin"
            elif in_notes and not _unit_row(cells):
                kind = "footnote"
            elif not (level and NUMBERED_YEAR.match(key)) and (
                i in p.get("superscript_rows", []) or re.search(r"[。！？]\d{1,2}$", key)
            ):
                # A numbered year heading is already non-quotable. A change in
                # font size there cannot make the following prose a tail.
                kind = "note_marker"
            if (
                kind == "text"
                and parts
                and parts[-1]["kind"] == "text"
                and y - p["rows"][i - 2][0] < 32
                and not STOP.search(parts[-1]["text"])
                and abs(cells[0][0] - p["rows"][i - 2][1][0][0]) <= 30
                and len(parts[-1]["text"]) + len(line) <= SPLIT
            ):
                parts[-1]["text"] += line
                parts[-1]["last"] = i
            else:
                parts.append(
                    {"section": section, "text": line, "kind": kind, "first": i, "last": i}
                )
        # Do not silently join pages. Keep both physical locations, mark both
        # halves unsuitable for citation, and expose adjacent rows on request.
        for part in parts:
            kind = part["kind"]
            if kind in ("margin", "footnote"):
                continue
            y, cells = p["rows"][part["first"] - 1]
            if previous and (n > previous[0] + 1 or n == previous[0] and y - previous[1] >= 32):
                history.clear()
            previous = n, p["rows"][part["last"] - 1][0]
            if kind == "text" and (
                unfinished
                or _column_tail(history, cells[0][0], p["size"][0])
                or _adjacent_tail(p["rows"], part["first"] - 1, p["size"][0])
                or _staggered_tail(p["rows"], part["first"] - 1)
                or _raised_gap(p, part["first"] - 1)
                or _parenthetical_tail(history, part["text"])
            ):
                part["continuation"] = True
            if kind == "heading":
                history.clear()
            else:
                history.append(p["rows"][part["last"] - 1][1])
            unfinished = kind == "text" and (
                _unclosed(part["text"])
                or _value_below_label(p["rows"], part)
                or not STOP.search(part["text"])
                and (len(part["text"]) >= 12 or re.search(r"\d$", part["text"]))
            )
            if kind == "note_marker":
                # An inline note does not close the sentence. Sentence-final
                # punctuation can precede or follow the physical marker.
                tail = re.sub(r"[0-9⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]+$", "", compact(part["text"]))
                unfinished = not STOP.search(tail)
            if unfinished:
                part["incomplete"] = True
        if src.period.endswith(("Q1", "Q3")) and n <= 6:
            reasons = explanations(p)
            covered = {r for item in reasons for r, _ in item["origin_cells"]}
            for part in parts:
                if part["kind"] == "text" and any(
                    part["first"] <= r <= part["last"] for r in covered
                ):
                    part["covered_by_explanation"] = True
            parts += reasons
            parts.sort(key=lambda item: item["first"])
        p["segments"] = parts
        for j, part in enumerate(parts, 1):
            quality = p["quality"]
            if (
                part["kind"] not in ("text", "explanation")
                or not 6 <= len(compact(part["text"])) <= 1200
                or len(part["text"]) > 1200
                or not re.search(r"[一-龥A-Za-z]", part["text"])
                or re.match(
                    r"^(?:百万元|万元|亿元|元|个百分点)[，。、；：]", compact(part["text"])
                )
                or re.search(r"\d20\d\d年", compact(part["text"]))
                or part.get("covered_by_explanation")
                or part.get("incomplete")
                or part.get("continuation")
                or not STOP.search(part["text"])
            ):
                quality = "insufficient"
            passages.append(
                {
                    "ref": f"{src.ref}.p{n}.{j}",
                    "page": n,
                    "paragraph": j,
                    "section": part["section"],
                    "text": part["text"],
                    "locator": f"{src.locator(n)}&paragraph={j}",
                    "quality": quality,
                }
            )
    return outline, passages
