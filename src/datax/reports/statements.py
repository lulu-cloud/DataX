"""Recognise a deliberately narrow set of consolidated statement layouts."""

import re
from dataclasses import dataclass
from decimal import Decimal

from .source import Source, compact

TITLE = re.compile(
    r"^(?:\d+、)?(?:未经审计)?(合并(?:及公司)?|母公司|公司|本行)?"
    r"(?:年初到报告期末)?(资产负债|利润|现金流量|所有者权益变动|股东权益变动)表"
    r"(?:–按中国会计准则编制)?([（(]续[）)])?$"
)
UNITS = {"元": 1, "万元": 10_000, "百万元": 1_000_000, "亿元": 100_000_000}
VALUE = re.compile(r"(?:(?:\d{1,3}(?:,\d{3})+)|\d+)(?:\.\d{1,6})?")
BALANCE = {"receivables", "inventory", "contract_liabilities"}
LABELS = {
    "revenue": "营业收入",
    "cost": "营业成本",
    "profit": "归母净利润",
    "adjusted_profit": "扣非归母净利润",
    "net_profit": "净利润（含少数股东）",
    "rd": "研发费用",
    "operating_cash_flow": "经营活动产生的现金流量净额",
    "capex": "购建固定资产等支付的现金（流出额）",
    "net_interest_income": "利息净收入",
    "receivables": "应收账款",
    "inventory": "存货",
    "contract_liabilities": "合同负债",
}
LOSS_NOTE = r'(?:[（(]净亏损以[“"]?[—－−-][”"]?号填列[）)])?'
NOTE_NUMBER = re.compile(
    r"(?:[一二三四五六七八九十]+、(?:\d+|（[一二三四五六七八九十]+）)|"
    r"\d+\([a-z]\)|[（(]附注[一二三四五六七八九十]+、\d+[）)])"
)
PATTERNS = {
    "资产负债": {
        "receivables": "应收账款$",
        "inventory": "存货$",
        "contract_liabilities": "合同负债$",
    },
    "利润": {
        "revenue": "营业收入(?:合计)?$",
        "cost": "营业成本$",
        "rd": "研发费用$",
        "net_interest_income": "(?:利息净收入|净利息收入)$",
        "net_profit": "净利润" + LOSS_NOTE,
        "profit": "(?:归属于母公司(?:股东|所有者)的净利润|本行股东的净利润)" + LOSS_NOTE,
    },
    "现金流量": {
        "operating_cash_flow": "经营活动产生的现金流量净额",
        "capex": "购建固定资产(?:、无形资产和其他长期资产|和其他资产)所?支付的现金",
    },
}


def number(raw: str) -> Decimal | None:
    value = raw.strip().replace("−", "-").replace("－", "-")
    negative = value.startswith("-") or value.startswith("(") and value.endswith(")")
    if value.startswith("-"):
        value = value[1:]
    elif negative:
        value = value[1:-1]
    if not VALUE.fullmatch(value) or len(value.partition(".")[0].replace(",", "")) > 16:
        return None
    return Decimal(value.replace(",", "")) * (-1 if negative else 1)


@dataclass(frozen=True)
class Row:
    page: int
    i: int
    cells: list
    valid: bool

    @property
    def text(self) -> str:
        return "|".join(compact(c[2]) for c in self.cells)

    def position(self, src: Source) -> str:
        return f"{src.locator(self.page)}&row={self.i}"


@dataclass(frozen=True)
class Columns:
    title: str
    unit: str
    header: list[str]
    centers: list[float]
    indexes: tuple[int, int]
    comparison: str


# Allow only proven statement headings and unit declarations. A new or
# damaged table may interrupt a continuation even if we cannot parse its title.
TABLE_BOUNDARY = re.compile(
    r"(?:资产负债|利润|损益|现金流量|权益变动|财务报)表|(?:母公司|本行)(?:报表|财务)"
)
MEASURE = re.compile(
    r"[（(]?(?:除特别注明外，)?(?:金额|货币)?单位(?:[:：]|均以|均为)"
    r"(?:人民币)?(百万元|亿元|万元|元)(?:列示)?[）)]?"
    r"(?:\|?币种[:：]人民币)?(?:\|?审计类型[:：](?:未经审计|经审计))?"
)
HEADER_PREFIX = re.compile(r"项目|资产|负债和所有者权益|附注[一二三四五六七八九十]*")
CURRENCY_CONFLICT = re.compile(
    r"币种[：:](?!人民币)|美元|欧元|港币|港元|日元|英镑|以(?!人民币)[^|]+列示"
)
NEW_SCOPE = re.compile(
    r"(?:^|\|)(?:截至|以[^|]+?列示|第.{1,2}季度(?:$|\|)|\d{1,2}月?[-—–至到]\d{1,2}月)"
)
RESTART = re.compile(
    r"(?:^|\|)单位|单位[:：]|[货金](?:币|额)单位|币种|本集团\|本行|"
    r"本期(?:发生额|金额)|上期(?:发生额|金额)|期末余额|期初余额|上年年末余额|"
    r"调整前|调整后|重述前|重述后|20\d\d年(?![^|]{0,8}报告)"
)
MONTHS = re.compile(r"(\d{1,2})月?[-—–至到](?:(20\d\d)年)?(\d{1,2})月")
YEAR_LABEL = re.compile(
    r"(20\d\d)年(?:度|半年度|第一季度|前三季度|\d{1,2}月\d{1,2}日|1[-—至]\d{1,2}月)?"
)


def flow_label(period: str, year: int, text: str) -> bool:
    suffix = {"FY": "度", "H1": "半年度", "Q1": "第[1一]季度", "Q3": "前三季度"}[period]
    month = {"FY": 12, "H1": 6, "Q1": 3, "Q3": 9}[period]
    return bool(re.fullmatch(rf"{year}年(?:{suffix}|1月?[-—至]0?{month}月)", text))


def preamble(src: Source, name: str, title: str, row: Row) -> str | None:
    """Each line before the amount columns must have a known role."""
    t = row.text
    end = src.effective
    if end is None:
        return None
    year, month, day = end.year, end.month, end.day
    kind = src.period[4:]
    if (
        t in {"币种：人民币", "币种:人民币", f"编制单位：{src.legal_name}"}
        or t.replace("|", "") == f"{row.page}/{src.pages}"
    ):
        return "metadata"
    report = {"FY": "年?年度", "H1": "年?半年度", "Q1": "年第一季度", "Q3": "年第三季度"}[kind]
    if row.i <= 3 and re.fullmatch(
        rf"{re.escape(src.legal_name)}{year}{report}报告(?:全文)?", t
    ):
        return "masthead"
    if t == "本集团|本行" and "及公司" in title:
        return "group"
    point = rf"(?:截至)?(?:{year}年)?0?{month}月0?{day}日"
    if name == "资产负债":
        return "period" if re.fullmatch(point, t) else None
    if flow_label(kind, year, t):
        return "period"
    if kind == "Q3" and name == "利润" and t == "项目|1-9月期间|7-9月期间":
        return "quarter_split"
    # Banks may repeat an end date over both cumulative and quarterly columns.
    span = {3: "三", 6: "六", 9: "九", 12: "十二"}[month]
    duration = "年度" if kind == "FY" else rf"(?:{span}|{month})个月(?:期间)?"
    parts = t.split("|")
    if len(parts) in (1, 2) and all(re.fullmatch(point + "止" + duration, v) for v in parts):
        return "period"
    if kind == "Q3" and len(parts) == 2 and all(re.fullmatch(point + "止", v) for v in parts):
        return "end_date"
    return None


def period_matches(
    src: Source,
    name: str,
    title: str,
    labels: list[str],
    relative: bool,
    roles: set[str],
    subhead: str | None,
) -> bool:
    """Validate each year/period cell, including dates printed on a second row."""
    end = src.effective
    if end is None:
        return False
    kind = src.period[4:]
    if "quarter_split" in roles and len(labels) != 4:
        return False
    if relative:
        return (
            kind != "Q3" or name == "资产负债" or "年初到报告期末" in title or "period" in roles
        )
    bare = all(re.fullmatch(r"20\d{2}年", v) for v in labels)
    if name == "资产负债":
        dates = [rf"0?{end.month}月0?{end.day}日", "12月31日"] * (len(labels) // 2)
        if bare:
            parts = (subhead or "").split("|")
            prefix = parts[: -len(labels)]
            if prefix and prefix != ["项目", "附注"]:
                return False
            fields = parts[-len(labels) :]
        else:
            fields = [v[5:] for v in labels]
        return len(fields) == len(dates) and all(
            re.fullmatch(pattern, field) for pattern, field in zip(dates, fields, strict=True)
        )
    if not bare:
        return all(flow_label(kind, int(label[:4]), label) for label in labels)
    if subhead:
        parts = subhead.removeprefix("补充资料|").split("|")
        if kind == "Q3" and name == "利润" and parts == ["7至9月", "1至9月"] * 2:
            return len(labels) == 4
        return parts == [f"1至{end.month}月"] * len(labels)
    return "period" in roles or "quarter_split" in roles


def columns(src: Source, group: list[Row], name: str) -> Columns | None:
    """Bind each value column to the physical cell that proves its meaning."""
    title = group[0].text
    year = src.period[:4]
    prev = str(int(year) - 1)
    units = set()
    roles = set()
    subhead = None
    for n, row in enumerate(group[1:10], 1):
        text = row.text
        if matched := MEASURE.fullmatch(text):
            units.add(matched[1])
            continue
        labels = [compact(c[2]) for c in row.cells]
        bound = [(k, m[1]) for k, v in enumerate(labels) if (m := YEAR_LABEL.fullmatch(v))]
        relative = (
            labels[-2:] in (["期末余额", "上年年末余额"], ["期末余额", "期初余额"])
            if name == "资产负债"
            else labels[-2:] in (["本期发生额", "上期发生额"], ["本期金额", "上期金额"])
        )
        if len(bound) < 2 and not relative:
            role = preamble(src, name, title, row)
            if not role:
                return None
            roles.add(role)
            continue
        years = [y for _, y in bound]
        positions = [len(labels) - 2, len(labels) - 1] if relative else [i for i, _ in bound]
        # No trailing variance columns, unknown leading columns or interleaving.
        if positions != list(range(positions[0], len(labels))) or not all(
            HEADER_PREFIX.fullmatch(label) for label in labels[: positions[0]]
        ):
            return None
        centers = [(row.cells[k][0] + row.cells[k][1]) / 2 for k in positions]
        end = n + 1
        # Separate year and month rows are common in bank reports.
        if end < len(group) and all(re.fullmatch(r"20\d\d年", labels[k]) for k in positions):
            following = group[end].text
            if MONTHS.search(following) or re.search(r"\d{1,2}月\d{1,2}日", following):
                subhead = following
                end += 1
        break
    else:
        return None
    if len(units) != 1 or not all(r.valid for r in group[:end]):
        return None
    context = "/".join(r.text for r in group[:end])
    if not period_matches(
        src, name, title, [labels[k] for k in positions], relative, roles, subhead
    ):
        return None
    comparison = (
        ("期初" if "期初余额" in context else "上年末") if name == "资产负债" else "上年同期"
    )
    choices = (0, 1)
    if "及公司" in title:
        if years != [year, prev, year, prev] or "本集团|本行" not in context:
            return None
    elif len(years) == 4 and src.period.endswith("Q3") and name == "利润":
        if years == [year, year, prev, prev] and "7至9月|1至9月|7至9月|1至9月" in context:
            choices = (1, 3)
        elif not (years == [year, prev, year, prev] and "1-9月期间|7-9月期间" in context):
            return None
    elif years != [year, prev] and not relative:
        return None
    return Columns(
        title, units.pop(), [r.position(src) for r in group[:end]], centers, choices, comparison
    )


def pair(src: Source, col: Columns, row: Row, metric: str, start: Row) -> list | None:
    if not row.valid:
        return None
    # An unrecognized suffix can occupy the note column (e.g. a different
    # monetary unit). Do not discard a textual cell just because it is left of
    # the selected amount columns.
    if any(
        number(raw) is None and not NOTE_NUMBER.fullmatch(compact(raw))
        for _, _, raw in row.cells[1:]
    ):
        return None
    cells = []
    for idx in col.indexes:
        center = col.centers[idx]
        distance = min(abs(other - center) for k, other in enumerate(col.centers) if k != idx)
        selected = [
            (i, raw)
            for i, (left, right, raw) in enumerate(row.cells, 1)
            if abs((left + right) / 2 - center) < distance / 2
        ]
        if len(selected) != 1:
            return None
        i, raw = selected[0]
        amount = number(raw)
        if amount is None:
            return None
        if metric == "capex":
            amount = abs(amount)
        cells.append(
            {
                "amount": format(amount * UNITS[col.unit], "f"),
                "unit": col.unit,
                "raw": raw,
                "page": row.page,
                "section": col.title,
                "locator": f"{row.position(src)}&column={i}",
                "label_at": start.position(src),
                "headers": col.header,
                "comparison": col.comparison,
            }
        )
    return cells


def body(group: list[Row], col: Columns) -> list[Row]:
    """Stop rather than inheriting a scope past an uncertain page or new table."""
    start = len(col.header)
    for k, row in enumerate(group):
        if not row.valid or (k and row.page > group[k - 1].page + 1):
            return group[start:k]
        if k >= start and (
            TABLE_BOUNDARY.search(row.text)
            or RESTART.search(row.text)
            or NEW_SCOPE.search(row.text)
            or CURRENCY_CONFLICT.search(row.text)
        ):
            # Some continuations repeat just the same column headings. Require
            # matching text *and* physical locations near the top of a new page.
            repeated = (
                row.page > group[start - 1].page
                and row.i <= 4
                and any(
                    old.text == row.text
                    and len(old.cells) >= 2
                    and len(old.cells) == len(row.cells)
                    and all(
                        abs((a[0] + a[1] - b[0] - b[1]) / 2) < 4
                        for a, b in zip(old.cells, row.cells, strict=True)
                    )
                    for old in group[1:start]
                )
            )
            if not repeated:
                return group[start:k]
    return group[start:]


def identify(group: list[Row], index: int, name: str) -> str | None:
    row = group[index]
    first = compact(row.cells[0][2])
    if (
        name == "利润"
        and first == "母公司股东"
        and index
        and group[index - 1].text in ("净利润归属于：", "净利润归属于:")
    ):
        return "profit"
    label = re.sub(r"^(?:[一二三四五六七八九十]+、|1[.．]|其中[:：]|减[:：])", "", first)
    if len(row.cells) == 1 and index + 1 < len(group):
        # The numeric row can split a two-line label. Read the *whole* label
        # before accepting a name, including any documented loss convention.
        middle = group[index + 1]
        middle_name = compact(middle.cells[0][2])
        if middle.page != row.page:
            return None
        if number(middle_name) is not None:
            if index + 2 >= len(group):
                return None
            end = group[index + 2]
            if (
                end.page != row.page
                or len(end.cells) != 1
                or abs(end.cells[0][0] - row.cells[0][0]) >= 50
            ):
                return None
            label += compact(end.cells[0][2])
        elif not NOTE_NUMBER.fullmatch(middle_name):
            if len(middle.cells) == 1 or abs(middle.cells[0][0] - row.cells[0][0]) >= 50:
                return None
            label += middle_name
    for key, pat in PATTERNS[name].items():
        if re.fullmatch(pat, label):
            return key
    return None


# Physical newlines alone do not delimit accounts. Only unambiguous item
# names and section markers may follow an amount as a lone left-column line.
NEW_ITEM = re.compile(
    r"(?:[0-9]{1,2}[.．、][一-龥]+(?:情况|分类|说明|明细)[:：]?)|"
    r"(?:其中[:：]|减[:：]|[一二三四五六七八九十]+、)?"
    r"(?:[\u4e00-\u9fff]{1,24}(?:收入|支出|资产|负债|款项?|成本|费用|利润|现金流量|"
    r"现金|净额|资源|准备|损失|收益|存款|权益|投资|税金|税费)|"
    r"存货|净利润|(?:净利润)?归属于|[（(][一二三四五六七八九十]+[）)]按.+分类)"
    r"[:：]?"
)


QUALIFIER = re.compile(
    r"^(?:[（(](?![一二三四五六七八九十\d]+[)）])|同比|环比|增长|增减|比上年|"
    r"单位|币种|变动幅度|[％%]|(?:人民币)?(?:万|百万|千|亿)?元$)"
)


def ambiguous_continuation(rows: list[Row], k: int, metric: str) -> Row | None:
    """Look beyond the value row even when a foreign unit stopped the body.

    The first baseline may contain both the complete-looking account name and
    both amounts. A separate unit, ratio or unknown continuation underneath
    still belongs to the same candidate until a different item is recognizable.
    """
    label = rows[k]
    aligned = len(label.cells) > 1
    amount = label if aligned else rows[k + 1]
    end = k if aligned else k + 1
    if not aligned and number(amount.cells[0][2]) is not None:
        end += 1  # identify() checked the second half of the split name.
    limit = label.cells[1][0] if aligned else amount.cells[-2][0]
    for tail in rows[end + 1 : end + 3]:
        if tail.page != label.page or tail.cells[0][0] >= limit:
            return None
        text = tail.text.replace("|", "")
        if re.fullmatch(
            r"\d+(?:/\d+)?|[一二三四五六七八九十]+、（[一二三四五六七八九十]+", text
        ):
            return None  # Page number or separate Chinese note number.
        if aligned and metric in ("profit", "net_profit") and re.fullmatch(LOSS_NOTE, text):
            # A supported loss convention may itself wrap onto another line.
            aligned = False
            continue
        if QUALIFIER.match(text):
            return tail
        if not aligned or any(number(c[2]) is not None for c in tail.cells[1:]):
            return None
        if NEW_ITEM.fullmatch(text) or TABLE_BOUNDARY.search(text):
            return None
        return tail
    return None


def statements(src: Source, rows: list[Row]) -> tuple[dict, dict]:
    groups = []
    for i, r in enumerate(rows):
        if m := TITLE.fullmatch(r.text):
            groups.append((i, m))
    values, issues = {}, {}
    invalid = set()
    for j, (i, m) in enumerate(groups):
        name = m[2]
        if not (m[1] or "").startswith("合并") or name not in PATTERNS:
            continue
        stop = groups[j + 1][0] if j + 1 < len(groups) else len(rows)
        group = [r for r in rows[i : min(stop, i + 190)] if r.page <= rows[i].page + 2]
        col = columns(src, group, name)
        if not col:
            issues[group[0].position(src)] = "ambiguous_headers"
            continue
        physical = group[len(col.header) :]
        group = body(group, col)
        for k, row in enumerate(group):
            key = identify(group, k, name)
            if not key:
                continue
            cells = pair(src, col, row, key, row)
            if (
                not cells
                and len(row.cells) == 1
                and k + 1 < len(group)
                and group[k + 1].page == row.page
                and (
                    number(group[k + 1].cells[0][2]) is not None
                    or re.match(
                        r"^[（(]附注|^(?:长期资产)?(?:所)?支付的现金", group[k + 1].text
                    )
                )
            ):
                cells = pair(src, col, group[k + 1], key, row)
            if not cells:
                continue
            if suffix := ambiguous_continuation(physical, k, key):
                issues[suffix.position(src)] = "ambiguous_label_continuation"
                continue
            if key in values and any(
                a["amount"] != b["amount"] for a, b in zip(values[key], cells, strict=True)
            ):
                invalid.add(key)
                issues[key] = "conflicting_cells"
            values[key] = cells
    for key in invalid:
        del values[key]
    return values, issues
