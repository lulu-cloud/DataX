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
        """Bind cover, period and labelled code/short name. Ignore narrative mentions."""
        result = dict.fromkeys(("code", "company", "legal_name", "period"), None)
        if not pages or not self.effective or pages[0].get("actualtext_mismatch"):
            return result

        def lines(p):
            for _, cells in p["rows"]:
                line = "".join(compact(c[2]) for c in cells)
                line = line.translate(str.maketrans("銀碼報簡稱", "银码报简称"))
                yield re.sub(
                    "[二][〇○][一二三四五六七八九〇○]{2}",
                    lambda m: m[0].translate(CHINESE_YEAR),
                    line,
                )

        # A graphical cover can omit the year. In that case only the repeated
        # masthead at the very top of the next page is accepted as its title.
        cover = list(lines(pages[0]))[:10]
        title = re.compile(r"(20\d\d年?(?:年度|半年度|第一季度|第三季度)报告)(摘要)?")
        titles = [m for line in cover for m in title.finditer(line)]
        n = 1
        if not titles and len(pages) > 1 and not pages[1].get("actualtext_mismatch"):
            second = list(lines(pages[1]))[:3]
            if any(line.startswith(self.legal_name) for line in second):
                titles = [m for line in second for m in title.finditer(line)]
                n = 2
        if (
            titles
            and all(
                not m[2] and re.fullmatch(self.period[:4] + PERIODS[self.period[4:]][1], m[1])
                for m in titles
            )
            and not any("摘要" in t for t in cover)
        ):
            result["period"] = n
        if any(
            line == self.legal_name
            or (line.startswith(self.legal_name) and title.match(line[len(self.legal_name) :]))
            for line in cover
        ):
            result["legal_name"] = 1

        code_pattern = re.compile(r"(?:证券|股票|公司|A股)代码[:：]?(\d{6})(?!\d)")
        short_pattern = re.compile(
            r"(?:证券|股票|公司|A股)简称[:：]?"
            + re.escape(self.company)
            + r"(?=$|[；;（(]|公告编号|股票代码|证券代码|公司代码|A股代码)"
        )
        code = self.symbol[:6]
        for t in cover:
            found = code_pattern.search(t)
            if found and (found[1] != code or "简称" in t and not short_pattern.search(t)):
                return result
        # Annual bank reports may put the A-share profile after a long preface.
        # The ID must share a labelled row with its short name, or be immediately
        # below a dedicated short-name row on the very same page.
        for p in pages[:12]:
            if p.get("actualtext_mismatch"):
                continue
            text = list(lines(p))
            for i, t in enumerate(text):
                found = code_pattern.search(t)
                if not found or found[1] != code:
                    continue
                if short_pattern.search(t) or (i and short_pattern.fullmatch(text[i - 1])):
                    result["code"] = p["page"]
                    result["company"] = p["page"]
                    return result
        return result


def sources(raw: bytes) -> list[Source]:
    items = TypeAdapter(list[Source]).validate_json(raw)
    if not items or len({i.document for i in items}) != len(items):
        raise ValueError("empty index or duplicate document ID")
    if len({i.pdf_sha256 for i in items}) != len(items):
        raise ValueError("duplicate PDF content")
    return items
