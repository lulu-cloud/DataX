"""Write and replay a synthetic on-disk stock CSV in a disposable directory."""

import argparse
import csv
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .csv_query import CsvQuery
from .csv_source import SESSIONS, CsvInput, identity
from .csv_store import CsvWriter
from .market import WINDOWS
from .storage import Store

FIRST = datetime(2026, 9, 10, 9, tzinfo=UTC)
SECOND = FIRST + timedelta(days=1)
SYMBOL = "609900.SH"


def sample(symbol: str = SYMBOL, *, correct: str | None = None) -> CsvInput:
    """Generated prices, explicit lot/ten-thousand-CNY field contract; no vendor data."""
    identity(symbol)
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(
        [
            "trade_date",
            "ts_code",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "vol",
            "amount",
            "adjustflag",
            "trade_status",
            "source",
            "ma5",
        ]
    )
    for i, day in enumerate(SESSIONS, 1):
        writer.writerow(
            [
                day.replace("-", ""),
                symbol,
                i,
                i + 1,
                i,
                i + int(day == correct),
                i - 1,
                12,
                "2.50",
                "3",
                "1",
                "lots",
                999,
            ]
        )
    writer.writerow(["invalid", symbol, 1, 2, 1, 2, 1, 0, 0, 3, 1, "lots", ""])
    return CsvInput(symbol, "teaching", out.getvalue().encode(), profile="lots", simulated=True)


def demonstrate(root: Path, symbol: str, day: str, metric: str, layout: str) -> None:
    if day not in SESSIONS:
        raise ValueError("choose a supported trading session")
    clock = FIRST
    store = Store(root / "trial", clock=lambda: clock)
    writer = CsvWriter(store, layout=layout, archive_allowed=True)
    reader = CsvQuery(store.root, layout=layout, authorize=lambda d, _: d == writer.dataset)

    def deliver(case: CsvInput, edition: int, parent: str | None):
        folder = root / f"edition-{edition}"
        folder.mkdir()
        path = folder / f"{symbol}_daily.csv"
        path.write_bytes(case.content)
        file = CsvInput.read(path, symbol, case.channel, profile=case.profile, simulated=True)
        return writer.publish([file], edition=edition, expected=parent).receipt

    print(f"合成 CSV · {symbol} · {day} · {metric} · {layout} · 模拟时钟")
    first = deliver(sample(symbol), 1, None)
    initial = reader.bar(symbol, day, as_of=FIRST)
    bar = initial["candidates"][0]
    print(
        f"第 {bar['locator']['line']} 行，{bar['original_volume']} 手 → {bar['volume']} 股，"
        f"{bar['original_amount']} 万元 → {bar['amount']} 元，"
        f"复权标记 3，异常日期隔离 {len(initial['issues'])} 行"
    )
    clock = SECOND
    second = deliver(sample(symbol, correct=day), 2, first.reference)
    for label, when, ref in (("更正后", SECOND, second.reference), ("回放首版", FIRST, None)):
        result = reader.metric(symbol, day, metric, as_of=when, reference=ref)
        last = result["inputs"][-1]
        locator = last["locator"]
        raw = reader.expand(locator, as_of=when)
        print(
            f"{label} · {result['published_at']} · 快照 {result['snapshot'][:12]} · "
            f"收盘 {last['close']} · {metric}={result['value']} · "
            f"窗口 {len(result['inputs'])}/{WINDOWS[metric]}"
        )
        print(
            f"  {locator['file']} v{locator['file_revision']} 第 {locator['line']} 行 "
            f"{raw.decode().strip()}"
        )
    print("CSV 自带的 ma5=999 未参与计算。临时文件随示例退出清理。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default=SYMBOL)
    parser.add_argument("--day", default=SESSIONS[19])
    parser.add_argument("--metric", choices=WINDOWS, default="MA5")
    parser.add_argument("--layout", choices=("sqlite", "parquet"), default="sqlite")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        demonstrate(Path(tmp), **vars(args))


if __name__ == "__main__":
    main()
