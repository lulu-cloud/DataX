"""Opt-in, single-process public interface trial. The offline reader needs no SDK."""

import argparse
import inspect
import json
import os
import re
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

SDK = "1.20.97"
CN = "https://www.cninfo.com.cn/data20/"
SINA = "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022"
ALLOWED = {
    "emweb.securities.eastmoney.com",
    "datacenter.eastmoney.com",
    "www.cninfo.com.cn",
    "quotes.sina.cn",
}
EM = {
    "balance": "stock_balance_sheet_by_report_em",
    "income": "stock_profit_sheet_by_report_em",
    "cash": "stock_cash_flow_sheet_by_report_em",
    "main": "stock_financial_analysis_indicator_em",
    "business": "stock_zygc_em",
}
SHEETS = {"income": "利润表", "balance": "资产负债表", "cash": "现金流量表"}
CN_TABLES = {
    "identity": "companyOverview/getCompanyInfo",
    "main": "financialData/getMainIndicators",
    "income": "financialData/getIncomeStatement",
    "balance": "financialData/getBalanceSheets",
    "cash": "financialData/getCashFlowStatement",
    "profile": "companyOverview/getCompanyIntroduction",
    "capital": "stockholderCapital/getStockStructure",
    "holders": "stockholderCapital/getStockholderNum",
}


def now():
    return datetime.now(UTC).isoformat()


def put(path: Path, payload):
    with path.open("x", encoding="utf-8") as f:
        json.dump(payload, f, allow_nan=False, ensure_ascii=False, indent=2)


def tag(payload):
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class StopAccess(Exception):
    """Respect a denial or a non-data response. Do not switch identities or retry."""


class Capture:
    def __init__(self, root: Path, client, fiscal_year: int):
        self.root, self.client = root, client
        self.window = (f"{fiscal_year - 1}-12-31", f"{fiscal_year + 1}-09-30")
        self.blocked = set()
        self.requests = []
        self.last = 0.0
        self.delay = 2.0
        for folder in ["wire", "calls"]:
            (root / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in (root / "wire").glob("*/meta.json"):
            record = json.loads(path.read_text())
            if record.get("blocked"):
                self.blocked.add(record["host"])

    def _load(self, path, spec):
        meta = json.loads((path / "meta.json").read_text())
        if (
            meta["request"] != spec
            or meta["status"] != 200
            or meta.get("blocked")
            or meta.get("error")
        ):
            raise StopAccess("cached_failure")
        raw = (path / "body").read_bytes()
        if sha256(raw).hexdigest() != meta["sha256"]:
            raise ValueError("damaged cache")
        return raw

    def _fetch(self, path, spec, host):
        # No redirects, no automatic retries. Failures and interruptions have identities too.
        if host in self.blocked:
            raise StopAccess("host_paused")
        path.mkdir(mode=0o700)
        time.sleep(max(0, self.delay + self.last - time.monotonic()))
        meta = {"host": host, "request": spec, "start": now(), "status": None}
        start = time.monotonic()
        try:
            response = self.client.get(**spec, allow_redirects=False, timeout=(8, 25))
            raw = response.content
            with (path / "body").open("xb") as f:
                f.write(raw)
            meta.update(
                status=response.status_code,
                bytes=len(raw),
                sha256=sha256(raw).hexdigest(),
            )
            if response.status_code != 200:
                if response.status_code in (401, 403, 407, 412, 429, 451):
                    self.blocked.add(host)
                raise StopAccess("http_status")
            if not spec["url"].endswith("/Index") and raw.lstrip()[:1] != b"{":
                self.blocked.add(host)
                raise StopAccess("not_json")
            return raw
        except Exception as e:
            meta["error"] = type(e).__name__
            raise
        finally:
            self.last = time.monotonic()
            self.delay = 10.0 if "error" in meta else 2.0
            meta.update(
                end=now(),
                ms=round(1000 * (self.last - start), 3),
                blocked=host in self.blocked,
            )
            put(path / "meta.json", meta)
            print(host, spec["url"].rsplit("/", 1)[-1], meta["status"], meta.get("bytes"))

    def get(self, url, params):
        import requests

        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc not in ALLOWED:
            raise ValueError("unexpected endpoint")
        spec = dict(url=url, params=params)
        key = tag(spec)
        path = self.root / "wire" / key
        if not path.exists() and parsed.netloc in self.blocked:
            raise StopAccess("host_paused")
        self.requests.append(key)
        raw = (
            self._load(path, spec) if path.exists() else self._fetch(path, spec, parsed.netloc)
        )
        # Only bound the SDK's date catalogue. Preserve the HTTP bytes before filtering.
        if url.endswith("DateAjaxNew"):
            catalogue = json.loads(raw)
            catalogue["data"] = [
                row
                for row in catalogue["data"]
                if self.window[0] <= row["REPORT_DATE"][:10] <= self.window[1]
            ]
            raw = json.dumps(catalogue).encode()
        result = requests.Response()
        result.status_code = 200
        result._content = raw
        result.encoding = "utf-8"
        return result

    def run(self, symbol, supplier, dataset, func, kwargs):
        filename = self.root / "calls" / f"{symbol}.{supplier}.{dataset}.json"
        if filename.exists():
            cached = json.loads(filename.read_text())
            if cached["window"] != list(self.window) or cached["params"] != kwargs:
                raise ValueError("different sample, choose an empty output directory")
            return cached
        self.requests = []
        context = {
            "symbol": symbol,
            "source": supplier,
            "dataset": dataset,
            "function": func.__name__,
            "signature": str(inspect.signature(func)),
            "params": kwargs,
            "requests": self.requests,
            "window": self.window,
            "sdk": SDK if func.__module__.startswith("akshare.") else None,
            "start": now(),
        }
        try:
            result = func(**kwargs)
            if isinstance(result, list):
                context["rows"] = len(result)
                if dataset == "identity" and result:
                    context["template"] = result[0].get("F002N")
            else:
                context.update(columns=list(result.columns), rows=len(result))
            context["outcome"] = "ok" if context["rows"] else "empty"
        except StopAccess as e:
            context["outcome"] = str(e)
        except Exception as e:
            self.delay = 10.0
            context.update(outcome="error", error=type(e).__name__)
        context["end"] = now()
        put(filename, context)
        print(symbol, supplier, dataset, context["outcome"], context.get("rows"))
        return context

    def cninfo(self, dataset, code, template=None):
        params = {"scode": code}
        if template is not None:
            params["sign"] = template  # Statement template from the public company profile.
        result = self.get(CN + CN_TABLES[dataset], params).json()["data"]
        if result["resultMsg"] != "success" or not isinstance(result["records"], list):
            raise ValueError("unsuccessful upstream envelope")
        return result["records"]

    def sina_metrics(self, code):
        # The SDK stock_financial_abstract always prepends 'sh'. Keep the actual market.
        params = dict(paperCode=code, source="gjzb", type="0", page="1", num="1000")
        return self.get(SINA, params).json()["result"]["data"]["report_date"]

    def run_all(self, sdk, symbol, supplier):
        code, market = symbol.split(".")
        if supplier == "em":
            for name, method in EM.items():
                params = dict(symbol=market + code)
                if name == "main":
                    params = dict(symbol=symbol, indicator="按报告期")
                self.run(symbol, supplier, name, getattr(sdk, method), params)
        elif supplier == "sina":
            for name, title in SHEETS.items():
                self.run(
                    symbol,
                    supplier,
                    name,
                    sdk.stock_financial_report_sina,
                    dict(symbol=market.lower() + code, indicator=title),
                )
            self.run(
                symbol, supplier, "main", self.sina_metrics, dict(code=market.lower() + code)
            )
        else:
            template = None
            for name in CN_TABLES:
                params = dict(dataset=name, code=code)
                if name in {*SHEETS, "main"}:
                    if template not in (1, 2):
                        continue
                    params["template"] = template
                value = self.run(symbol, supplier, name, self.cninfo, params)
                if name == "identity":
                    template = value.get("template")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--online", action="store_true", required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--sources", nargs="+", choices=["cn", "sina", "em"], required=True)
    args = parser.parse_args()
    if len(args.symbols) > 7 or not all(
        re.fullmatch(r"\d{6}\.(SH|SZ)", s) for s in args.symbols
    ):
        parser.error("expected at most seven qualified symbols")
    os.umask(0o077)

    import akshare as ak
    import requests
    from akshare.utils import http

    if ak.__version__ != SDK:
        raise RuntimeError("check SDK version before using")
    with requests.Session() as session:
        # A public data experiment must not inherit HTTP credentials from .netrc.
        session.auth = lambda request: request
        capture = Capture(args.output, session, args.year)
        with patch.object(http, "get", capture.get):
            for symbol in dict.fromkeys(args.symbols):
                for source in dict.fromkeys(args.sources):
                    capture.run_all(ak, symbol, source)


if __name__ == "__main__":
    main()
