"""Explicit field map for this comparison only. Never coerce a missing cell to zero."""

from decimal import Decimal, InvalidOperation

from datax.reports.statements import BALANCE

from .archive import SINA_TABLE

# Statement, EM key, Sina key AND printed title, CNINFO row name.
BASIC = {
    "revenue": ("income", "OPERATE_INCOME", "BIZINCO", "营业收入", "营业收入"),
    "cost": ("income", "OPERATE_COST", "BIZCOST", "营业成本", None),
    "profit": (
        "income",
        "PARENT_NETPROFIT",
        "PARENETP",
        "归属于母公司所有者的净利润",
        "归属母公司净利润",
    ),
    "adjusted_profit": ("income", "DEDUCT_PARENT_NETPROFIT", "NPCUT", "扣非净利润", None),
    "net_profit": ("income", "NETPROFIT", "NETPROFIT", "净利润", None),
    "rd": ("income", "RESEARCH_EXPENSE", "DEVEEXPE", "研发费用", None),
    "operating_cash_flow": (
        "cash",
        "NETCASH_OPERATE",
        "MANANETR",
        "经营活动产生的现金流量净额",
        "经营活动产生的现金流量净额",
    ),
    "capex": (
        "cash",
        "CONSTRUCT_LONG_ASSET",
        "ACQUASSETCASH",
        "购建固定资产、无形资产和其他长期资产所支付的现金",
        None,
    ),
    "net_interest_income": ("income", "INTEREST_NI", "NETINTEINCO", "净利息收入", "利息净收入"),
    "receivables": ("balance", "ACCOUNTS_RECE", "ACCORECE", "应收账款", None),
    "inventory": ("balance", "INVENTORY", "INVE", "存货", None),
    "contract_liabilities": ("balance", "CONTRACT_LIAB", "CONTRACTLIAB", "合同负债", None),
}
EXTRA = {
    # Dataset, scope, unit, identifiers in EM, Sina and CNINFO order.
    "roe_weighted": ("main", "any", "%", "ROEJQ", "ROEWEIGHTED", "F067N"),
    "roa_label": ("main", "any", "%", "ZZCJLL", "ROA", "F016N"),
    "sina_np_avg_assets": ("main", "any", "%", None, "NPTOAVGTA", None),
    "sina_np_incl_minority_avg_assets": ("main", "any", "%", None, "NPCONMSTOAVGTA", None),
    "debt_asset_ratio": ("main", "any", "%", "ZCFZL", "ASSLIABRT", "F041N"),
    "inventory_turnover": ("main", "company", "次", "CHZZL", "INVTURNRT", "F023N"),
    "ar_turnover": ("main", "company", "次", "YSZKZZL", "ACCRECGTURNRT", "F022N"),
    "fcff_forward": ("main", "company", "待核", "FCFF_FORWARD", None, None),
    "fcff_back": ("main", "company", "待核", "FCFF_BACK", None, None),
    "fcff_per_share": ("main", "company", "元/股", None, "FCFFPS", None),
    "goodwill": ("balance", "any", "元", "GOODWILL", "GOODWILL", None),
    "fixed_asset": ("balance", "any", "元", "FIXED_ASSET", "FIXEDASSECLEATOT", None),
    "construction": ("balance", "any", "元", "CIP", "CONSPROGTOT", None),
    "prepayment": ("balance", "company", "元", "PREPAYMENT", "PREP", None),
    "sales_receipts": ("cash", "company", "元", "SALES_SERVICES", "LABORGETCASH", None),
    "purchase_payments": ("cash", "company", "元", "BUY_SERVICES", "LABOPAYC", None),
    "interest_and_fees_received": (
        "cash",
        "bank",
        "元",
        "RECEIVE_INTEREST_COMMISSION",
        "CHARINTECASH",
        None,
    ),
    "interest_and_fees_paid": (
        "cash",
        "bank",
        "元",
        "PAY_INTEREST_COMMISSION",
        "PAYINTECASH",
        None,
    ),
    "share_capital": (
        "balance",
        "any",
        "元",
        "SHARE_CAPITAL",
        "PAIDINCAPI",
        "实收资本（或股本）",
    ),
    "total_income": (
        "income",
        "company",
        "元",
        "TOTAL_OPERATE_INCOME",
        "BIZTOTINCO",
        "营业总收入",
    ),
    "total_cost": ("income", "company", "元", "TOTAL_OPERATE_COST", "BIZTOTCOST", "营业总成本"),
    "sina_cost_caption": ("main", "company", "元", None, "BIZTOTCOST", None),
    "sina_cash_parent_ratio": ("main", "any", "倍", None, "OPNCFTONP", None),
    "em_relative_gm": ("main", "company", "%", "XSMLL_TB", None, None),
    "em_earnings_quarter_growth": ("main", "any", "%", "DJD_DPNP_YOY", None, None),
}


SINA_INDICATORS = {
    "NPCUT": "扣非净利润",
    "SGPMARGIN": "毛利率",
    "SNPMARGINCONMS": "销售净利率",
    "OPNCFTONP": "经营活动净现金/归属母公司的净利润",
    "NPTOAVGTA": "总资产净利率_平均",
    "NPCONMSTOAVGTA": "总资产净利率_平均(含少数股东损益)",
}


def applicable(metric, bank):
    if not bank:
        return metric != "net_interest_income"
    return metric not in {"cost", "rd", "receivables", "inventory", "gross_margin"}


def field(series, day, name, unit, *, title=None, yoy=False):
    """Capture every unambiguous original pointer. Repeated labels need agreement."""
    record = {"source": series.source, "dataset": series.dataset, "period": day, "field": name}
    if series.outcome != "ok":
        return record | {"issue": "request_" + series.outcome}
    if name is None:
        return record | {"issue": "field_not_mapped"}
    row = series.rows.get(day)
    if row is None:
        return record | {"issue": "period_absent"}
    record.update(
        **row.packet,
        field=name,
        notice=row.notice,
        updated=row.updated,
        report_source=row.report_source,
    )
    if row.issue:
        return record | {"issue": row.issue}
    cells, pointers, labels, sheets = [], [], [], []
    if series.source == "sina":
        attr = "item_tongbi" if yoy else "item_value"
        for i, obj in enumerate(row.fields):
            if obj["item_field"] == name:
                labels.append(obj.get("item_title"))
                sheets.append(obj.get("item_source"))
                if attr in obj:
                    cells.append(obj[attr])
                    pointers.append(f"{row.pointer}/data/{i}/{attr}")
    elif isinstance(row.fields, list):
        for i, obj in enumerate(row.fields):
            if obj["index"].strip() == name and day[:4] in obj:
                cells.append(obj[day[:4]])
                pointers.append(f"{row.pointer}/{i}/{day[:4]}")
    elif name in row.fields:
        cells.append(row.fields[name])
        pointers.append(f"{row.pointer}/{name}")
    if not cells:
        return record | {"issue": "field_absent"}
    record.update(pointers=pointers, labels=labels, raw=cells[0])
    if series.source == "sina":
        record["item_sources"] = sheets
        origin = SINA_TABLE[series.dataset]
        if series.dataset != "main" and any(s != origin for s in sheets):
            return record | {"issue": "metric_mismatch"}
        if name in SINA_INDICATORS:
            title = SINA_INDICATORS[name]
            if any(s != "ysb" for s in sheets):
                return record | {"issue": "metric_mismatch"}
    if title and any(c != title for c in labels):
        return record | {"issue": "metric_mismatch"}
    if any(c != cells[0] for c in cells):
        return record | {"issue": "multiple_values", "raw": cells}
    raw = cells[0]
    if raw is None or raw in ("", "--"):
        return record | {"issue": "upstream_null"}
    try:
        v = Decimal(str(raw))
    except InvalidOperation:
        return record | {"issue": "invalid_number"}
    if not v.is_finite():
        return record | {"issue": "invalid_number"}
    scale, original = 1, unit
    if series.source == "cn" and unit == "元":
        scale, original = 10000, "万元"
    elif yoy and series.source == "sina":
        scale, original = 100, "ratio"
    return record | {"raw_unit": original, "scale": scale, "value": v * scale, "unit": unit}


def measure(catalog, source, metric, day, bank, *, growth=False):
    """No substitution by a total, a bank expense, or a quarter-only figure."""
    if not applicable(metric, bank):
        return {"issue": "NOT_APPLICABLE"}
    ds, em, sina, label, cn = BASIC[metric]
    mismatch = None
    if source == "em":
        selected = field(
            catalog[source, ds], day, em + ("_YOY" if growth else ""), "%" if growth else "元"
        )
    elif source == "sina":
        if metric == "profit" and bank:
            sina, label = "NETPARECOMPPROF", "归属于母公司的净利润"
        if metric == "capex" and bank:
            label = label.replace("所支付", "支付")
        if metric == "adjusted_profit":
            ds = "main"
        selected = field(
            catalog[source, ds], day, sina, "%" if growth else "元", title=label, yoy=growth
        )
    elif growth:
        key = {"revenue": "F052N", "net_profit": "F053N"}.get(metric)
        selected = field(catalog[source, "main"], day, key, "%")
        if metric == "net_profit" or metric == "revenue" and not bank:
            mismatch = "unconfirmed_formula"
    else:
        if not bank and metric in ("revenue", "cost"):
            cn = "营业总收入" if metric == "revenue" else "营业总成本"
            mismatch = "metric_mismatch"
        selected = field(catalog[source, ds], day, cn, "元")
    if growth and metric in BALANCE and not day.endswith("12-31"):
        mismatch = "period_mismatch"
    if "issue" not in selected:
        if mismatch:
            selected["issue"] = mismatch
        if metric == "capex" and not growth and selected["value"] < 0:
            selected["issue"] = "cash_direction"
    return selected


def ratio(catalog, source, metric, day, bank):
    if not applicable(metric.removesuffix("_delta"), bank):
        return {"issue": "NOT_APPLICABLE"}
    if metric.endswith("_delta"):
        return {"issue": "field_not_mapped"}
    keys = {
        "gross_margin": ["XSMLL", "SGPMARGIN", "F078N"],
        "net_margin": ["XSJLL", "SNPMARGINCONMS", "F017N"],
        "cash_profit_ratio": ["NCO_NETPROFIT", "OPNCFTONP", None],
    }
    i = ("em", "sina", "cn").index(source)
    unit = "倍" if metric == "cash_profit_ratio" else "%"
    result = field(catalog[source, "main"], day, keys[metric][i], unit)
    if "issue" not in result:
        if source == "cn" and metric == "net_margin":
            result["issue"] = "unconfirmed_formula"
        if source == "sina" and metric == "cash_profit_ratio":
            result["issue"] = "metric_mismatch"
    return result


def extras(catalog, source, day, bank):
    result = {}
    i = ("em", "sina", "cn").index(source)
    for metric, (ds, scope, unit, *fields) in EXTRA.items():
        if (scope == "bank" and not bank) or (scope == "company" and bank):
            result[metric] = {"issue": "NOT_APPLICABLE"}
        else:
            key = fields[i]
            if source == "sina" and bank:
                key = {
                    "share_capital": "CAPISTOCK",
                    "fixed_asset": "FIXEDASSENET",
                    "construction": "CONSPROG",
                }.get(metric, key)
            result[metric] = field(catalog[source, ds], day, key, unit)
    return result
