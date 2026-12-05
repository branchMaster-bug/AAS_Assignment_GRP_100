# === common --- Owner: E --- contract v1 ===
"""Capacity model and scheduler shared by plan generation and event recalculation.

Capacity is burned down day by day in whole minutes, so a module that spans a disruption
is charged each day at that day's rate. Plan dates are dates, not times (convention 3).

  weekly hours -> minutes per working day = round(hours_per_week * 60 / 5)
  leave day    -> 0 minutes and not a working day
  override     -> min(baseline, event hours) inside the event window

With constant capacity this reduces to weeks = ceil(hours / weekly_capacity).
With a disruption it does not: ceil(12 / 1.5) = 8 weeks would be wrong for a 12 h module that
meets only 2 weeks at 1.5 h/week (3 h done) and then runs at 6 h/week (9 h more = 1.5 weeks).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from common.contracts import StageError


@dataclass(frozen=True)
class Override:
    start: date
    end: date
    hours_per_week: float
    event_id: str = ""


def calendar_overrides(calendar: list, hours_per_week: float) -> list:
    """Known HIGH-load windows (release, quarter close, PoC demo) as reduced-hours overrides.

    Used both when a plan is first built and when an event recalculates it, so the two agree."""
    out = []
    for c in sorted(calendar, key=lambda r: (str(r["start_date"]), str(r["end_date"]))):
        if c.get("load_level") == "HIGH":
            out.append(Override(date.fromisoformat(str(c["start_date"])[:10]), date.fromisoformat(str(c["end_date"])[:10]),
                                float(hours_per_week), "CAL:" + str(c.get("event_type", ""))))
    return out


@dataclass
class CapacityModel:
    baseline_hours: float
    leave_days: set = field(default_factory=set)
    overrides: list = field(default_factory=list)
    working_weekdays: tuple = (0, 1, 2, 3, 4)
    horizon_days: int = 800

    def is_working_day(self, d: date) -> bool:
        return d.weekday() in self.working_weekdays and d not in self.leave_days

    def hours_per_week_on(self, d: date) -> float:
        h = self.baseline_hours
        for o in self.overrides:
            if o.start <= d <= o.end:
                h = min(h, o.hours_per_week)
        return h

    def minutes_on(self, d: date) -> int:
        if not self.is_working_day(d):
            return 0
        return int(round(self.hours_per_week_on(d) * 60 / len(self.working_weekdays)))

    def next_working_day(self, d: date) -> date:
        """First working day on or after d."""
        n = 0
        while not self.is_working_day(d):
            d += timedelta(days=1)
            n += 1
            if n > self.horizon_days:
                raise StageError("no working day within horizon")
        return d

    def add_working_days(self, d: date, n: int) -> date:
        """Move forward n working days from d (d itself need not be a working day)."""
        cur = d
        for _ in range(n):
            cur = self.next_working_day(cur + timedelta(days=1))
        return cur

    def consume(self, start: date, minutes: int) -> date:
        """Burn `minutes` of study starting on `start`; return the day the last minute is used."""
        if minutes <= 0:
            return self.next_working_day(start)
        d = self.next_working_day(start)
        left = minutes
        for _ in range(self.horizon_days):
            take = min(self.minutes_on(d), left)
            left -= take
            if left <= 0:
                return d
            d += timedelta(days=1)
        raise StageError("capacity exhausted within horizon (check baseline hours)")

    def minutes_between(self, start: date, end_inclusive: date) -> int:
        total, d = 0, start
        while d <= end_inclusive:
            total += self.minutes_on(d)
            d += timedelta(days=1)
        return total


@dataclass
class ModuleSpec:
    module_id: str
    hours: float
    prereqs: list


def schedule(modules: list[ModuleSpec], start_day: date, cap: CapacityModel,
             checkpoint_days: int, frozen: dict | None = None, floor: dict | None = None,
             progress_minutes: dict | None = None, anchors: dict | None = None) -> dict:
    """Place modules in the given (topological) order.

    frozen   : module_id -> (start, end, checkpoint)       finished modules, never moved
    floor    : module_id -> (start, end)                    shift forward only: never earlier
    progress_minutes : module_id -> minutes already studied  (in-progress module)
    anchors  : module_id -> start date kept fixed (in-progress module keeps its start)
    Returns {module_id: (start, end, checkpoint)}.
    """
    frozen, floor = frozen or {}, floor or {}
    progress_minutes, anchors = progress_minutes or {}, anchors or {}
    out: dict = {}
    cursor = cap.next_working_day(start_day)
    for m in modules:
        if m.module_id in frozen:
            out[m.module_id] = frozen[m.module_id]
            continue
        earliest = cursor
        for p in m.prereqs:
            if p in out:
                earliest = max(earliest, out[p][2] + timedelta(days=1))
        if m.module_id in floor:
            earliest = max(earliest, floor[m.module_id][0])
        earliest = cap.next_working_day(earliest)
        total = int(round(m.hours * 60))
        left = max(0, total - progress_minutes.get(m.module_id, 0))
        if m.module_id in anchors:          # in progress: keeps its start, resumes from the cursor
            start = anchors[m.module_id]
            begin = cursor
        else:
            start = earliest
            begin = earliest
        end = cap.consume(begin, left) if left > 0 else cap.next_working_day(begin)
        if m.module_id in floor:
            end = max(end, floor[m.module_id][1])
        checkpoint = cap.add_working_days(end, checkpoint_days)
        out[m.module_id] = (start, end, checkpoint)
        cursor = cap.next_working_day(end + timedelta(days=1))
    return out
