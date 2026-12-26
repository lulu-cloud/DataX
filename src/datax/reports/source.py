"""A trusted local manifest points at immutable PDFs. Nothing resolves a URL."""

import re
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from datax._objects import IntegrityError, digest

PERIODS = {
    "FY": ("12-31", "年(?:年)?度报告"),
    "Q1": ("03-31", "年第一季度报告"),
    "H1": ("06-30", "年?半年度报告"),
    "Q3": ("09-30", "年第三季度报告"),
}
CHINESE_YEAR = str.maketrans("〇○一二三四五六七八九", "00123456789")


def compact(text: str) -> str:
    return "".join(text.split())


class Source(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    symbol: str = Field(pattern=r"^(?:6[0-9]{5}\.SH|[03][0-9]{5}\.SZ)$")
    company: str = Field(min_length=2, max_length=64)
    legal_name: str = Field(min_length=2, max_length=128)
    period: str = Field(pattern=r"^(?:20[0-9]{2}(?:FY|Q1|H1|Q3)|unknown)$")
    document: str = Field(pattern=r"^[0-9]{1,24}$")
    disclosed_on: date
    pdf_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    path: Path
    pages: int = Field(strict=True, ge=1)
    kind: str = Field(min_length=1)
    url: str = Field(pattern="^https?://")

    @property
    def effective(self) -> date | None:
        if self.period == "unknown":
            return None
        return date.fromisoformat(self.period[:4] + "-" + PERIODS[self.period[4:]][0])

    @property
    def primary(self) -> bool:
        return self.kind == "全文"

    @property
    def ref(self) -> str:
        return f"d{self.document}.{self.pdf_sha256[:16]}"

    def locator(self, page: int) -> str:
        return f"{self.document}.pdf#page={page}"

    @model_validator(mode="after")
    def check(self):
        if not self.path.is_absolute():
            raise ValueError("need absolute PDF path")
        if self.primary and not self.effective:
            raise ValueError("primary report without period")
        if self.effective and self.disclosed_on < self.effective:
            raise ValueError("disclosure predates period end")
        return self

    def original(self) -> bytes:
        if self.path.is_symlink() or not self.path.is_file():
            raise IntegrityError("PDF not a regular file")
        raw = self.path.read_bytes()
        if not raw.startswith(b"%PDF-") or digest(raw) != self.pdf_sha256:
            raise IntegrityError(f"PDF does not match source {self.document}")
        return raw

    def identity(self, pages: list[dict]) -> dict[str, int | None]:
        """Require code + company + period in the PDF, even if the filename looks right."""
        code = self.symbol[:6]
        pattern = r"(?:证券|股票|公司|A股)代[码碼][:：]?" + code + r"(?!\d)"
        # Translate only the four digits of the year; 季度 numbering remains Chinese.
        year = self.period[:4]
        period = year + PERIODS[self.period[4:]][1] if self.effective else r"(?!)"
        checks = {
            "code": pattern,
            "company": re.escape(self.company),
            "legal_name": re.escape(self.legal_name),
            "period": period,
        }
        results = dict.fromkeys(checks, None)
        for p in pages[:8]:
            text = "".join(compact(c[2]) for _, cells in p["rows"] for c in cells)
            text = re.sub(
                "[二][〇○][一二三四五六七八九〇○]{2}",
                lambda m: m[0].translate(CHINESE_YEAR),
                text,
            )
            for key, regex in checks.items():
                if results[key] is None and re.search(regex, text):
                    results[key] = p["page"]
        return results


def sources(raw: bytes) -> list[Source]:
    items = TypeAdapter(list[Source]).validate_json(raw)
    if not items or len({i.document for i in items}) != len(items):
        raise ValueError("empty index or duplicate document ID")
    if len({i.pdf_sha256 for i in items}) != len(items):
        raise ValueError("duplicate PDF content")
    return items
