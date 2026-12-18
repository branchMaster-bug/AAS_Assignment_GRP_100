# === orchestrate --- Owner: C --- contract v1 ===
"""Pipeline driver. Modes:
  batch     full DAG: ingest -> gates -> storage -> features -> plans -> schedule events -> drift/metrics -> manifest
  ondemand  features and plan for one employee (--employee EMP-001) against existing storage
  event     apply one schedule event (--event EVT-001)
  rollback  copy an earlier plan version into a new version (--employee EMP-001 --to-version 1)
  view / review  role-filtered plan; human sign-off and module scoring
  drift     act on the automatic drift triggers of a batch run (re-gate and re-plan affected employees)
  retention report what the DPDP retention periods make due; --apply deletes due Bronze raw and quarantine files

Stage failures: transient I/O errors retry 3 times with logged back-off; any other error stops the run
(fail fast), keeps the partial outputs and writes 07_manifest.json with status FAILED.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

from common import oltp
from common.clock import SimClock
from common.config import ROOT, load_config, run_id_of
from common.contracts import StageError, StageResult, TransientIOError
from common.logging import init_logger, set_redactor
from common.stores import close_shared_gold, releases_shared_gold, storage_dir
from common.util import pseudonymise, retry_call, write_json
from orchestrate.drift import drift_report
from orchestrate.metrics import before_after, compute_metrics
from orchestrate.versioning import build_manifest

STAGES = ["ingest", "gates", "storage", "features", "plans", "schedule", "evidence"]


class _Chaos:
    def __init__(self, cfg: dict):
        c = cfg.get("chaos", {}) or {}
        self.stage, self.mode, self.times = c.get("fail_stage"), c.get("mode", "hard"), int(c.get("times", 1))
        self.count = 0

    def maybe_fail(self, stage: str) -> None:
        if self.stage != stage:
            return
        if self.mode == "hard":
            raise StageError("chaos: injected hard failure in " + stage)
        self.count += 1
        if self.count <= self.times:
            raise TransientIOError("chaos: injected transient failure %d in %s" % (self.count, stage))


def _stage(name: str, fn, cfg: dict, lg, chaos: _Chaos, timings: dict, done: list):
    t0 = time.perf_counter()

    def attempt():
        chaos.maybe_fail(name)
        return fn()

    def on_retry(k, exc, delay):
        lg.log("orchestrate", "WARN", "stage_retry", name, "attempt %d failed (%s); back-off %.1fs" % (k, exc, delay))

    res = retry_call(attempt, int(cfg["ingest"]["attempts"]), float(cfg["ingest"]["backoff_base_s"]), on_retry,
                     retry_on=(TransientIOError,), real_sleep=bool(cfg["ingest"]["real_sleep"]))
    timings["stage_ms"][name] = int((time.perf_counter() - t0) * 1000)
    done.append({"stage": name, "ok": True, "n_in": getattr(res, "n_in", None), "n_out": getattr(res, "n_out", None),
                 "n_quarantined": getattr(res, "n_quarantined", None)})
    lg.log("orchestrate", "INFO", "stage_done", name, "ok")
    return res


@releases_shared_gold
def run_batch(cfg: dict, with_events: bool = True, run_id: str | None = None, reset: bool = True) -> dict:
    from s1_ingest.ingest import ingest
    from s1_ingest.storage import materialize
    from s2_quality.gates import run_gates
    from s3_features.store import build_features
    from s4_plan.planner import generate_plans
    from s5_schedule.listener import process_events

    rid = run_id or run_id_of(cfg)
    run_dir = ROOT / cfg["paths"]["runs"] / rid
    if reset:
        close_shared_gold()                  # never delete storage under an open connection (Windows)
        shutil.rmtree(run_dir, ignore_errors=True)
        shutil.rmtree(storage_dir(cfg), ignore_errors=True)
    set_redactor(lambda s: pseudonymise(s, cfg))
    lg = init_logger(run_dir, rid, SimClock(cfg["sim_now"]), bool(cfg["logging"]["echo"]))
    chaos, timings, done = _Chaos(cfg), {"stage_ms": {}, "event_latency_ms": {}}, []
    status, failed, err = "COMPLETED", "", ""
    lg.log("orchestrate", "INFO", "run_start", rid, "mode=batch events=%s" % with_events)
    try:
        _stage("ingest", lambda: ingest(rid, cfg), cfg, lg, chaos, timings, done)
        _stage("gates", lambda: run_gates(rid, cfg), cfg, lg, chaos, timings, done)
        _stage("storage", lambda: materialize(rid, cfg), cfg, lg, chaos, timings, done)
        _stage("features", lambda: build_features(rid, cfg), cfg, lg, chaos, timings, done)
        _stage("plans", lambda: generate_plans(rid, cfg), cfg, lg, chaos, timings, done)
        if with_events:
            res = _stage("schedule", lambda: _events(rid, cfg, timings, process_events), cfg, lg, chaos, timings, done)
        _stage("evidence", lambda: _evidence(rid, cfg, run_dir, timings), cfg, lg, chaos, timings, done)
    except Exception as exc:      # fail fast: keep partial outputs, record where it stopped
        planned = [s for s in STAGES if with_events or s != "schedule"]
        status, failed, err = "FAILED", (planned[len(done)] if len(done) < len(planned) else "unknown"), "%s: %s" % (type(exc).__name__, exc)
        lg.log("orchestrate", "ERROR", "run_failed", failed, err)
    write_json(run_dir / "timing.json", timings)
    lg.log("orchestrate", "INFO", "run_end", rid, "status=%s" % status)
    man = build_manifest(rid, cfg, run_dir, "batch", status, done, failed, err)
    return {"run_id": rid, "status": status, "failed_stage": failed, "error": err, "manifest": man, "run_dir": run_dir}


def _events(rid, cfg, timings, process_events):
    from s5_schedule.listener import load_events, on_schedule_event
    events = sorted(load_events(cfg).values(), key=lambda e: (e.received_at, e.event_id))
    n = applied = 0
    for ev in events:
        r = on_schedule_event(ev, rid, cfg)
        timings["event_latency_ms"][ev.event_id] = r.get("latency_ms", 0)
        n += 1
        applied += int(r["status"] == "APPLIED")
    return StageResult("s5_schedule", rid, True, n, applied, 0, 0, [], "")


def _evidence(rid, cfg, run_dir, timings):
    drift_report(rid, cfg, run_dir)
    compute_metrics(rid, cfg, run_dir, timings)
    before_after(rid, cfg, run_dir)
    _write_retention(cfg, run_dir)
    return StageResult("evidence", rid, True, 0, 4, 0, 0, ["06_metrics.json", "06_drift_report.json",
                                                           "06_before_after_summary.md", "06_retention_report.csv"])


def _write_retention(cfg, run_dir):
    import csv
    from common.clock import parse_date
    from s2_quality.retention import retention_report
    rows = retention_report(cfg, parse_date(cfg["sim_now"][:10]))
    with open(run_dir / "06_retention_report.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["layer", "object", "since", "age_days", "limit", "action"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _open(cfg: dict, run_id: str | None, mode: str = "adhoc"):
    """Extra modes write to their own folder (RUN-...-ONDEMAND etc.) so the frozen batch run is never changed."""
    rid = run_id or "%s-%s" % (run_id_of(cfg), mode.upper())
    run_dir = ROOT / cfg["paths"]["runs"] / rid
    if not (storage_dir(cfg) / "oltp.sqlite").exists():
        raise StageError("no storage found: run --mode batch first")
    set_redactor(lambda s: pseudonymise(s, cfg))
    lg = init_logger(run_dir, rid, SimClock(cfg["sim_now"]), bool(cfg["logging"]["echo"]))
    return rid, run_dir, lg


@releases_shared_gold
def run_ondemand(cfg: dict, employee: str, run_id: str | None = None) -> dict:
    """One employee, now: re-read the sources (e.g. a new Week-1 note or PoC brief), re-gate, rebuild features,
    then regenerate that employee's plan. Plan history is kept; a new version is saved only if the plan changed."""
    from s1_ingest.ingest import ingest
    from s1_ingest.storage import materialize
    from s2_quality.gates import run_gates
    from s3_features.store import build_features
    from s4_plan.planner import generate_plans, plan_markdown
    rid, run_dir, lg = _open(cfg, run_id, "ondemand")
    con = oltp.connect(cfg)
    before = oltp.latest_version(con, oltp.plan_id_for(con, employee))
    con.close()
    ingest(rid, cfg)
    run_gates(rid, cfg)
    materialize(rid, cfg, keep_history=True)
    build_features(rid, cfg)
    generate_plans(rid, cfg, employee=employee)
    con = oltp.connect(cfg)
    pid = oltp.plan_id_for(con, employee)
    plan = oltp.load_plan(con, pid)
    key = oltp.id_to_key(con, employee)
    con.close()
    (run_dir / ("04_ondemand_%s.md" % plan.case_id)).write_text(plan_markdown(plan, key), encoding="utf-8", newline="\n")
    lg.log("orchestrate", "INFO", "ondemand_done", key, "plan %s v%d" % (plan.plan_id, plan.version))
    return {"run_id": rid, "plan_id": plan.plan_id, "version": plan.version, "approval": plan.approval,
            "changed": plan.version != before}


@releases_shared_gold
def run_view(cfg: dict, employee: str, role: str, run_id: str | None = None) -> dict:
    """Write the latest plan as one role may see it (RBAC demo: 08_view_<case>_<role>.md)."""
    from s4_plan.planner import plan_markdown
    rid, run_dir, lg = _open(cfg, run_id, "view")
    con = oltp.connect(cfg)
    pid, key = oltp.plan_id_for(con, employee), oltp.id_to_key(con, employee)
    if not oltp.latest_version(con, pid):
        con.close()
        raise StageError("no plan for %s (unknown or quarantined)" % employee)
    plan = oltp.load_plan(con, pid)
    con.close()
    fn = "08_view_%s_%s.md" % (plan.case_id, role)
    (run_dir / fn).write_text(plan_markdown(plan, key, role), encoding="utf-8", newline="\n")
    lg.audit("orchestrate", "PLAN_VIEWED", plan.plan_id, "", "role=%s v%d" % (role, plan.version), actor="role:" + role)
    return {"run_id": rid, "plan_id": plan.plan_id, "version": plan.version, "role": role, "file": fn}


@releases_shared_gold
def run_review(cfg: dict, employee: str, role: str, decision: str = "", module: str = "", scores: str = "",
               note: str = "", run_id: str | None = None) -> dict:
    """Record a human decision: plan sign-off, or a module assessment scored against its rubric."""
    from s4_plan.review import record_review
    rid, run_dir, lg = _open(cfg, run_id, "review")
    try:
        sc = [int(s) for s in scores.split(",") if s.strip()]
    except ValueError:
        raise StageError("--scores must be integers, e.g. 4,4,3,5")
    return {"run_id": rid, **record_review(employee, role, rid, cfg, decision, module, sc, note)}


@releases_shared_gold
def run_event(cfg: dict, event_id: str, run_id: str | None = None) -> dict:
    from s5_schedule.listener import on_schedule_event
    rid, run_dir, lg = _open(cfg, run_id, "event")
    res = on_schedule_event(event_id, rid, cfg)
    t = run_dir / "timing.json"
    write_json(t, {"event_latency_ms": {event_id: res.get("latency_ms", 0)}})
    return {"run_id": rid, **{k: res[k] for k in ("event_id", "status") if k in res}, "latency_ms": res.get("latency_ms", 0)}


@releases_shared_gold
def run_drift(cfg: dict, batch_run_id: str | None = None, run_id: str | None = None) -> dict:
    """Act on the automatic triggers in a batch run's 06_drift_report.json; list the rest for their owners."""
    from orchestrate.drift import act_on_drift
    src = ROOT / cfg["paths"]["runs"] / (batch_run_id or run_id_of(cfg)) / "06_drift_report.json"
    if not src.exists():
        raise StageError("no drift report at %s: run --mode batch first" % src.name)
    rid, run_dir, lg = _open(cfg, run_id, "drift")
    out = act_on_drift(cfg, src, rid)
    write_json(run_dir / "10_drift_actions.json", out)
    lg.audit("orchestrate", "DRIFT_ACTIONS", rid, "", "replanned=%d for_people=%d" % (len(out["replanned"]), len(out["for_people"])))
    return {"run_id": rid, **out}


@releases_shared_gold
def run_retention(cfg: dict, apply: bool = False, run_id: str | None = None, as_of: str | None = None) -> dict:
    from common.clock import parse_date
    from s2_quality.retention import apply_retention, retention_report
    rid, run_dir, lg = _open(cfg, run_id, "retention")
    day = parse_date(as_of or cfg["sim_now"][:10])
    rows = retention_report(cfg, day)
    removed = apply_retention(cfg, day, lg) if apply else {}
    write_json(run_dir / "11_retention.json", {"as_of": day.isoformat(), "applied": apply, "items": rows, "removed": removed})
    return {"run_id": rid, "due": sum(1 for x in rows if x["action"] != "RETAIN"), "removed": removed}


@releases_shared_gold
def run_rollback(cfg: dict, employee: str, to_version: int, run_id: str | None = None) -> dict:
    from s5_schedule.listener import rollback
    rid, run_dir, lg = _open(cfg, run_id, "rollback")
    return {"run_id": rid, **rollback(employee, to_version, rid, cfg)}


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="AAS Assignment 1 pipeline driver")
    ap.add_argument("--mode", choices=["batch", "ondemand", "event", "rollback", "view", "review", "drift", "retention"], default="batch")
    ap.add_argument("--no-events", action="store_true", help="batch: skip schedule events (Before state only)")
    ap.add_argument("--event", help="event mode: event id, e.g. EVT-001")
    ap.add_argument("--employee", help="ondemand / rollback: employee id, e.g. EMP-001")
    ap.add_argument("--role", help="view: role from s2_quality/rbac_matrix.yaml, e.g. sme_assessor")
    ap.add_argument("--decision", default="", help="review: SIGNED_OFF or CHANGES_REQUESTED (plan sign-off)")
    ap.add_argument("--module", default="", help="review: module id to assess against its rubric")
    ap.add_argument("--scores", default="", help="review: one score per rubric criterion, e.g. 4,4,3,5")
    ap.add_argument("--note", default="", help="review: free-text reviewer note")
    ap.add_argument("--to-version", type=int, default=1, help="rollback: plan version to copy")
    ap.add_argument("--apply", action="store_true", help="retention: delete what is due (default is report only)")
    ap.add_argument("--as-of", help="retention: evaluate on this date (YYYY-MM-DD) instead of the logical today")
    ap.add_argument("--run-id", help="override the derived run id")
    ap.add_argument("--quiet", action="store_true", help="do not mirror log lines to the console")
    a = ap.parse_args(argv)
    cfg = load_config({"logging": {"echo": not a.quiet}})
    try:
        if a.mode == "batch":
            r = run_batch(cfg, with_events=not a.no_events, run_id=a.run_id)
            sys.stdout.write("run %s: %s (%s)\n" % (r["run_id"], r["status"], r["error"] or "all stages complete"))
            return 0 if r["status"] == "COMPLETED" else 2
        if a.mode == "ondemand":
            if not a.employee:
                raise StageError("--employee is required")
            out = run_ondemand(cfg, a.employee, a.run_id)
        elif a.mode == "review":
            if not (a.employee and a.role):
                raise StageError("--employee and --role are required")
            out = run_review(cfg, a.employee, a.role, a.decision, a.module, a.scores, a.note, a.run_id)
        elif a.mode == "view":
            if not (a.employee and a.role):
                raise StageError("--employee and --role are required")
            out = run_view(cfg, a.employee, a.role, a.run_id)
        elif a.mode == "drift":
            out = run_drift(cfg, run_id=a.run_id)
        elif a.mode == "retention":
            out = run_retention(cfg, a.apply, a.run_id, a.as_of)
        elif a.mode == "event":
            if not a.event:
                raise StageError("--event is required")
            out = run_event(cfg, a.event, a.run_id)
        else:
            if not a.employee:
                raise StageError("--employee is required")
            out = run_rollback(cfg, a.employee, a.to_version, a.run_id)
        sys.stdout.write(repr(out) + "\n")
        return 0
    except StageError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
