"""Optional manually verified cells. No PDF extraction or back-solving growth rates."""

import re
from decimal import ROUND_HALF_UP, Decimal

from datax.reports.statements import UNITS, number

from .archive import decode, digest, require
from .compare import calculate


def cell(data, locator, unit):
    doc = data["source"]["document"]
    match = re.fullmatch(
        r"(\d+)\.pdf#page=([1-9]\d*)&row=([1-9]\d*)&column=([1-9]\d*)", locator
    )
    require(match and match[1] == doc, "unbound supplementary locator")
    page, row, column = (int(k) - 1 for k in match.groups()[1:])
    text = data["pages"][page]["rows"][row][1][column][2].strip()
    value = number(text.removesuffix("%").removesuffix("％"))
    require(value is not None, "supplement is not numeric")
    return {
        "raw": text,
        "locator": locator,
        "raw_unit": unit,
        "value": value * (1 if unit == "%" else UNITS[unit]),
    }


def indexed(path, quarterly, pins):
    raw = path.read_bytes()
    pins["quarterly" if quarterly else "adjustments"] = digest(raw)
    rows = {}
    for entry in decode(raw)["rows"]:
        if quarterly and (
            entry["metric"] != "adjusted_profit" or not entry["window"].endswith("Q3")
        ):
            continue
        key = entry["document"]
        require(key not in rows, "duplicate manual reference")
        rows[key] = entry
    return rows


def prior(src, data, yearly, manual, bridges):
    """This optional audit adds the prior-year adjusted result, outside the original sample."""
    m = manual[src.document]
    current = data["cells"]["adjusted_profit"][0]
    require(
        m["symbol"] == src.symbol
        and m["report"] == src.period
        and m["source"] == src.pdf_sha256
        and m["current_locator"] == current["locator"]
        and m["unit"] == current["unit"]
        and Decimal(m["current"]) == Decimal(current["amount"]),
        "unbound adjustment",
    )
    if m["prior"] is not None:
        term = cell(data, m["prior_locator"], m["unit"])
        require(term["value"] == Decimal(m["prior"]), "manual amount disagrees")
        answer = {"unit": "元", "basis": "prior_in_report", **term}
    else:
        entry = bridges[src.document]
        require(
            src.period.endswith("Q3")
            and entry["symbol"] == src.symbol
            and entry["window"] == src.period
            and entry["annual"] == yearly["source"]["document"]
            and int(yearly["source"]["period"][:4]) + 1 == int(src.period[:4])
            and yearly["source"]["symbol"] == src.symbol
            and yearly["source"]["period"].endswith("FY")
            and [t["quarter"] for t in entry["inputs"]] == [1, 2, 3],
            "wrong quarterly bridge",
        )
        inputs = []
        for obj in entry["inputs"]:
            amount = cell(yearly, obj["locator"], obj["unit"])
            require(amount["value"] == Decimal(obj["amount"]), "quarter amount disagrees")
            inputs.append(amount)
        total = sum(t["value"] for t in inputs)
        require(
            len({t["locator"] for t in inputs}) == 3 and total == Decimal(entry["total"]),
            "duplicate or inconsistent quarters",
        )
        answer = {
            "unit": "元",
            "basis": "sum_three_quarters_in_prior_annual",
            "inputs": inputs,
            "source": yearly["source"]["pdf_sha256"],
            "value": total,
        }
    growth = calculate("adjusted_profit_yoy", [Decimal(current["amount"]), answer["value"]])
    if m["reported_yoy_pct"] is not None:
        observed = cell(data, m["reported_yoy_locator"], "%")
        require(
            observed["value"] == Decimal(m["reported_yoy_pct"])
            and growth is not None
            and growth.quantize(Decimal("0.01"), ROUND_HALF_UP) == observed["value"],
            "check reported growth before using supplement",
        )
        answer["reported_growth"] = observed
    return answer
