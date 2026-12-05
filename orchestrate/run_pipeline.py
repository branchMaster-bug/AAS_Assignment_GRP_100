# === orchestrate --- Owner: C --- contract v1 ===
"""Pipeline driver. Modes:
  batch     full DAG: ingest -> gates -> storage -> features -> plans -> schedule events -> drift/metrics -> manifest
  ondemand  features and plan for one employee (--employee EMP-001) against existing storage
  event     apply one schedule event (--event EVT-001)
  rollback  copy an earlier plan version into a new version (--employee EMP-001 --to-version 1)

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
from common.stores import storage_dir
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
        status, failed, err = "FAILED", (STAGES[len(done)] if len(done) < len(STAGES) else "unknown"), "%s: %s" % (type(exc).__name__, exc)
        lg.log("orchestrate", "ERROR", "run_failed", failed, err)
    write_json(run_dir / "timing.json", timings)
    man = build_manifest(rid, cfg, run_dir, "batch", status, done, failed, err)
    lg.log("orchestrate", "INFO", "run_end", rid, "status=%s" % status)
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
    return StageResult("evidence", rid, True, 0, 3, 0, 0, ["06_metrics.json", "06_drift_report.json", "06_before_after_summary.md"])


def _open(cfg: dict, run_id: str | None):
    rid = run_id or run_id_of(cfg)
    run_dir = ROOT / cfg["paths"]["runs"] / rid
    if not (storage_dir(cfg) / "oltp.sqlite").exists():
        raise StageError("no storage found: run --mode batch first")
    set_redactor(lambda s: pseudonymise(s, cfg))
    lg = init_logger(run_dir, rid, SimClock(cfg["sim_now"]), bool(cfg["logging"]["echo"]))
    return rid, run_dir, lg


def run_ondemand(cfg: dict, employee: str, run_id: str | None = None) -> dict:
    from s3_features.store import build_features, get_online_features
    from s4_plan.planner import generate_plans, plan_markdown
    rid, run_dir, lg = _open(cfg, run_id)
    try:
        get_online_features(employee, cfg)
    except StageError:
        build_features(rid, cfg)
    con = oltp.connect(cfg)
    pid = oltp.plan_id_for(con, employee)
    if oltp.latest_version(con, pid) == 0:
        con.close()
        generate_plans(rid, cfg, employee=employee)
        con = oltp.connect(cfg)
    plan = oltp.load_plan(con, pid)
    key = oltp.id_to_key(con, employee)
    con.close()
    (run_dir / ("04_ondemand_%s.md" % plan.case_id)).write_text(plan_markdown(plan, key), encoding="utf-8", newline="\n")
    lg.log("orchestrate", "INFO", "ondemand_done", key, "plan %s v%d" % (plan.plan_id, plan.version))
    return {"run_id": rid, "plan_id": plan.plan_id, "version": plan.version, "approval": plan.approval}


def run_event(cfg: dict, event_id: str, run_id: str | None = None) -> dict:
    from s5_schedule.listener import on_schedule_event
    rid, run_dir, lg = _open(cfg, run_id)
    res = on_schedule_event(event_id, rid, cfg)
    t = run_dir / "timing.json"
    write_json(t, {"event_latency_ms": {event_id: res.get("latency_ms", 0)}})
    return {"run_id": rid, **{k: res[k] for k in ("event_id", "status") if k in res}, "latency_ms": res.get("latency_ms", 0)}


def run_rollback(cfg: dict, employee: str, to_version: int, run_id: str | None = None) -> dict:
    from s5_schedule.listener import rollback
    rid, run_dir, lg = _open(cfg, run_id)
    return {"run_id": rid, **rollback(employee, to_version, rid, cfg)}


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="AAS Assignment 1 pipeline driver")
    ap.add_argument("--mode", choices=["batch", "ondemand", "event", "rollback"], default="batch")
    ap.add_argument("--no-events", action="store_true", help="batch: skip schedule events (Before state only)")
    ap.add_argument("--event", help="event mode: event id, e.g. EVT-001")
    ap.add_argument("--employee", help="ondemand / rollback: employee id, e.g. EMP-001")
    ap.add_argument("--to-version", type=int, default=1, help="rollback: plan version to copy")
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
