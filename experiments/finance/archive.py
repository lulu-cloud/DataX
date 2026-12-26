"""Read the bounded HTTP trace offline. Validate identities before exposing field pointers."""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from .capture import CN, CN_TABLES, EM, SDK, SHEETS, SINA, tag

ORDERS = {"em": list(EM), "sina": [*SHEETS, "main"], "cn": list(CN_TABLES)}
SINA_TABLE = {"income": "lrb", "cash": "llb", "balance": "fzb", "main": "gjzb"}
EM_TABLE = {"income": "lrb", "cash": "xjllb", "balance": "zcfzb"}
EM_BASE = "https://emweb.securities.eastmoney.com/PC_HSF10/"
EM_MAIN = "https://datacenter.eastmoney.com/securities/api/data/get"
QUARTERS = {"one": "03-31", "middle": "06-30", "three": "09-30", "year": "12-31"}
REPORT = {"03-31": "一季报", "06-30": "中报", "09-30": "三季报", "12-31": "年报"}


def require(ok, what):
    if not ok:
        raise ValueError(what)


def unique(pairs):
    record = dict(pairs)
    require(len(record) == len(pairs), "duplicate JSON keys")
    return record


def decode(raw):
    return json.loads(raw, parse_float=Decimal, object_pairs_hook=unique)


def digest(data):
    return sha256(data).hexdigest()


def dates(values):
    return {
        "first": min(values, default=None),
        "last": max(values, default=None),
        "count": len(set(values)),
    }


@dataclass
class Row:
    packet: dict
    pointer: str
    fields: dict | list
    notice: str | None = None
    updated: str | int | None = None
    issue: str | None = None
    report_source: str | None = None


@dataclass
class Series:
    source: str
    dataset: str
    symbol: str
    outcome: str
    rows: dict[str, Row] = field(default_factory=dict)
    catalogue: list[str] = field(default_factory=list)
    actual: list[str] = field(default_factory=list)
    extra: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def insert(self, day, row):
        date.fromisoformat(day)
        if day in self.rows:
            row.issue = "multiple_versions"
        self.rows[day] = row

    def history(self):
        result = {"outcome": self.outcome}
        if self.source == "cn" and self.dataset in {
            "profile",
            "identity",
            "capital",
            "holders",
        }:
            result.update(self.metadata, rows=len(self.extra))
            if self.dataset in {"profile", "identity"}:
                return result
            if self.metadata:
                result.update(self.observed_days())
        else:
            result["listed"] = dates(self.catalogue)
        result["received"] = dates(self.actual)
        if self.dataset != "capital":
            result["per_period"] = {
                md: dates([d for d in self.actual if d.endswith(md)]) for md in REPORT
            }
        return result

    def observed_days(self):
        """Distinct dates and event rows differ when two changes take effect on one day."""
        instant = datetime.fromisoformat(self.metadata["observed_at"])
        require(instant.utcoffset() is not None, "observation needs a time zone")
        observed = instant.astimezone(ZoneInfo("Asia/Shanghai")).date()
        reached, future = [], []
        for i, day in enumerate(self.actual):
            if date.fromisoformat(day) > observed:
                future.append({"date": day, "pointer": f"/data/records/{i}"})
            else:
                reached.append(day)
        result = {
            "data_from": min(reached, default=None),
            "data_to": max(reached, default=None),
            "future_dates_excluded": future,
        }
        if self.dataset == "capital":
            result["events"] = {
                "received": len(self.actual),
                "on_or_before_observation": len(reached),
                "after_observation": len(future),
            }
        return result


def packet(root, key, request_log):
    require(re.fullmatch("[0-9a-f]{64}", key), "unsafe request key")
    base = root / "wire" / key
    meta = json.loads((base / "meta.json").read_bytes(), object_pairs_hook=unique)
    require(tag(meta["request"]) == key, "request metadata changed")
    raw = b""
    if meta.get("sha256"):
        raw = (base / "body").read_bytes()
        require(len(raw) == meta["bytes"] and digest(raw) == meta["sha256"], "body changed")
    require(
        datetime.fromisoformat(meta["start"]) <= datetime.fromisoformat(meta["end"]),
        "clock reversal",
    )
    request_log[key] = meta
    return {"request": key, "sha256": meta.get("sha256"), "observed_at": meta["end"]}, raw


def _sina(series, spec, payload, wire, window):
    kind = SINA_TABLE[series.dataset]
    code, exchange = series.symbol.split(".")
    require(
        spec
        == {
            "url": SINA,
            "params": {
                "paperCode": exchange.lower() + code,
                "source": kind,
                "type": "0",
                "page": "1",
                "num": "1000",
            },
        },
        "unexpected Sina code or dataset",
    )
    data = payload["result"]
    require(data["status"]["code"] == 0, "Sina failure")
    data = data["data"]
    for descriptor in data["report_date"]:
        key = descriptor["date_value"]
        day = date.fromisoformat(key).isoformat()
        series.catalogue.append(day)
        report = data["report_list"].get(key)
        if report is None:
            continue
        series.actual.append(day)
        if window[0] <= day <= window[1]:
            issue = None
            if report.get("rType") != "合并期末":
                issue = "scope_mismatch"
            elif report.get("rCurrency") != "CNY":
                issue = "unit_mismatch"
            elif descriptor["date_type"] != int(day[5:7]) // 3:
                issue = "period_mismatch"
            elif series.dataset in SHEETS and report.get("data_source") != "定期报告":
                issue = "unconfirmed_statement"
            series.insert(
                day,
                Row(
                    wire,
                    f"/result/data/report_list/{key}",
                    report["data"],
                    date.fromisoformat(report["publish_date"]).isoformat()
                    if report.get("publish_date")
                    else None,
                    report.get("update_time"),
                    issue,
                    report.get("data_source"),
                ),
            )


def _cn(series, spec, payload, wire, bank, window):
    ds = series.dataset
    code = series.symbol[:6]
    template = 2 if bank else 1
    args = {"scode": code}
    if ds in SHEETS or ds == "main":
        args["sign"] = template
    require(spec == {"url": CN + CN_TABLES[ds], "params": args}, "unexpected CNINFO request")
    require(
        payload["code"] == 200
        and payload["data"]["resultMsg"] == "success"
        and payload["path"] == "/" + CN_TABLES[ds],
        "bad CNINFO envelope",
    )
    require(
        all(next(iter(payload["params"].values())).get(k) == v for k, v in args.items()),
        "wrong CNINFO identity",
    )
    records = payload["data"]["records"]
    if ds == "identity":
        require(
            len(records) == 1
            and records[0]["SECCODE"] == code
            and records[0]["F002N"] == template,
            "wrong statement template",
        )
    if ds not in {*SHEETS, "main"}:
        series.metadata = wire
        series.extra = records
        date_key = {"holders": "ENDDATE", "capital": "VARYDATE"}.get(ds)
        if date_key:
            for obj in records:
                require(isinstance(obj.get(date_key), str), "missing CNINFO date")
                series.actual.append(date.fromisoformat(obj[date_key]).isoformat())
        return
    require(len(records) == 1, "ambiguous CNINFO data")
    for selection, md in QUARTERS.items():
        group = records[0][selection]
        pointer = f"/data/records/0/{selection}"
        if ds == "main":
            for i, obj in enumerate(group):
                day = obj["ENDDATE"]
                series.actual.append(day)
                if window[0] <= day <= window[1]:
                    series.insert(
                        day,
                        Row(
                            wire,
                            f"{pointer}/{i}",
                            obj,
                            issue=None if day.endswith(md) else "period_mismatch",
                        ),
                    )
        else:
            years = {k for obj in group for k in obj if re.fullmatch("[0-9]{4}", k)}
            for year in sorted(years):
                day = year + "-" + md
                series.actual.append(day)
                if window[0] <= day <= window[1]:
                    series.insert(day, Row(wire, pointer, group))


def _em(series, spec, payload, wire, bank, window):
    ds = series.dataset
    code, exchange = series.symbol.split(".")
    req = spec["params"]
    if ds == "main":
        require(
            spec["url"] == EM_MAIN
            and req["type"] == "RPT_F10_FINANCE_MAINFINADATA"
            and req["filter"] == f'(SECUCODE="{series.symbol}")'
            and payload["success"],
            "expect cumulative indicators by stock",
        )
        rows, pointer = payload["result"]["data"], "/result/data"
    elif ds == "business":
        require(
            spec["url"] == EM_BASE + "BusinessAnalysis/PageAjax"
            and req["code"] == exchange + code,
            "wrong EM segment identity",
        )
        rows, pointer = payload["zygcfx"], "/zygcfx"
    else:
        url = EM_BASE + "NewFinanceAnalysis/" + EM_TABLE[ds]
        require(
            req["reportDateType"] == "0"
            and req["code"] == exchange + code
            and req["companyType"] == ("3" if bank else "4"),
            "wrong EM request",
        )
        if spec["url"] == url + "DateAjaxNew":
            for item in payload["data"]:
                require(item["SECURITY_CODE"] == code, "wrong EM catalogue")
                series.catalogue.append(item["REPORT_DATE"][:10])
            return
        require(
            spec["url"] == url + "AjaxNew" and req["reportType"] == "1",
            "not a cumulative statement",
        )
        rows, pointer = payload["data"], "/data"
    for i, item in enumerate(rows):
        day = item["REPORT_DATE"][:10]
        require(
            item["SECUCODE"] == series.symbol and item["SECURITY_CODE"] == code,
            "unexpected EM company",
        )
        if ds in SHEETS:
            require(
                day in req["dates"].split(",") and day in series.catalogue,
                "unrequested or unlisted period",
            )
        series.actual.append(day)
        if not window[0] <= day <= window[1]:
            continue
        origin = f"{pointer}/{i}"
        if ds == "business":
            series.extra.append((day, Row(wire, origin, item)))
            continue
        issue = None
        if item["REPORT_TYPE"] != REPORT.get(day[5:]):
            issue = "period_mismatch"
        elif item["CURRENCY"] != "CNY":
            issue = "unit_mismatch"
        elif item["ORG_TYPE"] != ("银行" if bank else "通用"):
            issue = "wrong_industry"
        series.insert(
            day,
            Row(
                wire,
                origin,
                item,
                (item.get("NOTICE_DATE") or "")[:10] or None,
                (item.get("UPDATE_DATE") or "")[:10] or None,
                issue,
            ),
        )


def read_series(root: Path, symbol: str, bank: bool, year: int, requests, calls):
    window = [f"{year - 1}-12-31", f"{year + 1}-09-30"]
    catalog = {}
    for supplier, datasets in ORDERS.items():
        for ds in datasets:
            file = root / "calls" / f"{symbol}.{supplier}.{ds}.json"
            series = Series(supplier, ds, symbol, "not_attempted")
            catalog[supplier, ds] = series
            if not file.exists():
                continue
            call = json.loads(file.read_text(), object_pairs_hook=unique)
            require(
                (call["symbol"], call["source"], call["dataset"], call["window"])
                == (symbol, supplier, ds, window),
                "unexpected logical request",
            )
            if supplier == "em" or (supplier == "sina" and ds in SHEETS):
                require(call["sdk"] == SDK, "wrong SDK")
            series.outcome = call["outcome"]
            calls[file.name] = call
            for key in call["requests"]:
                wire, raw = packet(root, key, requests)
                meta = requests[key]
                spec = meta["request"]
                if series.outcome != "ok":
                    continue
                require(meta["status"] == 200 and not meta.get("error"), "wrong HTTP outcome")
                if supplier == "em":
                    if spec["url"] == EM_BASE + "NewFinanceAnalysis/Index":
                        code, exchange = symbol.split(".")
                        require(
                            spec["params"]["code"] == exchange.lower() + code, "wrong EM type"
                        )
                        continue
                    _em(series, spec, decode(raw), wire, bank, window)
                elif supplier == "sina":
                    _sina(series, spec, decode(raw), wire, window)
                else:
                    _cn(series, spec, decode(raw), wire, bank, window)
            if series.outcome == "ok":
                size = len(series.actual) if series.actual else len(series.extra)
                if supplier == "sina" and ds == "main":
                    size = len(series.catalogue)
                if supplier == "cn" and ds in {*SHEETS, "main"}:
                    # One envelope contains all years. Profiles and event streams count rows.
                    require(size > 0, "empty CNINFO fiscal panel")
                    size = 1
                require(call["rows"] == size, "row count differs")
    return catalog
