"""SH/SZ regular stock sessions for the 2024–26 report experiment. See docs/report-market.md."""

from datetime import date, timedelta

CALENDAR = "XSHG+XSHE.2024-2026.v1"
START = date(2024, 1, 1)
END = date(2026, 12, 31)

# Matching mainland stock closures from the two exchanges' annual notices.
# Weekends remain closed, even on government-designated working weekends.
_CLOSED = (
    ("2024-01-01", "2024-01-01"),
    ("2024-02-09", "2024-02-17"),
    ("2024-04-04", "2024-04-06"),
    ("2024-05-01", "2024-05-05"),
    ("2024-06-10", "2024-06-10"),
    ("2024-09-15", "2024-09-17"),
    ("2024-10-01", "2024-10-07"),
    ("2025-01-01", "2025-01-01"),
    ("2025-01-28", "2025-02-04"),
    ("2025-04-04", "2025-04-06"),
    ("2025-05-01", "2025-05-05"),
    ("2025-05-31", "2025-06-02"),
    ("2025-10-01", "2025-10-08"),
    ("2026-01-01", "2026-01-03"),
    ("2026-02-15", "2026-02-23"),
    ("2026-04-04", "2026-04-06"),
    ("2026-05-01", "2026-05-05"),
    ("2026-06-19", "2026-06-21"),
    ("2026-09-25", "2026-09-27"),
    ("2026-10-01", "2026-10-07"),
)
SESSIONS = tuple(
    d.isoformat()
    for d in (START + timedelta(days=i) for i in range((END - START).days + 1))
    if d.weekday() < 5 and not any(a <= d.isoformat() <= b for a, b in _CLOSED)
)
