"""Explicit local import, read and publication. No network or scheduling."""

import argparse
import json
from datetime import date
from pathlib import Path

from .query import query
from .snapshot import export, ingest


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)
    a = commands.add_parser("ingest")
    a.add_argument("--index", type=Path, required=True)
    a.add_argument("--archive-authorized", action="store_true", required=True)
    a.add_argument("--ocr", choices=["vision"], default=None)
    a.add_argument("--appendix-budget", type=int, default=1)
    a.set_defaults(run=ingest)
    b = commands.add_parser("export")
    b.add_argument("--market", type=Path)
    b.add_argument("--market-json-symbol", action="append", dest="json_symbols", default=[])
    b.set_defaults(run=export)
    q = commands.add_parser("query")
    q.add_argument("--symbol")
    q.add_argument("--section")
    q.add_argument("--raw-authorized", action="store_true")
    q.add_argument("--radius", type=int, default=2)
    q.add_argument("--limit", type=int, default=10)
    action = q.add_mutually_exclusive_group()
    action.add_argument("--outline", action="store_true")
    action.add_argument("--facts", action="store_true")
    action.add_argument("--search", dest="term")
    action.add_argument("--context")
    action.add_argument("--locate")
    q.set_defaults(run=query)
    for p in [a, b, q]:
        p.add_argument("--document")
    for p in [b, q]:
        p.add_argument("--parsed", type=Path, required=True)
        p.add_argument("--cutoff", type=date.fromisoformat, required=True)
        p.add_argument("--retrospective", action="store_true", required=True)
    for p in [a, b]:
        p.add_argument("--output", type=Path, required=True)
    args = vars(parser.parse_args())
    run = args.pop("run")
    print(json.dumps(run(**args), ensure_ascii=False))


if __name__ == "__main__":
    main()
