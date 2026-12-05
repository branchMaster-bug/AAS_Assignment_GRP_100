# === s5_schedule --- Owner: E --- contract v1 ===
"""Schedule-change recalculation: forward-only, deterministic, versioned.

Given plan v(n) and a schedule event received on date D:
  finished   modules that ended before D                  frozen, never moved
  in progress modules that started before D and end on/after D  keep their start; remaining minutes are rescheduled
  not started                                              may move later, never earlier
  dependents start after their prerequisite's checkpoint (the shared scheduler enforces it)
The result is plan v(n+1) with status PENDING_HUMAN_REVIEW and a timeline diff against v(n).
"""
from __future__ import annotations

import copy
from datetime import date, timedelta

from common.capacity import CapacityModel, ModuleSpec, Override, calendar_overrides, schedule
from common.contracts import APPROVAL_PENDING, Plan, ScheduleEvent, StageError, TimelineDiff


def _days(start: date, end: date) -> list:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def build_capacity(cfg: dict, baseline: float, base_leave: set, events: list, calendar: list = ()) -> CapacityModel:
    """Baseline + known leave + known HIGH-load calendar windows + every applied schedule event.
    hours_per_week == 0 means leave (non-working days); otherwise a reduced-hours window."""
    c = cfg["capacity"]
    leave, overrides = set(base_leave), calendar_overrides(list(calendar), c["high_load_hours_per_week"])
    for ev in sorted(events, key=lambda e: (e.received_at, e.event_id)):
        if ev.hours_per_week <= 0:
            leave.update(_days(ev.start, ev.end))
        else:
            overrides.append(Override(ev.start, ev.end, float(ev.hours_per_week), ev.event_id))
    return CapacityModel(float(baseline), leave, overrides, tuple(c["working_weekdays"]), int(c["horizon_days"]))


def recalculate(plan: Plan, event: ScheduleEvent, recv_day: date, old_cap: CapacityModel,
                new_cap: CapacityModel, cfg: dict) -> tuple[Plan, TimelineDiff]:
    ckd = int(cfg["plan"]["checkpoint_working_days"])
    frozen, floor, anchors, progress = {}, {}, {}, {}
    for it in plan.items:
        if it.end < recv_day:
            frozen[it.module_id] = (it.start, it.end, it.checkpoint)
        elif it.start < recv_day:
            anchors[it.module_id] = it.start
            # study done so far, under the new capacity: a backdated leave removes time that was never studied
            progress[it.module_id] = new_cap.minutes_between(it.start, recv_day - timedelta(days=1))
            floor[it.module_id] = (it.start, it.end)
        else:
            floor[it.module_id] = (it.start, it.end)
    ordered = sorted(plan.items, key=lambda i: i.seq)
    specs = [ModuleSpec(i.module_id, i.hours, list(i.prereqs)) for i in ordered]
    new = schedule(specs, recv_day, new_cap, ckd, frozen=frozen, floor=floor, progress_minutes=progress,
                   anchors=anchors)
    p2 = copy.deepcopy(plan)
    p2.version = plan.version + 1
    p2.approval = APPROVAL_PENDING
    rows = []
    for it in p2.items:
        s, e, c = new[it.module_id]
        old = next(o for o in plan.items if o.module_id == it.module_id)
        if (s, e, c) != (old.start, old.end, old.checkpoint):
            rows.append({"module_id": it.module_id, "old_start": old.start.isoformat(), "old_end": old.end.isoformat(),
                         "new_start": s.isoformat(), "new_end": e.isoformat(),
                         "reason": "%s: %s, %s to %s" % (event.event_id, _hours(event), event.start, event.end)})
            it.status = "SHIFTED"
        elif it.module_id in frozen:
            it.status = "DONE"
        it.start, it.end, it.checkpoint = s, e, c
        if it.module_id in frozen and it.status != "SHIFTED":
            it.status = "DONE"
    if event.start < recv_day:
        p2.warnings = sorted(set(p2.warnings) | {
            "%s starts %s but was received %s (backdated): study time already counted was reduced; confirm "
            "progress with the employee." % (event.event_id, event.start, recv_day)})
    if event.new_deadline and event.new_deadline != p2.deadline:
        p2.warnings = [w for w in p2.warnings if not w.startswith("Deadline moved")]
        p2.warnings.append("Deadline moved from %s to %s by %s." % (p2.deadline or "none", event.new_deadline,
                                                                    event.event_id))
        p2.deadline = event.new_deadline
    if p2.deadline:
        p2.deadline_risk = bool(max(i.checkpoint for i in p2.items) > date.fromisoformat(p2.deadline))
        p2.warnings = [w for w in p2.warnings if not w.startswith("Deadline risk")]
        if p2.deadline_risk:
            p2.warnings.append("Deadline risk: the final checkpoint falls after the PoC deadline %s." % p2.deadline)
    p2.warnings = sorted(set(p2.warnings))
    p2.lineage = {**p2.lineage, "last_event": event.event_id, "recalculated_for": recv_day.isoformat()}
    diff = TimelineDiff(plan.plan_id, plan.version, p2.version, event.event_id, rows)
    validate_recalc(plan, p2, recv_day, new_cap, ckd)
    return p2, diff


def _hours(ev: ScheduleEvent) -> str:
    return "leave (0 h/week)" if ev.hours_per_week <= 0 else ("%g h/week" % ev.hours_per_week)


def validate_recalc(old: Plan, new: Plan, recv_day: date, cap: CapacityModel, ckd: int) -> list:
    """Raise StageError when a recalculation breaks a rule; used by the engine and by the tests."""
    by_old = {i.module_id: i for i in old.items}
    by_new = {i.module_id: i for i in new.items}
    if set(by_old) != set(by_new):
        raise StageError("recalculation changed the module set")
    problems = []
    for m, n in by_new.items():
        o = by_old[m]
        if o.end < recv_day and (n.start, n.end, n.checkpoint) != (o.start, o.end, o.checkpoint):
            problems.append("%s: finished module moved" % m)
        if n.start < o.start or n.end < o.end:
            problems.append("%s: moved earlier" % m)
        if n.checkpoint != cap.add_working_days(n.end, ckd) and o.end >= recv_day:
            problems.append("%s: checkpoint is not %d working days after the end" % (m, ckd))
        for p in n.prereqs:
            if by_new[p].checkpoint >= n.start and o.end >= recv_day:
                problems.append("%s starts before prerequisite %s checkpoint" % (m, p))
    if problems:
        raise StageError("recalculation invalid: " + "; ".join(problems))
    return problems


def rollback_plan(plan_v: Plan, latest_version: int, to_version: int) -> Plan:
    """New version whose timeline is a copy of an earlier one (history is never edited)."""
    p = copy.deepcopy(plan_v)
    p.version = latest_version + 1
    p.approval = APPROVAL_PENDING
    for it in p.items:
        it.status = "PLANNED"
    p.lineage = {**p.lineage, "rollback_to": to_version}
    return p
