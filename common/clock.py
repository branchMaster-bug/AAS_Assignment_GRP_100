# === common --- Owner: A --- contract v1 ===
"""Simulated clock. Logic never reads the wall clock; it asks this object.

Timestamps advance by one logical second per call so log lines are ordered and
byte-identical between runs.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta


class SimClock:
    def __init__(self, base_iso: str):
        self.base = datetime.fromisoformat(base_iso)
        self.ticks = 0

    def now(self) -> datetime:
        self.ticks += 1
        return self.base + timedelta(seconds=self.ticks)

    def stamp(self) -> str:
        return self.now().isoformat()

    def today(self) -> date:
        return self.base.date()


def parse_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 28,
                      31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return date(y, m, day)
