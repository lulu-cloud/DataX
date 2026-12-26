"""Financial facts are deterministic. Inferences and materiality stay outside DataX."""

import re
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

from .source import Source
from .statements import BALANCE, LABELS, Row, statements
from .summary import adjusted

SIX = Decimal("0.000001")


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
        Row(
            p["page"],
            i,
            cells,
            p["quality"] == "valid" and i not in p.get("superscript_rows", []),
        )
        for p in pages
        for i, (_, cells) in enumerate(p["rows"], 1)
        # A standalone Chinese note number can sit between the two halves
        # of a label. It must never become an amount or a column title.
        if not (
            i in p.get("superscript_rows", [])
            and len(cells) == 1
            and re.fullmatch(r"（\d{1,2}）", cells[0][2].strip())
        )
    ]
    cells, issues = statements(src, rows)
    if "profit" in cells and (value := adjusted(src, rows, cells["profit"][0])):
        cells["adjusted_profit"] = [value]
    for key in LABELS.keys() - cells.keys():
        issues.setdefault(key, "no_reliable_cell_or_not_applicable")
    facts, rules = derive(src, cells, issues)
    return {"facts": facts, "cells": cells, "rules": rules, "issues": issues}
