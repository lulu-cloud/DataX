"""Same-concept comparisons; current and comparison periods never share a slot."""

from decimal import ROUND_HALF_UP, Decimal
from itertools import product

from datax.reports.statements import BALANCE, LABELS, UNITS, number

from .archive import ORDERS, require
from .fields import BASIC, applicable, measure, ratio

D = Decimal
SIX = D("0.000001")
RATIOS = {
    "gross_margin": ("cost", "revenue"),
    "net_margin": ("net_profit", "revenue"),
    "cash_profit_ratio": ("operating_cash_flow", "net_profit"),
}
POLICY = {
    "NOT_APPLICABLE": "not applicable to this sector",
    "metric_mismatch": "different concept",
    "cash_direction": "unexpected cash outflow sign",
    "period_mismatch": "wrong comparison or period",
    "scope_mismatch": "not a consolidated statement",
    "unit_mismatch": "unverified reporting currency",
    "unconfirmed_formula": "supplier definition not comparable",
    "unconfirmed_statement": "unverified source type",
    "multiple_versions": "ambiguous revision",
    "multiple_values": "duplicate source keys conflict",
    "field_not_mapped": "no matching field in selected interface",
    "field_absent": "field missing",
    "upstream_null": "upstream null",
    "period_absent": "period absent",
    "invalid_number": "invalid source value",
    "nonpositive_denominator": "nonpositive denominator",
    "wrong_industry": "wrong industry",
}


def annual_reference(day, metric):
    return str(int(day[:4]) - 1) + ("-12-31" if metric in BALANCE else day[4:])


def calculate(metric, values):
    """Reimplement the fourth round's fixed arithmetic for an independent check."""
    if any(v <= 0 for v in values[1::2]):
        return None
    if metric.endswith(("_yoy", "_change")):
        value = (values[0] / values[1] - 1) * 100
    elif metric == "cash_profit_ratio":
        value = values[0] / values[1]
    else:

        def percent(numerator, denominator):
            value = numerator / denominator
            return (1 - value if metric.startswith("gross_margin") else value) * 100

        value = percent(*values[:2])
        if metric.endswith("_delta"):
            value -= percent(*values[2:])
    return value.quantize(SIX, ROUND_HALF_UP)


def computed(metric, inputs, unit):
    refs = [x["slot"] for x in inputs]
    errors = [x["issue"] for x in inputs if x.get("issue")]
    if errors:
        failure = next((s for s in errors if s.startswith("request_")), errors[0])
        return {"inputs": refs, "issue": failure, "input_issues": errors}
    values = [x["value"] for x in inputs]
    value = calculate(metric, values)
    if value is None:
        return {"inputs": refs, "issue": "nonpositive_denominator"}
    bounds = []
    # Only CNINFO statement amounts are rounded to the nearest 0.01 ten-thousand CNY.
    if any(x["raw_unit"] == "万元" for x in inputs):
        vertices = [
            (v - 50, v + 50) if x["raw_unit"] == "万元" else (v,)
            for x, v in zip(inputs, values, strict=True)
        ]
        for amounts in product(*vertices):
            bound = calculate(metric, amounts)
            if bound is None:
                return {"inputs": refs, "issue": "nonpositive_denominator"}
            bounds.append(bound)
    return {
        "inputs": refs,
        "value": value,
        "unit": unit,
        "range": [min(bounds), max(bounds)] if bounds else [value, value],
    }


def tolerance(record):
    if "range" in record:
        return record["range"]
    v = record["value"]
    if record["unit"] == "元":
        limit = D(50 if record["raw_unit"] == "万元" else 0)
    elif record["source"] == "cn":
        limit = D("0.0050005") if record["field"] == "F078N" else D("0.0005005")
    elif record["source"] == "sina":
        limit = D("0.0005005") if record["raw_unit"] == "ratio" else SIX
    else:
        limit = D("0.0000005001")
    return [v - limit, v + limit]


def compare(pdf, record):
    if cause := record.get("issue"):
        if cause not in POLICY and not cause.startswith("request_"):
            raise ValueError("unknown source status")
        return record | {"status": cause}
    if pdf is None:
        return record | {"status": "pdf_unavailable"}
    require(record["unit"] == pdf["unit"], "unlike units")
    baseline = D(pdf["value"])
    delta = record["value"] - baseline
    low, high = tolerance(record)
    if delta == 0:
        status = "equal"
    elif low <= baseline <= high:
        status = "display_precision"
    else:
        status = "unexplained"
    return record | {
        "status": status,
        "delta": delta,
        "relative_abs": abs(delta / baseline) if baseline else None,
        "allowed_pdf_range": [low, high],
    }


def sample(allowed, pdf, supplement):
    if not allowed:
        require(pdf is None, "sector conflicts with PDF input")
        return "NOT_APPLICABLE"
    if pdf is None:
        return "no_pdf"
    return "supplement" if supplement else "R4"


def compare_cells(src, data, bank, catalog, extra):
    result = {}
    current = src.effective.isoformat()
    require(BASIC.keys() == LABELS.keys(), "mapping drift")
    require(data["cells"].keys() <= BASIC.keys(), "unmapped PDF cell")
    for metric in BASIC:
        cells = data["cells"].get(metric, [])
        require(len(cells) <= 2, "unexpected comparison column")
        allowed = applicable(metric, bank)
        for n, role in enumerate(["current", "comparison"]):
            day = current if not n else annual_reference(current, metric)
            slot = metric + "." + role
            supplement = metric == "adjusted_profit" and n
            pdf = None
            if n < len(cells):
                cell = cells[n]
                raw = number(cell["raw"])
                if raw is None:
                    raise ValueError("invalid PDF number")
                magnitude = abs(raw) if metric == "capex" else raw
                require(magnitude * UNITS[cell["unit"]] == D(cell["amount"]), "wrong PDF scale")
                require(not supplement, "review adjusted earnings extension")
                if n:
                    labels = ("期初", "上年末") if metric in BALANCE else ("上年同期",)
                    require(cell["comparison"] in labels, "unexpected baseline period")
                pdf = cell | {"value": cell["amount"], "raw_unit": cell["unit"], "unit": "元"}
            elif supplement:
                pdf = extra
            item = {
                "slot": slot,
                "metric": metric,
                "label": LABELS[metric],
                "period_end": day,
                "kind": "balance" if metric in BALANCE else "cumulative",
                "role": role,
                "pdf": pdf,
                "sample": sample(allowed, pdf, supplement),
                "source": {},
            }
            for provider in ORDERS:
                obs = measure(catalog, provider, metric, day, bank)
                item["source"][provider] = compare(pdf, obs | {"slot": slot})
            result[slot] = item
    return result


def formulae():
    for metric in BASIC:
        label = metric + ("_change" if metric in BALANCE else "_yoy")
        yield metric, label, [".".join((metric, role)) for role in ("current", "comparison")]
    for metric, operands in RATIOS.items():
        keys = [m + ".current" for m in operands]
        yield metric, metric, keys
        if metric != "cash_profit_ratio":
            yield metric, metric + "_delta", keys + [m + ".comparison" for m in operands]


def compare_derived(src, data, bank, catalog, cells):
    facts = {f["metric"]: f for f in data["facts"]}
    require(len(facts) == len(data["facts"]), "duplicate facts")
    require(
        facts.keys() <= BASIC.keys() | {metric for _, metric, _ in formulae()},
        "unmapped PDF fact",
    )
    for key in BASIC:
        pdf = cells[key + ".current"]["pdf"]
        require(bool(pdf) == (key in facts), "cell not registered")
        if pdf:
            require(
                D(pdf["value"]) == D(facts[key]["value"])
                and [pdf["locator"]] == facts[key]["lineage"],
                "base fact changed",
            )
    for key, metric, refs in formulae():
        unit = (
            "倍"
            if metric == "cash_profit_ratio"
            else "百分点"
            if metric.endswith("_delta")
            else "%"
        )
        day = src.effective.isoformat()
        inputs = [cells[slot] for slot in refs]
        is_extra = metric == "adjusted_profit_yoy"
        pdf = facts.get(metric)
        if all(item["pdf"] for item in inputs):
            value = calculate(metric, [D(item["pdf"]["value"]) for item in inputs])
            if is_extra and value is not None:
                pdf = {"value": value, "unit": unit, "inputs": refs}
            elif value is not None:
                require(
                    pdf
                    and D(pdf["value"]) == value
                    and pdf["unit"] == unit
                    and pdf["lineage"] == [item["pdf"]["locator"] for item in inputs],
                    "PDF formula or input disagreement",
                )
            else:
                require(pdf is None, "invalid denominator produced value")
        else:
            require(pdf is None, "incomplete PDF lineage")
        item = {
            "metric": metric,
            "unit": unit,
            "inputs": refs,
            "period_end": day,
            "sample": sample(applicable(key, bank), pdf, is_extra),
            "pdf": pdf,
            "source": {},
        }
        for provider in ORDERS:
            if key in BASIC:
                direct = measure(catalog, provider, key, day, bank, growth=True)
            else:
                direct = ratio(catalog, provider, metric, day, bank)
            recalculated = computed(metric, [i["source"][provider] for i in inputs], unit)
            item["source"][provider] = {
                "direct": compare(pdf, direct),
                "recomputed": compare(pdf, recalculated),
            }
        yield item
