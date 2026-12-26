"""Financial facts are deterministic. Inferences and materiality stay outside DataX."""

import re
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

from .source import Source, compact
from .statements import (
    BALANCE,
    CURRENCY_CONFLICT,
    LABELS,
    NEW_SCOPE,
    UNITS,
    YEAR_LABEL,
    Row,
    flow_label,
    number,
    statements,
)

SIX = Decimal("0.000001")
SUMMARY_UNIT = re.compile(r"(?:人民币|单位[:：]|[（(])(百万元|亿元|万元|元)")


def _adjusted_label(rows: list[Row], page: int) -> list[Row]:
    """Map only diagnostic label characters to their exact source rows."""
    pieces = []
    for row in rows:
        if row.page != page or not row.valid:
            break
        first = compact(row.cells[0][2])
        if number(first) is None:
            pieces.append((row, re.sub(r"（\d+）", "", first)))
    text = "".join(part for _, part in pieces)
    origins = [row for row, part in pieces for _ in part]
    match = re.search(
        r"归属于上市公司股东的扣除非经常性损益的净利润|"
        r"扣除非经常性损益后归属于(?:母公司|本行)股东的净利润",
        text,
    )
    if not match:
        return []
    return list({r.i: r for r in origins[match.start() : match.end()]}.values())


def _profit_label(rows: list[Row], i: int) -> bool:
    """An identical amount elsewhere in the summary is not a profit anchor."""
    row = rows[i]
    label = compact(row.cells[0][2])
    if number(label) is not None:
        if not 0 < i < len(rows) - 1:
            return False
        parts = (rows[i - 1], rows[i + 1])
    elif label == "润" and i > 0:
        parts = (rows[i - 1],)
    else:
        parts = ()
    if parts:
        if any(t.page != row.page or not t.valid or len(t.cells) != 1 for t in parts):
            return False
        label = "".join(compact(t.cells[0][2]) for t in parts) + ("润" if label == "润" else "")
    return bool(re.fullmatch(r"归属于(?:上市公司|母公司|本行)股东的净利润(?:（元）)?", label))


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


def _summary_scope(head: list[Row], headers: list[Row], unit: str) -> bool:
    """Do not reuse a different table's units, dates or currency."""
    start = head.index(headers[0])
    # A unit on the current header starts a new table. A previous table may
    # have ended with a per-share amount expressed in a different scale.
    first = start if SUMMARY_UNIT.search(headers[0].text) else max(0, start - 3)
    area = head[first:]
    units = set()
    for row in area:
        if not row.valid:
            return False
        if CURRENCY_CONFLICT.search(row.text):
            return False
        units.update(SUMMARY_UNIT.findall(row.text))
    for row in head[start + 1 :]:
        if row in headers:
            continue
        if NEW_SCOPE.search(row.text) or any(
            YEAR_LABEL.fullmatch(compact(cell[2])) for cell in row.cells
        ):
            return False
    return units == {unit}


def adjusted(src: Source, rows: list[Row], profit: dict) -> dict | None:
    """Summary only: anchor to the *same* reported YTD attributable profit column."""
    unit = profit["unit"]
    anchor = Decimal(profit["amount"]) / UNITS[unit]
    if not anchor:
        return None
    for i, row in enumerate(rows):
        if row.page > 17:
            break
        match = [c for c in row.cells if number(c[2]) == anchor]
        if len(match) != 1 or not row.valid or not _profit_label(rows, i):
            continue
        head = rows[max(0, i - 30) : i + 1]
        headers = [row.position(src), profit["locator"]]
        current = _current_column(src, head)
        if current is None:
            continue
        origins, center, tolerance = current
        if not _summary_scope(head, origins, unit):
            continue
        if abs((match[0][0] + match[0][1]) / 2 - center) >= tolerance:
            continue
        headers.extend(t.position(src) for t in origins)
        after = rows[i + 1 : i + 6]
        for j, r in enumerate(after):
            if not r.valid or r.page != row.page:
                break
            amounts = [(k, c) for k, c in enumerate(r.cells, 1) if number(c[2]) is not None]
            if not amounts:
                continue
            labels = _adjusted_label(after[: j + 2], r.page)
            if not labels or not labels[0].i <= r.i <= labels[-1].i or "经营活动" in r.text:
                break
            selected = [
                (k, v)
                for k, v in amounts
                if abs(v[1] - match[0][1]) < 10 and abs((v[0] + v[1]) / 2 - center) < tolerance
            ]
            if len(selected) != 1:
                break
            k, cell = selected[0]
            return {
                "amount": format(number(cell[2]) * UNITS[unit], "f"),
                "unit": unit,
                "raw": cell[2],
                "page": r.page,
                "section": "主要会计数据和财务指标",
                "locator": f"{r.position(src)}&column={k}",
                "label_at": labels[0].position(src),
                "label_rows": [part.position(src) for part in labels],
                "headers": headers,
            }
    return None


def derive(src: Source, cells: dict, issues: dict) -> tuple[list, dict]:
    facts = []
    rules = {}

    def emit(key: str, label: str, value: Decimal, unit: str, origins: list, rule: str) -> None:
        first = origins[0]
        facts.append(
            {
                "ref": f"{src.ref}.f.{key}",
                "metric": key,
                "label": label,
                "value": format(
                    value if unit == "元" else value.quantize(SIX, ROUND_HALF_UP), "f"
                ),
                "unit": unit,
                "period": src.period,
                "page": first["page"],
                "section": first["section"],
                "locator": first["locator"],
                "lineage": [c["locator"] for c in origins],
                "quality": "valid",
            }
        )
        rules[key] = rule

    for metric, pair in cells.items():
        title = LABELS[metric]
        is_balance = metric in BALANCE
        horizon = "期末" if is_balance else "年初至期末累计"
        current = Decimal(pair[0]["amount"])
        emit(
            metric,
            f"合并{title}（{horizon}）",
            current,
            "元",
            pair[:1],
            "原值×单位倍数" + ("，取绝对值" if metric == "capex" else ""),
        )
        if len(pair) != 2:
            continue
        base = Decimal(pair[1]["amount"])
        change = metric + ("_change" if is_balance else "_yoy")
        if base <= 0:
            issues[change] = "nonpositive_base"
            continue
        suffix = f"期末较{pair[0]['comparison']}变动" if is_balance else "年初至期末累计同比"
        emit(
            change,
            f"合并{title}（{suffix}）",
            (current / base - 1) * 100,
            "%",
            pair,
            "(当期/比较期−1)×100，比较值须为正",
        )

    for key, label, top, bottom in [
        ("gross_margin", "毛利率", "cost", "revenue"),
        ("net_margin", "净利率（含少数股东）", "net_profit", "revenue"),
        (
            "cash_profit_ratio",
            "经营现金流净额/净利润（含少数股东）",
            "operating_cash_flow",
            "net_profit",
        ),
    ]:
        if top not in cells or bottom not in cells:
            issues[key] = "missing_inputs"
            continue
        ratios = []
        origins = []
        for i in (0, 1):
            left, right = cells[top][i], cells[bottom][i]
            if Decimal(right["amount"]) <= 0:
                issues[key if not i else key + "_delta"] = "nonpositive_denominator"
                break
            ratio = Decimal(left["amount"]) / Decimal(right["amount"])
            ratio = 1 - ratio if key == "gross_margin" else ratio
            origins.extend([left, right])
            if key == "cash_profit_ratio":
                emit(
                    key,
                    "合并" + label + "（累计）",
                    ratio,
                    "倍",
                    origins,
                    "经营现金流量净额/净利润，净利润须为正",
                )
                break
            ratios.append(ratio * 100)
            if not i:
                rule = (
                    "(1−营业成本/营业收入)×100"
                    if key == "gross_margin"
                    else "净利润/营业收入×100"
                )
                emit(key, "合并" + label + "（累计）", ratios[0], "%", origins, rule)
            else:
                emit(
                    key + "_delta",
                    "合并" + label + "累计同比变化",
                    ratios[0] - ratios[1],
                    "百分点",
                    origins,
                    "当期率−上年同期率",
                )
    return facts, rules


def financials(src: Source, pages: list[dict]) -> dict:
    with localcontext(Context(prec=64, rounding=ROUND_HALF_UP)):
        return _financials(src, pages)


def _financials(src: Source, pages: list[dict]) -> dict:
    rows = [
        Row(p["page"], i, cells, p["quality"] == "valid")
        for p in pages
        for i, (_, cells) in enumerate(p["rows"], 1)
    ]
    cells, issues = statements(src, rows)
    if "profit" in cells and (value := adjusted(src, rows, cells["profit"][0])):
        cells["adjusted_profit"] = [value]
    for key in LABELS.keys() - cells.keys():
        issues.setdefault(key, "no_reliable_cell_or_not_applicable")
    facts, rules = derive(src, cells, issues)
    return {"facts": facts, "cells": cells, "rules": rules, "issues": issues}
