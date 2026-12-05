"""Stage 5: forward-only recalculation, idempotency, rollback, versioning."""
import json
from datetime import date

import pandas as pd
import pytest

from common import oltp
from common.contracts import ScheduleEvent, StageError
from s5_schedule.listener import load_events, on_schedule_event, rollback
from s5_schedule.recalc import build_capacity, validate_recalc


def _con(cfg):
    return oltp.connect(cfg)


def test_each_case_has_v1_and_v2_with_a_diff(batch):
    con = _con(batch["cfg"])
    latest = {"CASE-1": 3, "CASE-2": 2, "CASE-3": 3}   # CASE-1: leave + travel EVT-005; CASE-3: deadline shift EVT-004
    for pid in oltp.plan_ids(con):
        assert oltp.latest_version(con, pid) == latest[oltp.load_plan(con, pid, 1).case_id]
    n = con.execute("SELECT COUNT(*) FROM timeline_diffs").fetchone()[0]
    con.close()
    assert n > 0
    for c in ("CASE-1", "CASE-2", "CASE-3"):
        d = pd.read_csv(batch["run_dir"] / ("05_diff_%s.csv" % c))
        assert len(d) > 0 and set(d.columns) >= {"module_id", "old_start", "new_start", "old_end", "new_end", "reason"}
        assert (batch["run_dir"] / ("05_plan_%s_v2.md" % c)).exists()


def test_recalculation_is_forward_only(batch):
    con = _con(batch["cfg"])
    for pid in oltp.plan_ids(con):
        v1, v2 = oltp.load_plan(con, pid, 1), oltp.load_plan(con, pid, 2)
        old = {i.module_id: i for i in v1.items}
        for i in v2.items:
            assert i.start >= old[i.module_id].start and i.end >= old[i.module_id].end
    con.close()


def test_in_progress_module_keeps_its_start_and_burns_remaining_minutes(batch):
    con = _con(batch["cfg"])
    v1, v2 = oltp.load_plan(con, oltp.plan_ids(con)[0], 1), None
    pid = [p for p in oltp.plan_ids(con) if oltp.load_plan(con, p, 1).case_id == "CASE-1"][0]
    v1, v2 = oltp.load_plan(con, pid, 1), oltp.load_plan(con, pid, 2)
    con.close()
    a, b = {i.module_id: i for i in v1.items}["MOD-009"], {i.module_id: i for i in v2.items}["MOD-009"]
    assert b.start == a.start == date(2027, 1, 4)
    # 4 h/week = 48 min/day; 4 h done by Jan 10; 6 h left; leave Jan 18-22 -> ends Wed Jan 27
    assert b.end == date(2027, 1, 27)


def test_new_plan_version_is_pending_human_review_and_history_kept(batch):
    con = _con(batch["cfg"])
    for pid in oltp.plan_ids(con):
        assert oltp.load_plan(con, pid, 1).approval == oltp.load_plan(con, pid, 2).approval == "PENDING_HUMAN_REVIEW"
    con.close()


def test_events_are_idempotent(fresh):
    r = on_schedule_event("EVT-001", fresh["run_id"], fresh["cfg"])
    assert r["status"] == "DUPLICATE_IGNORED"
    con = _con(fresh["cfg"])
    assert oltp.latest_version(con, oltp.plan_id_for(con, "EMP-001")) == 3     # v1 + EVT-001 + EVT-005, no more
    con.close()


def test_unknown_event_and_unknown_employee_are_rejected(fresh):
    with pytest.raises(StageError):
        on_schedule_event("EVT-999", fresh["run_id"], fresh["cfg"])
    ev = ScheduleEvent("EVT-X", "EMP-004", "LEAVE", date(2027, 2, 1), date(2027, 2, 5), 0.0, "2027-01-20T10:00:00+05:30")
    r = on_schedule_event(ev, fresh["run_id"], fresh["cfg"])
    assert r["status"] == "REJECTED_NO_PLAN"


def test_event_json_has_no_wall_clock_fields(batch):
    j = json.loads((batch["run_dir"] / "05_event_EVT-001.json").read_text())
    assert j["status"] == "APPLIED" and "latency_ms" not in j and j["from_version"] == 1 and j["to_version"] == 2


def test_latency_under_target(batch):
    t = json.loads((batch["run_dir"] / "timing.json").read_text())
    assert max(t["event_latency_ms"].values()) <= batch["cfg"]["metrics_targets"]["schedule_update_latency_ms"]


def test_finished_modules_are_frozen(fresh_noevents):
    cfg, rid = fresh_noevents["cfg"], fresh_noevents["run_id"]
    con = _con(cfg)
    pid = [p for p in oltp.plan_ids(con) if oltp.load_plan(con, p, 1).case_id == "CASE-2"][0]
    v1 = oltp.load_plan(con, pid, 1)
    con.close()
    ev = ScheduleEvent("EVT-LATE", "EMP-002", "RELEASE_CRUNCH", date(2027, 2, 24), date(2027, 3, 12), 1.5,
                       "2027-02-23T10:00:00+05:30")
    r = on_schedule_event(ev, rid, cfg)
    assert r["status"] == "APPLIED"
    con = _con(cfg)
    v2 = oltp.load_plan(con, pid, 2)
    con.close()
    old = {i.module_id: i for i in v1.items}
    done = [i for i in v2.items if old[i.module_id].end < date(2027, 2, 23)]
    assert done and all((i.start, i.end, i.checkpoint) == (old[i.module_id].start, old[i.module_id].end,
                                                            old[i.module_id].checkpoint) for i in done)
    assert all(i.status == "DONE" for i in done)
    pre = {i.module_id: i for i in v2.items}
    for i in v2.items:
        for p in i.prereqs:
            assert pre[p].checkpoint < i.start


def test_validator_rejects_a_backwards_move(fresh_noevents):
    cfg = fresh_noevents["cfg"]
    con = _con(cfg)
    pid = oltp.plan_ids(con)[0]
    v1 = oltp.load_plan(con, pid, 1)
    con.close()
    bad = oltp.load_plan(_con(cfg), pid, 1)
    bad.items[-1].start = date(2026, 12, 1)
    cap = build_capacity(cfg, v1.baseline_hours, set(), [])
    with pytest.raises(StageError):
        validate_recalc(v1, bad, date(2027, 1, 4), cap, 2)


def test_rollback_creates_a_new_version_and_keeps_history(fresh):
    cfg, rid = fresh["cfg"], fresh["run_id"]
    res = rollback("EMP-001", 1, rid, cfg, "reviewer asked for the original dates")
    assert res["new_version"] == 4 and res["copies_version"] == 1
    con = _con(cfg)
    pid = [p for p in oltp.plan_ids(con) if oltp.load_plan(con, p, 1).case_id == "CASE-1"][0]
    v1, v2, v4 = (oltp.load_plan(con, pid, v) for v in (1, 2, 4))
    con.close()
    assert [(i.module_id, i.start, i.end) for i in v4.items] == [(i.module_id, i.start, i.end) for i in v1.items]
    assert [(i.start, i.end) for i in v2.items] != [(i.start, i.end) for i in v1.items]   # history untouched
    assert v4.approval == "PENDING_HUMAN_REVIEW" and v4.lineage["rollback_to"] == 1
    with pytest.raises(StageError):
        rollback("EMP-001", 4, rid, cfg)


def test_load_events_resolves_employee_ids(batch):
    ev = load_events(batch["cfg"])
    assert set(ev) == {"EVT-001", "EVT-002", "EVT-003", "EVT-004", "EVT-005"} and ev["EVT-001"].employee_id == "EMP-001"
    assert ev["EVT-005"].kind == "TRAVEL" and ev["EVT-005"].hours_per_week == 2
    assert ev["EVT-004"].new_deadline == "2027-03-12" and ev["EVT-001"].new_deadline == ""
    assert ev["EVT-001"].hours_per_week == 0 and ev["EVT-002"].hours_per_week == 1.5
