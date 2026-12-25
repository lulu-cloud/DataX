"""Run with python -m datax.demo. All source data, time and permissions are synthetic."""

import argparse
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .market import DAYS, NOTICE, SCOPE
from .notices import notice_steps
from .publish import publish_daily, recompute
from .query import DailyView, MarketQuery
from .source import FIRST, SECOND, sample, sample_row
from .storage import SnapshotReader, Store


@dataclass(frozen=True)
class Scenario:
    before: DailyView
    corrected: DailyView
    replay: DailyView
    retrospective: DailyView
    missing: DailyView
    query: MarketQuery


def run_demo(root: Path, day: int = 20, delta: int = 1) -> Scenario:
    """Write a disposable history. Return read-only views pinned to each publication."""
    if not 20 <= day <= 40 or not 1 <= delta <= 5:
        raise ValueError("choose a day from 20 to 40 and a delta from 1 to 5")
    now = FIRST
    store = Store(root, clock=lambda: now)
    reader = SnapshotReader(root, authorize=lambda d, raw: d.access_scope == SCOPE)
    query = MarketQuery(reader)
    first = publish_daily(
        store, "first", sample(), expected=None, computed_at=now - timedelta(minutes=10)
    )
    selected = query.as_of(now)
    now = SECOND
    correction = sample_row(
        "S1", day, sequence=2, received_at=now - timedelta(minutes=20), close=day + delta
    )
    second = publish_daily(
        store,
        "correction",
        [correction],
        expected=first.reference,
        computed_at=now - timedelta(minutes=10),
    )
    now += timedelta(hours=1)
    later = recompute(
        store,
        reader,
        "afterwards",
        original_as_of=FIRST,
        source_reference=second.reference,
        computed_at=now - timedelta(minutes=10),
        expected=None,
    )
    now += timedelta(hours=1)
    missing = sample_row(
        "S1", day - 1, sequence=2, received_at=now - timedelta(minutes=20), status="missing"
    )
    publish_daily(
        store,
        "gap",
        [missing],
        expected=second.reference,
        computed_at=now - timedelta(minutes=10),
    )
    gap = query.as_of(now)
    parent = None
    for published_at, notice in notice_steps():
        now = published_at
        parent = store.publish(NOTICE, notice.delivery_id, [notice], expected=parent).reference
    return Scenario(
        query.as_of(FIRST),
        query.as_of(SECOND),
        query.replay(selected.snapshot.reference, as_of=now),
        query.retrospective(later.reference, as_of=now),
        gap,
        query,
    )


def _show(view: DailyView, number: int, label: str) -> None:
    day = DAYS[number - 1]
    bar = view.bar("S1", day)
    values = [view.metric("S1", day, name)["value"] for name in ("MA5", "MA20", "RETURN5")]
    print(
        f"{label}  {view.snapshot.reference[:10]}  D{number}  "
        f"收盘 {bar['strict_close']}  MA5 {values[0]}  MA20 {values[1]}  "
        f"5日收益 {values[2]}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="合成收盘价更正与快照回放")
    parser.add_argument("--day", type=int, default=20, help="更正第几个交易日，20 至 40")
    parser.add_argument("--delta", type=int, default=1, help="收盘价增加几元，1 至 5")
    args = parser.parse_args()
    if not 20 <= args.day <= 40 or not 1 <= args.delta <= 5:
        parser.error("--day 取 20 至 40，--delta 取 1 至 5")
    with TemporaryDirectory() as directory:
        case = run_demo(Path(directory), args.day, args.delta)
        print("合成行情 | 5 只股票和 1 个指数，各 60 个交易日，S1 未复权收盘价 1…60 元")
        print(f"更正 D{args.day}（{DAYS[args.day - 1]}）收盘 +{args.delta} 元，收益以小数表示")
        print(f"首发 {FIRST.isoformat()}，更正发布 {SECOND.isoformat()}")
        _show(case.before, args.day, "历史时点")
        _show(case.corrected, args.day, "更正发布")
        _show(case.replay, args.day, "旧版回放")
        _show(case.retrospective, args.day, "事后重算")
        _show(case.before, args.day + 5, "原分母  ")
        _show(case.corrected, args.day + 5, "新分母  ")
        try:
            case.query.replay(case.corrected.snapshot.reference, as_of=FIRST)
        except ValueError as exc:
            print(f"用首发时间读取更正版被拒绝，{exc}")
        gap = case.missing.metric("S1", DAYS[args.day - 1], "MA20")
        missing = gap["gaps"][0]
        print(
            f"缺数实验  {missing['day']} 缺失（{missing['reasons'][0]}），"
            f"MA20 {gap['value']}，有效 {gap['valid_days']}/20"
        )
        record = case.corrected.bar("S1", DAYS[args.day - 1])
        print(
            f"更正依据  {record['file']} 第 {record['line']} 行 close，"
            f"修订 {record['revision']}，行摘要 {record['raw_digest'][:10]}"
        )


if __name__ == "__main__":
    main()
