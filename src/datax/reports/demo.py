"""Run a synthetic page through the offline parser and expand a cited number."""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from datax._objects import digest

from .query import query
from .snapshot import encode, ingest

CUTOFF = date(2024, 4, 12)
DOCUMENT = "90001"


def synthetic(root: Path) -> Path:
    path = root / "synthetic.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        lines = [
            ("证券代码：609999    证券简称：虚拟制造",),
            ("虚拟制造股份有限公司 2023年年度报告",),
            ("第三节 管理层讨论与分析",),
            ("本期订单增长，交货周期缩短。",),
            ("部分原材料成本上升，影响仍需核实。",),
            ("合并利润表",),
            ("单位：万元",),
            ("项目", "2023年度", "2022年度"),
            ("营业收入", "120", "100"),
            ("营业成本", "90", "70"),
            ("净利润", "18", "11"),
            ("归属于母公司股东的净利润", "15", "10"),
            ("母公司利润表",),
            ("单位：万元",),
            ("项目", "2023年度", "2022年度"),
            ("营业收入", "99", "60"),
        ]
        for i, line in enumerate(lines):
            for j, text in enumerate(line):
                page.insert_text(
                    ((60, 330, 455)[j], 80 + 28 * i), text, fontname="china-s", fontsize=11
                )
        doc.save(path, no_new_id=True)
    src = {
        "document": DOCUMENT,
        "symbol": "609999.SH",
        "company": "虚拟制造",
        "legal_name": "虚拟制造股份有限公司",
        "kind": "全文",
        "period": "2023FY",
        "disclosed_on": CUTOFF.isoformat(),
        "path": str(path),
        "pages": 1,
        "pdf_sha256": digest(path.read_bytes()),
        "url": "https://example.invalid/synthetic.pdf",
    }
    index = root / "index.json"
    index.write_bytes(encode([src]))
    return index


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        parsed = root / "parsed"
        ingest(synthetic(root), parsed, archive_authorized=True)
        options = dict(document=DOCUMENT, cutoff=CUTOFF, retrospective=True)
        matches = query(parsed, term="原材料", **options)["matches"]
        print("合成例子", matches[0]["section"], matches[0]["text"])
        metrics = query(parsed, facts=True, **options)["facts"]
        by_name = {f["metric"]: f for f in metrics}
        for key in ("revenue", "revenue_yoy", "gross_margin_delta"):
            print(key, by_name[key]["value"], by_name[key]["unit"])
        locator = by_name["revenue"]["locator"]
        origin = query(parsed, locate=locator, raw_authorized=True, **options)["origin"]
        print(locator, origin["cell"][2], "万元")


if __name__ == "__main__":
    main()
