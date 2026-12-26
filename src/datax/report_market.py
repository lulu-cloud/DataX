"""Bounded, retrospective market data for financial report research, never a backtest."""

import argparse
import json
import os
from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from pathlib import Path
from tempfile import NamedTemporaryFile

from ._objects import digest, sync_directory
from .catalog import timestamp
from .csv_source import CsvInput, _parse_window
from .csv_store import _reasons
from .market import CLOSE, WINDOWS, ZONE, encode
from .metrics import calculate
from .report_calendar import CALENDAR, END, SESSIONS, START
from .report_chart import ChartInput

# Field, required consecutive sessions, unit, public definition.
_RULES = {
    "OPEN": ("open", 1, "CNY", "当日开盘价"),
    "HIGH": ("high", 1, "CNY", "当日最高价"),
    "LOW": ("low", 1, "CNY", "当日最低价"),
    "CLOSE": ("close", 1, "CNY", "当日收盘价"),
    "VOLUME": ("volume", 1, "share", "当日成交量"),
    "AMOUNT": ("amount", 1, "CNY", "当日成交额"),
    **{f"MA{n}": ("close", n, "CNY", f"含当日的{n}个交易日收盘均值") for n in (5, 20, 60)},
    **{
        f"RETURN{n}": ("close", n + 1, "ratio", f"当日收盘除以{n}个交易日前收盘再减一")
        for n in (5, 20, 60)
    },
    "VOLATILITY20": ("close", 21, "ratio", "截至当日20个日简单收益率的总体标准差，未年化"),
    "DRAWDOWN60": (
        "close",
        60,
        "ratio",
        "含当日60个收盘价中从在先峰值到其后低点的最大跌幅，正值表示回撤",
    ),
    "REL_VOLUME20": ("volume", 21, "ratio", "当日成交量除以前20个交易日平均成交量再减一"),
}
_POST = ("RETURN5", "RETURN20", "RETURN60")
_SCHEMA = "market.v1"


def _compute(name: str, values: tuple[Decimal, ...]) -> str:
    if len(values) == 1:
        return format(values[0], "f")
    if name in WINDOWS:
        return format(calculate(name, values), "f")
    with localcontext(Context(prec=40, rounding=ROUND_HALF_EVEN)):
        if name.startswith("MA"):
            value = sum(values) / len(values)
        elif name.startswith("RETURN"):
            value = values[-1] / values[0] - 1
        elif name == "VOLATILITY20":
            daily = [b / a - 1 for a, b in zip(values[:-1], values[1:], strict=True)]
            mean = sum(daily) / len(daily)
            value = (sum((x - mean) ** 2 for x in daily) / len(daily)).sqrt()
        elif name == "DRAWDOWN60":
            peak = values[0]
            value = Decimal(0)
            for close in values[1:]:
                peak = max(peak, close)
                value = max(value, 1 - close / peak)
        elif name == "REL_VOLUME20":
            value = values[-1] * 20 / sum(values[:-1]) - 1
        else:
            raise ValueError("unsupported metric")
        return format(value.quantize(Decimal("0.00000001")), "f")


def _project(window: list[dict], name: str) -> dict:
    field, size, _, _ = _RULES[name]
    samples = window[-size:]
    reasons = {"warmup"} if len(samples) < size else set()
    reasons.update(reason for s in samples for reason in s["reasons"])
    bars = [s["candidates"][0] for s in samples if not s["reasons"]]
    if len({b["reported_source"] for b in bars}) > 1:
        reasons.add("mixed_sources")
    if field in ("volume", "amount") and any(b[field] is None for b in bars):
        reasons.add(
            "not_provided"
            if any(b.get("conversion") == "not_provided" for b in bars)
            else "unknown_units"
        )
    return {
        "start": samples[0]["day"],
        "value": None if reasons else _compute(name, tuple(Decimal(b[field]) for b in bars)),
        "quality": sorted(reasons) or ["ok"],
    }


def _input(bar: dict, field: str) -> dict:
    loc = bar["locator"]
    return {
        "day": bar["day"],
        "line": loc["line"],
        "end_line": loc["end_line"],
        "row_sha256": loc["row_digest"],
        **({"json_pointer": loc["json_pointer"]} if "json_pointer" in loc else {}),
        "channel": loc["channel"],
        "provider": bar["reported_source"],
        "basis": bar["basis"],
        "close": bar["close"],
        "value": str(bar[field]),
    }


class Market:
    """Compute once from an explicitly selected file. All views are independent copies."""

    @classmethod
    def read(cls, path: Path, symbol: str, *, simulated: bool = False) -> "Market":
        if path.suffix == ".json":
            return cls(ChartInput.read(path, symbol, simulated=simulated))
        return cls(CsvInput.read(path, symbol, "archive", simulated=simulated))

    def __init__(self, file: CsvInput | ChartInput):
        imported = datetime.now(UTC)
        self._imported = imported.astimezone(ZONE)
        if type(file) is CsvInput:
            self._manifest = file.manifest()
            basis = "forward"
            archive, bars = _parse_window(file, imported, START, END, SESSIONS)
        elif type(file) is ChartInput:
            basis = "unadjusted"
            self._manifest, archive, bars = file.parse(imported)
        else:
            raise ValueError("expected one authorized market file")
        self._raw = {}
        parsed = datetime.now(UTC)
        grouped = defaultdict(list)
        self._issues = []
        for bar in bars:
            # Slice offsets are private, never present them as original file offsets.
            loc = bar["locator"]
            start = loc.pop("offset")
            key = (loc["line"], loc.get("json_pointer"))
            self._raw[key] = archive[start : start + loc["size"]]
            if bar["day"] in SESSIONS:
                grouped[bar["day"]].append(bar)
            else:
                self._issues.append(bar)
        self._rows = []
        for day in SESSIONS:
            if datetime.combine(date.fromisoformat(day), CLOSE, ZONE) > self._imported:
                break
            candidates = grouped[day]
            row = {
                "day": day,
                "candidates": candidates,
                "reasons": _reasons(candidates, basis),
            }
            self._rows.append(row)
            window = self._rows[-61:]
            row["metrics"] = {key: _project(window, key) for key in _RULES}
        computed = datetime.now(UTC)
        if not imported <= parsed <= computed:
            raise ValueError("market processing clock moved backwards")
        self._parsed = timestamp(parsed)
        # A file imported before close can normalize differently from the same bytes later.
        # Pin observed quality and values as well as the original content and definitions.
        version = encode(
            [
                _SCHEMA,
                CALENDAR,
                SESSIONS,
                _RULES,
                _POST,
                basis,
                self._manifest,
                digest(encode(bars).encode()),
            ]
        )
        self._meta = {
            "symbol": file.symbol,
            "retrospective_only": True,
            "basis": basis,
            "source": self._manifest["channel"],
            "fetched_at": self._manifest["fetched_at"],
            "file": self._manifest["file"],
            "file_sha256": self._manifest["file_digest"],
            "snapshot": digest(version.encode()),
            "calendar": CALENDAR,
            "imported_at": timestamp(imported),
            "computed_at": timestamp(computed),
            "simulated": file.simulated,
        }

    def _limit(self, cutoff: date) -> int:
        if (
            type(cutoff) is not date
            or not START <= cutoff <= END
            or cutoff > self._imported.date()
        ):
            raise ValueError("cutoff outside calendar or after import")
        count = bisect_right(SESSIONS, cutoff.isoformat())
        if count > len(self._rows):
            raise ValueError("cutoff includes a session that has not yet closed")
        return count

    def history(self, cutoff: date) -> dict:
        """All public results and candidate details up to this day; no future observations."""
        limit = self._limit(cutoff)
        return deepcopy(
            {
                "schema": "market.history.v1",
                **self._meta,
                "cutoff": cutoff.isoformat(),
                "source_version": self._manifest,
                "parsed_at": self._parsed,
                "rules": {
                    key: dict(field=field, sessions=size, unit=unit, definition=definition)
                    for key, (field, size, unit, definition) in _RULES.items()
                },
                "rows": self._rows[:limit],
                "issues": [
                    b for b in self._issues if not b["day"] or b["day"] <= cutoff.isoformat()
                ],
            }
        )

    def _metric(self, index: int, name: str, phase: str) -> dict:
        row = self._rows[index]
        result = row["metrics"][name]
        field, size, unit, rule = _RULES[name]
        inputs = []
        if result["value"] is not None:
            inputs = [
                _input(r["candidates"][0], field)
                for r in self._rows[index + 1 - size : index + 1]
            ]
        scope = (
            "披露日前最后一个交易日为终点" if phase == "PRE" else "披露日后首个交易日收盘为起点"
        )
        label = (
            "未复权，公司行为未知，价格变化非总回报"
            if self._meta["basis"] == "unadjusted"
            else "前复权标记，调整因子与版本未知"
        )
        return {
            "name": f"{phase}_{name}",
            "day": row["day"],
            **deepcopy(result),
            "unit": unit,
            "definition": f"{scope}，{rule}。{label}，仅事后对照，不作归因。",
            "inputs": inputs,
        }

    def at(self, disclosed_on: date, cutoff: date) -> dict:
        """Select precomputed metrics without using the date-only disclosure session."""
        limit = self._limit(cutoff)
        if type(disclosed_on) is not date or not START <= disclosed_on <= cutoff:
            raise ValueError("missing or future disclosure")
        disclosure = disclosed_on.isoformat()
        before = bisect_left(SESSIONS, disclosure) - 1
        after = bisect_right(SESSIONS, disclosure)
        items = [self._metric(before, name, "PRE") for name in _RULES] if before >= 0 else []
        for name in _POST:
            end = after + _RULES[name][1] - 1
            if end < limit:
                items.append(self._metric(end, name, "POST"))
        return {
            "schema": _SCHEMA,
            **self._meta,
            "disclosed_on": disclosure,
            "cutoff": cutoff.isoformat(),
            "metrics": items,
        }

    def expand(
        self,
        packet: dict,
        name: str,
        index: int,
        *,
        disclosed_on: date,
        cutoff: date,
        allow_raw: bool = False,
    ) -> bytes:
        """Read a verified record from the same pinned market view and trusted date scope."""
        if allow_raw is not True:
            raise PermissionError("raw market access not authorized")
        trusted = self.at(disclosed_on, cutoff)
        if encode(packet) != encode(trusted):
            raise ValueError("packet does not match the requested disclosure and market view")
        metric = next((m for m in trusted["metrics"] if m["name"] == name), None)
        if not metric or type(index) is not int or not 0 <= index < len(metric["inputs"]):
            raise ValueError("no such market input")
        locator = metric["inputs"][index]
        raw = self._raw[locator["line"], locator.get("json_pointer")]
        if digest(raw) != locator["row_sha256"]:
            raise ValueError("raw market digest mismatch")
        return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", type=Path)
    source.add_argument("--chart-json", type=Path)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--simulated", action="store_true", help="mark synthetic input")
    parser.add_argument("--cutoff", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if (
        args.csv
        and args.csv.suffix != ".csv"
        or args.chart_json
        and args.chart_json.suffix != ".json"
    ):
        parser.error("market file and source profile differ")
    market = Market.read(args.csv or args.chart_json, args.symbol, simulated=args.simulated)
    data = market.history(args.cutoff)
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # Private staging and atomic create-only publication, including on write failure.
    with NamedTemporaryFile(dir=args.output.parent, prefix=".market-") as temp:
        temp.write(content.encode())
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, args.output)
    sync_directory(args.output.parent)
    print("retrospective_only", len(data["rows"]), "sessions", data["snapshot"])


if __name__ == "__main__":
    main()
