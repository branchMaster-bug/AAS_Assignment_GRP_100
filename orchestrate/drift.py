# === orchestrate --- Owner: C --- contract v1 ===
"""Drift report and continual-learning triggers.

Signals: JD skill-set change, recurring schedule slip, new-stack skills, data quality (quarantine rate) and the
volume of labelled outcomes. Each signal becomes a trigger with a stated condition, the observed value, whether it
fired, the action it calls for, who owns that action and whether it may run automatically. Only re-gating and
re-planning run automatically (`--mode drift`); anything that changes a rule, a threshold or a learned model waits
for a person. Reads Bronze (all versions), OLTP, Silver and the restricted labels store (a count only, through the
evaluation reader).
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from common import oltp
from common.stores import bronze_dir, open_labels, read_table
from common.util import read_jsonl, write_json


def _jd_versions(cfg: dict) -> dict:
    out: dict = {}
    for r in read_jsonl(bronze_dir(cfg) / "records.jsonl"):
        if r["doc_type"] != "jd":
            continue
        p = r["payload"]
        out.setdefault(p["jd_id"], {})[int(r["record_id"].split("@v")[1])] = {
            s["skill_id"]: (int(s["required_level"]), int(s["importance"])) for s in p["skills"]}
    return out


def jd_drift(cfg: dict) -> list:
    thr = float(cfg["drift"]["jd_change_threshold"])
    rows = []
    for jd, vers in sorted(_jd_versions(cfg).items()):
        ids = sorted(vers)
        for a, b in zip(ids, ids[1:]):
            old, new = vers[a], vers[b]
            union = set(old) | set(new)
            added, removed = sorted(set(new) - set(old)), sorted(set(old) - set(new))
            changed = sorted(s for s in set(old) & set(new) if old[s] != new[s])
            frac = (len(added) + len(removed) + len(changed)) / len(union) if union else 0.0
            rows.append({"jd_id": jd, "from_version": a, "to_version": b, "skills_added": added,
                         "skills_removed": removed, "levels_changed": changed, "change_fraction": round(frac, 4),
                         "flag": bool(frac >= thr)})
    return rows


def slip_drift(cfg: dict) -> list:
    """Recurring slippage: approved leave is an expected slip and is left out; a plan is flagged when work-load
    events (crunch, PoC, travel, ...) moved it at least `slip_recurring_events` times and the slip is material."""
    from s5_schedule.listener import load_events
    kinds = {e.event_id: e.kind for e in load_events(cfg).values()}
    con = oltp.connect(cfg)
    dr = cfg["drift"]
    days_thr, rate_thr = int(dr["slip_days_threshold"]), float(dr["slip_rate_threshold"])
    recur = int(dr.get("slip_recurring_events", 2))
    rows = []
    for pid in oltp.plan_ids(con):
        last = oltp.latest_version(con, pid)
        if last < 2:
            continue
        v1, vn = oltp.load_plan(con, pid, 1), oltp.load_plan(con, pid, last)
        diffs = [dict(r) for r in con.execute(
            "SELECT event_id, module_id, old_end, new_end FROM timeline_diffs WHERE plan_id=? ORDER BY to_v", (pid,))]
        work = [d for d in diffs if kinds.get(d["event_id"]) != "LEAVE" and not d["event_id"].startswith("ROLLBACK-")]
        per_mod: dict = {}
        for d in work:
            per_mod[d["module_id"]] = per_mod.get(d["module_id"], 0) + (
                date.fromisoformat(d["new_end"]) - date.fromisoformat(d["old_end"])).days
        slips = [per_mod.get(i.module_id, 0) for i in vn.items]
        moved = [s for s in slips if s > 0]
        rate = len(moved) / len(slips) if slips else 0.0
        events = sorted({d["event_id"] for d in work})
        leave = sorted({d["event_id"] for d in diffs if kinds.get(d["event_id"]) == "LEAVE"})
        rows.append({"plan_id": pid, "case_id": vn.case_id, "versions": last, "modules": len(slips),
                     "slipping_events": events, "leave_events_excluded": leave,
                     "modules_slipped": len(moved), "slip_rate": round(rate, 4), "max_slip_days": max(slips or [0]),
                     "final_checkpoint_slip_days": (max(i.checkpoint for i in vn.items) - max(i.checkpoint for i in v1.items)).days,
                     "flag": bool(len(events) >= recur and (rate >= rate_thr or max(slips or [0]) >= days_thr))})
    con.close()
    return rows


def stack_drift(cfg: dict, run_dir) -> list:
    gaps = pd.read_csv(run_dir / "03_gap_detail.csv")
    sk = read_table(cfg, "skills")
    names = dict(zip(sk["skill_id"], sk["name"]))
    rows = []
    for key, g in gaps[gaps["origin"] == "POC"].groupby("employee_key"):
        new = g[g["current"] == 0]
        low = g[(g["current"] > 0) & (g["gap"] > 0)]
        rows.append({"employee_key": key, "new_stack_skills": [names.get(s, s) for s in sorted(new["skill_id"])],
                     "ramp_up_skills": [names.get(s, s) for s in sorted(low["skill_id"])],
                     "flag": bool(len(new) > 0)})
    return rows


def quality_drift(cfg: dict, run_dir) -> dict:
    """Share of employee-level records quarantined by the gates (catalogue records excluded)."""
    g = pd.read_csv(run_dir / "02_gate_results.csv", dtype=str, keep_default_na=False)
    g = g[g["case_id"] != "CATALOGUE"]
    bad = int((g["status"] == "QUARANTINE").sum())
    rate = round(bad / len(g), 4) if len(g) else 0.0
    thr = float(cfg["drift"]["quarantine_rate_threshold"])
    return {"records": int(len(g)), "quarantined": bad, "rate": rate, "threshold": thr, "flag": bool(rate >= thr)}


def label_volume(cfg: dict) -> dict:
    """How many labelled outcomes exist (a count, never the values): gates any learned-model training."""
    n = 0
    path = open_labels("evaluation", cfg)
    if path.exists():
        n = int(len(pd.read_csv(path)))
    need = int(cfg["drift"]["min_labelled_outcomes_for_model"])
    return {"labelled_outcomes": n, "required": need, "flag": bool(n >= need)}


def _module_coverage(cfg: dict, skill_names: list) -> dict:
    sk, ms = read_table(cfg, "skills"), read_table(cfg, "module_skills")
    taught = set(ms["skill_id"])
    ids = {r["name"]: r["skill_id"] for _, r in sk.iterrows()}
    return {n: bool(ids.get(n) in taught) for n in skill_names}


def _employees_on_jd(cfg: dict, jd_ids: set) -> list:
    emp = read_table(cfg, "employees")
    hit = emp[emp["target_jd_id"].isin(jd_ids) | emp["current_jd_id"].isin(jd_ids)]
    return sorted(hit["employee_key"])


def _trigger(tid, signal, condition, observed, fired, action, owner, automatic, detail=None):
    return {"id": tid, "signal": signal, "condition": condition, "observed": observed, "fired": bool(fired),
            "action": action, "owner": owner, "automatic": bool(automatic and fired), "detail": detail or {}}


def build_triggers(cfg: dict, rep: dict) -> list:
    dr = cfg["drift"]
    jd_f = [r for r in rep["jd_drift"] if r["flag"]]
    sl_f = [r for r in rep["schedule_slip"] if r["flag"]]
    st_f = [r for r in rep["new_stack"] if r["flag"]]
    q, lab = rep["data_quality"], rep["label_volume"]
    emp_jd = _employees_on_jd(cfg, {r["jd_id"] for r in jd_f}) if jd_f else []
    new_sk = sorted({s for r in st_f for s in r["new_stack_skills"]})
    cov = _module_coverage(cfg, new_sk) if new_sk else {}
    return [
        _trigger("T1_JD_DRIFT", "A JD's skills or required levels changed between versions",
                 "change_fraction >= %.2f" % dr["jd_change_threshold"],
                 max([r["change_fraction"] for r in rep["jd_drift"]] or [0.0]), bool(jd_f),
                 "Re-gate and re-plan every employee on the changed JD (--mode drift runs --mode ondemand for each); "
                 "the L&D partner reviews module coverage for the added skills; a new plan version needs a new sign-off",
                 "ld_partner", True, {"jds": sorted({r["jd_id"] for r in jd_f}), "employee_keys": emp_jd}),
        _trigger("T2_NEW_STACK", "A PoC or assignment targets a skill the employee has never used",
                 "target skill with current level 0", len(new_sk), bool(st_f),
                 "Check the catalogue covers the new skill; if a skill has no module, commission one",
                 "ld_partner", False,
                 {"new_stack_skills": new_sk, "covered_by_a_module": cov,
                  "catalogue_gap": sorted(k for k, v in cov.items() if not v)}),
        _trigger("T3_SCHEDULE_SLIP", "The same plan keeps slipping because of work-load events",
                 "%d or more work-load events moved it, with slip rate >= %.2f or max slip >= %d days" % (
                     int(dr["slip_recurring_events"]), dr["slip_rate_threshold"], int(dr["slip_days_threshold"])),
                 max([r["slip_rate"] for r in rep["schedule_slip"]] or [0.0]), bool(sl_f),
                 "Recalibrate the weekly-hours baseline for that team or role and warn the manager; "
                 "granted leave is excluded so the fairness rule is not touched",
                 "manager", False, {"plans": [r["plan_id"] for r in sl_f]}),
        _trigger("T4_DATA_QUALITY", "Rising share of quarantined employee records",
                 "quarantine rate >= %.2f" % q["threshold"], q["rate"], q["flag"],
                 "hr_admin reviews 02_quarantine_report.csv and fixes the source feed",
                 "hr_admin", False, {"records": q["records"], "quarantined": q["quarantined"]}),
        _trigger("T5_MODEL_READINESS", "Enough labelled outcomes to evaluate a learned ranking model",
                 "labelled outcomes >= %d" % lab["required"], lab["labelled_outcomes"], lab["flag"],
                 "Open a model review: offline backtest on point-in-time features, shadow mode beside the rules, "
                 "promote only if skill lift improves and the parity gap stays <= %.2f, with human approval"
                 % cfg["fairness"]["parity_max_gap"],
                 "ld_partner", False,
                 {"status": "READY" if lab["flag"] else "BLOCKED: %d of %d labelled outcomes" % (
                     lab["labelled_outcomes"], lab["required"])}),
    ]


def drift_report(run_id: str, cfg: dict, run_dir) -> dict:
    rep = {"jd_drift": jd_drift(cfg), "schedule_slip": slip_drift(cfg), "new_stack": stack_drift(cfg, run_dir),
           "data_quality": quality_drift(cfg, run_dir), "label_volume": label_volume(cfg),
           "thresholds": cfg["drift"]}
    rep["any_flag"] = (any(r["flag"] for k in ("jd_drift", "schedule_slip", "new_stack") for r in rep[k])
                       or rep["data_quality"]["flag"])
    rep["triggers"] = build_triggers(cfg, rep)
    write_json(run_dir / "06_drift_report.json", rep)
    return rep


def act_on_drift(cfg: dict, report_path, run_id: str | None = None) -> dict:
    """Run the triggers marked automatic: re-gate and re-plan each affected employee (on-demand). Everything else is
    listed for its owner. Re-planning keeps plan history and saves a new version only if the plan changed."""
    import json
    from orchestrate.run_pipeline import run_ondemand
    rep = json.loads(open(report_path, encoding="utf-8").read())
    done, pending = [], []
    con = oltp.connect(cfg)
    try:
        ids = {k: oltp.key_to_id(con, k) for t in rep["triggers"] if t["automatic"]
               for k in t["detail"].get("employee_keys", [])}
    finally:
        con.close()
    for t in rep["triggers"]:
        if not t["fired"]:
            continue
        if not t["automatic"]:
            pending.append({"trigger": t["id"], "owner": t["owner"], "action": t["action"]})
            continue
        for k in t["detail"].get("employee_keys", []):
            r = run_ondemand(cfg, ids[k], run_id)
            done.append({"trigger": t["id"], "employee_key": k, "plan_id": r["plan_id"], "version": r["version"],
                         "changed": r["changed"]})
    return {"replanned": done, "for_people": pending}
