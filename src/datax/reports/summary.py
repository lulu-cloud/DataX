"""Match a reported adjusted earnings amount to its dated summary column."""

import re
from decimal import Decimal

from .source import PERIODS, Source, compact
from .statements import TITLE, UNITS, Row, flow_label, number

PROFIT = re.compile(r"归属于(?:上市公司|母公司|本行)股东的净利润")
ADJUSTED = re.compile(
    r"归属于上市公司股东的扣除非经常性损益的净利润|"
    r"扣除非经常性损益后归属于(?:母公司|本行)股东的净利润"
)
NOTE = re.compile(r"（\d{1,2}）")
LABEL = re.compile(
    r"营业收入|利息净收入|手续费及佣金净收入|业务及管理费|资产减值损失|"
    r"营业利润|税前利润|净利润|利润总额"
)
# Fragments of wrapped variance headings are used only to validate the
# surrounding table. They do not establish a date or select a value column.
CAPTION = re.compile(
    r"主要会计数据|项目|经营业绩|报告期|本报告期|上年同期|本期|上期|"
    r"本年比上年(?:增减)?|本期比(?:上年(?:同期)?)?|比上年同期(?:增减)?|"
    r"本报告期比(?:上年(?:同(?:期(?:增(?:减)?)?)?)?)?|变动|"
    r"上年同(?:期增(?:减)?)?|年同期增减|"
    r"(?:同?期|月|同比)?增减(?:变动幅度?)?(?:\(%\))?|"
    r"(?:减(?:变动幅度)?|度)?\(%\)|减变动幅度"
)


def _other_cells(row: Row) -> bool:
    return all(
        number(c[2]) is not None or re.fullmatch(r"[-+]?\d+(?:\.\d+)?[%％]", compact(c[2]))
        for c in row.cells[1:]
    )


def _label(text: str, pattern: re.Pattern, unit: str) -> bool:
    return bool(re.fullmatch(rf"(?:{pattern.pattern})(?:（(?:人民币)?{unit}）)?", text))


def _profit_span(rows: list[Row], i: int, unit: str) -> tuple[int, int] | None:
    row = rows[i]
    value = compact(row.cells[0][2])
    first, last = i, i
    if number(value) is not None:
        first, last = i - 1, i + 1
    elif value == "润":
        first = i - 1
    if first < 0 or last >= len(rows):
        return None
    parts = rows[first : last + 1]
    if any(r.page != row.page or not r.valid or not _other_cells(r) for r in parts):
        return None
    text = "".join(compact(r.cells[0][2]) for r in parts if number(r.cells[0][2]) is None)
    return (first, last) if _label(text, PROFIT, unit) else None


def _current_column(src: Source, head: list[Row]) -> tuple[list[Row], float, float] | None:
    """Recognize the summary's date axis independently of the reported amounts."""
    kind = src.period[4:]
    year = int(src.period[:4])
    recent = head[-15:]
    for i in range(len(recent) - 2, -1, -1):
        row = recent[i]
        if not row.valid or head[-1].page - row.page > 1:
            break
        if row.page != head[-1].page and head[-1].i > 5:
            break
        fields = [(compact(t), (x + y) / 2) for x, y, t in row.cells]
        if kind == "Q3":
            current = [
                x for t, x in fields if re.fullmatch(r"年初至(?:本)?报告期末|1[-至—]9月", t)
            ]
            single = [x for t, x in fields if re.fullmatch(r"本报告期|7[-至—]9月", t)]
            if not current:
                continue
            if len(current) == len(single) == 1 and current[0] > single[0]:
                return [row], current[0], (current[0] - single[0]) / 4
            return None
        relative = [x for t, x in fields if t in ("本报告期", "本期")]
        explicit = [
            x for t, x in fields if flow_label(kind, year, t) or t in (str(year), f"{year}年")
        ]
        if not (relative or explicit):
            continue
        if len(relative) + len(explicit) != 1:
            return None
        position = (relative or explicit)[0]
        sources = [row]
        if relative:
            # Some tables stagger the two headings over neighboring baselines.
            prior = []
            for r in recent[max(0, i - 1) : i + 2]:
                if r.page == row.page:
                    for left, right, text in r.cells:
                        if compact(text) in ("上年同期", "上期"):
                            prior.append((left + right) / 2)
                            if r != row:
                                sources.append(r)
        else:
            prior = [
                x
                for t, x in fields
                if flow_label(kind, year - 1, t) or t in (str(year - 1), f"{year - 1}年")
            ]
            if kind != "FY" and any(t in (str(year), f"{year}年") for t, _ in fields):
                month = src.effective.month
                detail = next(
                    (
                        r
                        for r in recent[i + 1 : i + 3]
                        if r.page == row.page
                        and any(
                            re.fullmatch(rf"1[-至—]{month}月", compact(t))
                            and abs((x + y) / 2 - position) < 10
                            for x, y, t in r.cells
                        )
                    ),
                    None,
                )
                if not detail:
                    return None
                sources.append(detail)
        if len(prior) == 1 and prior[0] > position:
            return sources, position, (prior[0] - position) / 2
        return None
    return None


def _caption(src: Source, word: str, unit: str) -> bool:
    text = word.translate(str.maketrans("（）：％－—", "():%--"))
    kind = src.period[4:]
    year = int(src.period[:4])
    if text in {
        f"单位:{unit}",
        f"单位:{unit}币种:人民币",
        "币种:人民币",
        f"单位:除特别注明外，为人民币{unit}",
        f"(人民币{unit}，特别注明除外)",
        f"经营成果(人民币{unit})",
        f"全年经营成果(人民币{unit})",
    }:
        return text != f"全年经营成果(人民币{unit})" or kind == "FY"
    if CAPTION.fullmatch(text):
        return True
    if any(
        text in (str(y), f"{y}年") or flow_label(kind, y, text)
        for y in (year, year - 1, year - 2)
    ):
        return True
    if kind == "Q3" and re.fullmatch(
        rf"年初至(?:本)?报告期末|年初至报告期(?:末比上)?|末比上年同期|"
        rf"(?:{year}年)?[17][-至]9月|比上年[17]至9",
        text,
    ):
        return True
    return bool(re.fullmatch(rf"\(?1[-至]{src.effective.month}月\)?", text))


def _boundary(row: Row) -> bool:
    """Heading/intro or a previous data table, never a currency or date alone."""
    first = compact(row.cells[0][2])
    return bool(
        re.fullmatch(
            r"□是.否|(?:[一二三四五六七八九十]+、|（一）|\(一\)|\d+\.\d+)?"
            r"(?:本集团)?(?:主要会计数据和财务指标|财务数据)|"
            r"(?:本行|及其子公司|为本行).{0,32}合并数据，以人民币列示。",
            first,
        )
        or row.text == "(一)|主要会计数据"
        or first.startswith(("经营活动产生的现金流量净额", "归属于本行普通股股东的每股净资产"))
        and len(row.cells) >= 3
    )


def _summary_scope(src: Source, head: list[Row], header: Row, unit: str) -> list[Row]:
    """Prove scope from the preceding section boundary to the profit label."""
    if header not in head:
        return []
    start = head.index(header)
    while start and not _boundary(head[start - 1]):
        start -= 1
    covered = head[start:]
    declared = False
    for row in covered:
        if not row.valid:
            return []
        if row.text == f"{row.page}/{src.pages}" or (
            row.i <= 3
            and re.fullmatch(
                rf"{re.escape(src.legal_name)}{src.period[:4]}{PERIODS[src.period[4:]][1]}(?:全文)?",
                row.text,
            )
        ):
            continue
        first = compact(row.cells[0][2])
        if _label(first, LABEL, unit) and _other_cells(row):
            declared |= first.endswith("元）")
            continue
        if len(row.cells) == 1 and NOTE.fullmatch(first):
            continue
        # Years of comparison can occur on the date axis but never independently
        # in the preamble or in a different table below it.
        year = src.period[:4]
        years = re.findall(r"(?:^|\|)(20\d\d)(?=年|\||$)", row.text)
        if years and row != header:
            if years != [year] and not (
                src.period.endswith("Q3")
                and years == [year, year]
                and any(x in row.text for x in ("比上年", "报告期|"))
            ):
                return []
        for _, _, cell in row.cells:
            token = compact(cell)
            if not _caption(src, token, unit):
                return []
            declared |= token.startswith("单位") or "人民币" + unit in token
    return covered if declared else []


def _adjusted_span(
    src: Source, rows: list[Row], page: int, unit: str
) -> tuple[list[Row], Row, list[Row]] | None:
    """Only complete label pieces, one numeric row and isolated note numbers."""
    pieces = []
    text = ""
    amount = None
    for i, row in enumerate(rows[:6]):
        if row.page != page or not row.valid or not _other_cells(row):
            return None
        first = compact(row.cells[0][2])
        if len(row.cells) == 1 and NOTE.fullmatch(first):
            continue
        if len(row.cells) > 1 or number(first) is not None:
            if amount is not None:
                return None
            amount = row
        if number(first) is None:
            text += first
            pieces.append(row)
        if not _label(text, ADJUSTED, unit) or not amount:
            continue
        stop = i + 1
        # The unit can wrap onto a line of its own. A free-standing unknown
        # suffix must not be mistaken for the beginning of a different item.
        if stop < len(rows) and rows[stop].page == page:
            nxt = rows[stop]
            if nxt.text == f"（{unit}）" and nxt.valid and not text.endswith("）"):
                stop += 1
            if stop < len(rows) and rows[stop].page == page:
                following = compact(rows[stop].cells[0][2])
                if not (
                    TITLE.fullmatch(rows[stop].text)
                    or rows[stop].text.replace("|", "") == f"{page}/{src.pages}"
                    or following.startswith(
                        ("经营活动产生的", "归属于本行普通股股东的基本每股收益")
                    )
                ):
                    return None
        return pieces, amount, rows[:stop]
    return None


def adjusted(src: Source, rows: list[Row], profit: dict) -> dict | None:
    """Never infer the column or units solely from a coincident amount."""
    unit = profit["unit"]
    anchor = Decimal(profit["amount"]) / UNITS[unit]
    if not anchor:
        return None
    for i, row in enumerate(rows):
        if row.page > 17:
            break
        match = [c for c in row.cells if number(c[2]) == anchor]
        if len(match) != 1 or (span := _profit_span(rows, i, unit)) is None:
            continue
        start, end = span
        head = rows[max(0, i - 30) : i + 1]
        current = _current_column(src, head)
        if not current:
            continue
        origins, center, tolerance = current
        if abs((match[0][0] + match[0][1]) / 2 - center) >= tolerance:
            continue
        scope = _summary_scope(src, rows[max(0, i - 30) : start], origins[0], unit)
        tail = _adjusted_span(src, rows[end + 1 : end + 9], row.page, unit)
        if not scope or not tail:
            continue
        labels, target, block = tail
        selected = [
            (k, v)
            for k, v in enumerate(target.cells, 1)
            if number(v[2]) is not None
            and abs(v[1] - match[0][1]) < 10
            and abs((v[0] + v[1]) / 2 - center) < tolerance
        ]
        if len(selected) != 1:
            continue
        k, cell = selected[0]
        headers = [row.position(src), profit["locator"]]
        proof = origins + scope + rows[start : end + 1] + block
        headers.extend(dict.fromkeys(t.position(src) for t in proof if t != row))
        return {
            "amount": format(number(cell[2]) * UNITS[unit], "f"),
            "unit": unit,
            "raw": cell[2],
            "page": target.page,
            "section": "主要会计数据和财务指标",
            "locator": f"{target.position(src)}&column={k}",
            "label_at": labels[0].position(src),
            "label_rows": [part.position(src) for part in labels],
            "headers": headers,
        }
    return None
