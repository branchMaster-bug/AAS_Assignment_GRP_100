# === s5_schedule --- Owner: E --- contract v1 ===
"""Schedule listener: on_schedule_event() is the single entry point (also used by --mode event).

Idempotent per event_id, one new plan version per event, a timeline diff row per changed module,
a JSON outcome file, a diff CSV and the new plan as Markdown. Latency is measured with a monotonic
counter and returned to the caller (timing.json); it is never written into deterministic outputs.
"""
from __future__ import annotations

import time
from datetime import date

import pandas as pd

from common import oltp
from common.clock import parse_date
from common.contracts import ScheduleEvent, StageError, StageResult, to_dict
from common.logging import get_logger
from common.stores import Gold
from common.util import sha256_obj, write_json
from s3_features.store import Loader
from s4_plan.planner import plan_markdown
from s5_schedule.recalc import build_capacity, recalculate, rollback_plan

STAGE = "s5_schedule"


def load_events(cfg: dict, upto: str | None = None) -> dict:
    """event_id -> ScheduleEvent (employee_id resolved through the identity map)."""
    gold = Gold(cfg)
    df = gold.query("SELECT * FROM events ORDER BY received_at, event_id")
    gold.close()
    con = oltp.connect(cfg)
    out = {}
    for _, r in df.iterrows():
        if upto and r["received_at"] > upto:
            continue
        out[r["event_id"]] = ScheduleEvent(
            event_id=r["event_id"], employee_id=oltp.key_to_id(con, r["employee_key"]), kind=r["kind"],
            start=date.fromisoformat(r["start_date"]), end=date.fromisoformat(r["end_date"]),
            hours_per_week=float(r["hours_per_week"]), received_at=r["received_at"],
            new_deadline=str(r.get("new_deadline", "") or ""))
    con.close()
    return out


def _outcome(status: str, event: ScheduleEvent, plan_id: str, from_v: int, to_v: int, rows: list,
             case_id: str, key: str, extra: dict | None = None) -> dict:
    return {"event_id": event.event_id, "status": status, "employee_key": key, "case_id": case_id,
            "kind": event.kind, "window": [event.start.isoformat(), event.end.isoformat()],
            "hours_per_week": event.hours_per_week, "received_at": event.received_at, "plan_id": plan_id,
            "from_version": from_v, "to_version": to_v, "modules_changed": len(rows), "changes": rows,
            **(extra or {})}


def on_schedule_event(event: ScheduleEvent | str, run_id: str, cfg: dict) -> dict:
    t0 = time.perf_counter()
    lg = get_logger(run_id)
    if isinstance(event, str):
        events = load_events(cfg)
        if event not in events:
            raise StageError("unknown event " + event)
        event = events[event]
    con = oltp.connect(cfg)
    key = oltp.id_to_key(con, event.employee_id)
    if oltp.event_applied(con, event.event_id):
        con.close()
        lg.log(STAGE, "INFO", "event_duplicate_ignored", event.event_id, "already applied")
        return {"event_id": event.event_id, "status": "DUPLICATE_IGNORED", "latency_ms": 0}
    plan_id = oltp.plan_id_for(con, event.employee_id)
    cur_v = oltp.latest_version(con, plan_id)
    if not cur_v:
        con.close()
        lg.log(STAGE, "WARN", "event_no_plan", event.event_id, "employee has no plan (unknown or quarantined)")
        res = _outcome("REJECTED_NO_PLAN", event, plan_id, 0, 0, [], "", key)
        write_json(lg.run_dir / ("05_event_%s.json" % event.event_id), res)
        return {**res, "latency_ms": int((time.perf_counter() - t0) * 1000)}
    plan = oltp.load_plan(con, plan_id)
    recv = parse_date(event.received_at)
    prior = load_events(cfg)
    applied = [prior[e] for e in oltp.applied_events(con, plan_id) if e in prior]

    loader = Loader(cfg, recv)
    emps = loader.employees()
    emp = emps[emps["employee_key"] == key].iloc[0]
    inp = loader.inputs(emp)
    loader.close()
    old_cap = build_capacity(cfg, plan.baseline_hours, inp.leave_days, applied, inp.calendar)
    new_cap = build_capacity(cfg, plan.baseline_hours, inp.leave_days, applied + [event], inp.calendar)
    new_plan, diff = recalculate(plan, event, recv, old_cap, new_cap, cfg)

    if not diff.rows and new_plan.deadline == plan.deadline:
        oltp.mark_event(con, event.event_id, plan_id, cur_v)
        con.close()
        extra = {"approval": plan.approval}
        if event.start < recv:
            extra["warning"] = "backdated: event starts %s, received %s; it falls on modules already past their end "                                "date, so confirm their completion with the employee" % (event.start, recv)
        res = _outcome("NO_CHANGE", event, plan_id, cur_v, cur_v, [], plan.case_id, key, extra)
        write_json(lg.run_dir / ("05_event_%s.json" % event.event_id), res)
        lg.audit(STAGE, "EVENT_NO_CHANGE", event.event_id, sha256_obj(to_dict(event)), "NO_CHANGE")
        return {**res, "latency_ms": int((time.perf_counter() - t0) * 1000)}

    oltp.save_plan(con, new_plan, event_id=event.event_id, parent_version=cur_v, note="schedule recalculation")
    oltp.save_diff(con, diff)
    oltp.mark_event(con, event.event_id, plan_id, new_plan.version)
    _write_outputs(con, lg, new_plan, key, plan_id)
    con.close()
    res = _outcome("APPLIED", event, plan_id, cur_v, new_plan.version, diff.rows, plan.case_id, key,
                   {"approval": new_plan.approval, "deadline_risk": new_plan.deadline_risk,
                    "deadline": new_plan.deadline})
    write_json(lg.run_dir / ("05_event_%s.json" % event.event_id), res)
    lg.audit(STAGE, "PLAN_VERSION_CREATED", plan_id, sha256_obj(diff.rows), "v%d PENDING_HUMAN_REVIEW" % new_plan.version)
    lg.log(STAGE, "INFO", "event_applied", event.event_id, "%s v%d -> v%d, %d modules moved" % (
        plan_id, cur_v, new_plan.version, len(diff.rows)))
    return {**res, "latency_ms": int((time.perf_counter() - t0) * 1000)}


def _write_outputs(con, lg, plan, key: str, plan_id: str) -> None:
    rows = con.execute("SELECT * FROM timeline_diffs WHERE plan_id=? ORDER BY to_v, event_id, module_id", (plan_id,)).fetchall()
    pd.DataFrame([dict(r) for r in rows]).to_csv(lg.run_dir / ("05_diff_%s.csv" % plan.case_id), index=False, lineterminator="\n")
    md = plan_markdown(plan, key)
    (lg.run_dir / ("05_plan_%s_v%d.md" % (plan.case_id, plan.version))).write_text(md, encoding="utf-8", newline="\n")


def process_events(run_id: str, cfg: dict, only: str | None = None) -> StageResult:
    """Apply every pending schedule event in received order (or just `only`)."""
    events = load_events(cfg)
    ordered = sorted(events.values(), key=lambda e: (e.received_at, e.event_id))
    results = []
    for ev in ordered:
        if only and ev.event_id != only:
            continue
        results.append(on_schedule_event(ev, run_id, cfg))
    lg = get_logger(run_id)
    applied = sum(1 for r in results if r["status"] == "APPLIED")
    return StageResult("s5_schedule", run_id, True, len(results), applied, 0,
                       sum(r.get("latency_ms", 0) for r in results),
                       sorted(p.name for p in lg.run_dir.glob("05_*")), "")


def rollback(employee_id: str, to_version: int, run_id: str, cfg: dict, reason: str = "manual rollback") -> dict:
    """Create plan v(latest+1) as a copy of version `to_version`; the history is untouched."""
    lg = get_logger(run_id)
    con = oltp.connect(cfg)
    plan_id = oltp.plan_id_for(con, employee_id)
    latest = oltp.latest_version(con, plan_id)
    if to_version < 1 or to_version >= latest:
        con.close()
        raise StageError("cannot roll back %s to v%s (latest is v%d)" % (plan_id, to_version, latest))
    cur = oltp.load_plan(con, plan_id, latest)
    target = oltp.load_plan(con, plan_id, to_version)
    new = rollback_plan(target, latest, to_version)
    # Events applied after the target version are no longer reflected in the copied timeline: release them so they
    # can be applied again, and say so on the plan (a person decides whether they still hold).
    undone = [r["event_id"] for r in con.execute(
        "SELECT event_id FROM events_applied WHERE plan_id=? AND to_v>? ORDER BY to_v, event_id", (plan_id, to_version))]
    if undone:
        con.execute("DELETE FROM events_applied WHERE plan_id=? AND to_v>?", (plan_id, to_version))
        con.commit()
        new.warnings = sorted(set(new.warnings) | {
            "Rollback to v%d: schedule events %s are no longer reflected; re-apply them with --mode event if they "
            "still hold." % (to_version, ", ".join(undone))})
    oldmap = {i.module_id: i for i in cur.items}
    rows = []
    for it in new.items:
        o = oldmap[it.module_id]
        if (o.start, o.end) != (it.start, it.end):
            rows.append({"module_id": it.module_id, "old_start": o.start.isoformat(), "old_end": o.end.isoformat(),
                         "new_start": it.start.isoformat(), "new_end": it.end.isoformat(),
                         "reason": "rollback to v%d: %s" % (to_version, reason)})
    eid = "ROLLBACK-v%d" % to_version
    oltp.save_plan(con, new, event_id=eid, parent_version=latest, note="rollback to v%d: %s" % (to_version, reason))
    oltp.save_diff(con, TimelineDiffLite(plan_id, latest, new.version, eid, rows))
    key = oltp.id_to_key(con, employee_id)
    _write_outputs(con, lg, new, key, plan_id)
    con.close()
    lg.audit(STAGE, "PLAN_ROLLBACK", plan_id, sha256_obj(rows), "v%d copies v%d, PENDING_HUMAN_REVIEW" % (new.version, to_version))
    return {"plan_id": plan_id, "new_version": new.version, "copies_version": to_version, "modules_changed": len(rows)}


def TimelineDiffLite(plan_id, from_v, to_v, event_id, rows):
    from common.contracts import TimelineDiff
    return TimelineDiff(plan_id, from_v, to_v, event_id, rows)
