# === orchestrate --- Owner: C --- contract v1 ===
"""Targets and before/after evidence (convention: metrics defined here, measured by running code).

plan_relevance_strict   share of plan modules that directly teach a skill the employee has a gap in
plan_relevance_prereq   share that teach a gap skill or are a (transitive) prerequisite of one that does
gap_coverage            share of required gaps with a module whose outcome level reaches the requirement
rubric_clarity          share of plan items whose rubric has a task, 3-5 criteria, a pass rule and a reviewer role
auditability            share of items with lineage, plan versions with an audit entry, quarantined records with a reason
fairness_parity_gap     cohort parity gap from 03_fairness_check.json
schedule_update_latency measured per event and stored in timing.json (wall time, excluded from hashes)
skill_lift              evaluation only: post-training rubric score (rescaled to 0-1) minus the pre-training fitment
                        score (0-1) for every employee with a POST_TRAINING_SCORE label; read through open_labels
                        ("evaluation"), never by feature code
"""
from __future__ import annotations

import json
import math
from datetime import date

import pandas as pd

from common import oltp
from common.stores import open_labels, read_table
from common.util import read_jsonl, write_json
from s4_plan.rubric import is_complete


def _prereq_closure(mods: set, prereqs: dict) -> set:
    out, stack = set(), list(mods)
    while stack:
        m = stack.pop()
        for p in prereqs.get(m, []):
            if p not in out:
                out.add(p)
                stack.append(p)
    return out


def skill_lift(cfg: dict, run_dir) -> dict:
    """Skill lift after training = post score (rubric 1-5 rescaled to 0-1) - pre-training fitment (0-1).
    Pre-training fitment is the feature value as of the plan date; the post score is an outcome dated later, so this
    is an evaluation, never an input to any feature or plan."""
    lo, hi = float(cfg["rubric"]["scale_min"]), float(cfg["rubric"]["scale_max"])
    path = open_labels("evaluation", cfg)
    rows = []
    if path.exists():
        lab = pd.read_csv(path, dtype=str)
        lab = lab[lab["label_type"] == "POST_TRAINING_SCORE"]
        feats = pd.read_csv(run_dir / "03_features_offline.csv").set_index("employee_key")
        for _, r in lab.iterrows():
            if r["employee_key"] not in feats.index:
                continue
            pre = float(feats.loc[r["employee_key"], "fitment_score"])
            post = round((float(r["value"]) - lo) / (hi - lo), 4)
            rows.append({"employee_key": r["employee_key"], "pre_fitment": round(pre, 4), "post_score_scaled": post,
                         "lift": round(post - pre, 4), "outcome_date": r["event_time"]})
    mean = round(sum(x["lift"] for x in rows) / len(rows), 4) if rows else None
    return {"definition": "post-training rubric score rescaled to 0-1, minus pre-training fitment score",
            "n_scored": len(rows), "mean_lift": mean, "per_employee": rows,
            "target": "> %s" % cfg["metrics_targets"]["skill_lift_min"],
            "met": (mean is not None and mean > float(cfg["metrics_targets"]["skill_lift_min"])),
            "caveat": "evaluation only; %d employee(s) have a post-training score, so this is a demonstration of the "
                      "measurement, not a statistical result" % len(rows)}


def compute_metrics(run_id: str, cfg: dict, run_dir, timings: dict) -> dict:
    con = oltp.connect(cfg)
    ms = read_table(cfg, "module_skills")
    teaches = {}
    for _, r in ms.iterrows():
        teaches.setdefault(r["module_id"], {})[r["skill_id"]] = int(r["level_out"])
    prereqs = {}
    for _, r in read_table(cfg, "module_prereqs").iterrows():
        prereqs.setdefault(r["module_id"], []).append(r["prereq_id"])
    gaps_all = pd.read_csv(run_dir / "03_gap_detail.csv")
    strict_n = aware_n = total = complete = covered = gap_total = 0
    lineage_ok = lineage_total = 0
    per_case = {}
    for pid in oltp.plan_ids(con):
        plan = oltp.load_plan(con, pid, 1)       # relevance is judged on the plan as first generated
        key = oltp.id_to_key(con, plan.employee_id)
        g = gaps_all[(gaps_all["employee_key"] == key) & (gaps_all["gap"] > 0)]
        need = {r["skill_id"]: int(math.ceil(r["required"] - 1e-9)) for _, r in g.iterrows()}
        mods = {i.module_id for i in plan.items}
        direct = {m for m in mods if any(s in need for s in teaches.get(m, {}))}
        aware = direct | (_prereq_closure(direct, prereqs) & mods)
        strict_n += len(direct)
        aware_n += len(aware)
        total += len(mods)
        complete += sum(1 for i in plan.items if is_complete(i.rubric))
        cov = sum(1 for s, lvl in need.items() if any(teaches.get(m, {}).get(s, 0) >= lvl for m in mods))
        covered += cov
        gap_total += len(need)
        for i in plan.items:
            lineage_total += 1
            lineage_ok += int(bool(i.lineage.get("rubric_template")) and "role" in i.lineage and bool(plan.lineage.get("run_id")))
        per_case[plan.case_id] = {"modules": len(mods), "strict": len(direct), "prereq_aware": len(aware),
                                  "gaps": len(need), "gaps_covered": cov}
    audit_lines = [json.loads(x) for x in (run_dir / "audit.log").read_text(encoding="utf-8").splitlines() if x.strip()]
    audited = {(a["record_id"], a["outcome"].split(" ", 1)[0]) for a in audit_lines
               if a["action"] in ("PLAN_GENERATED", "PLAN_VERSION_CREATED", "PLAN_ROLLBACK")}
    versions = con.execute("SELECT plan_id, version FROM plans").fetchall()
    con.close()
    ver_ok = sum(1 for v in versions if (v["plan_id"], "v%d" % v["version"]) in audited)   # every version, not just the id
    q = pd.read_csv(run_dir / "02_quarantine_report.csv", dtype=str, keep_default_na=False)
    qq = q[q["action"].isin(["QUARANTINED", "HELD"])]
    q_ok = int((qq["rule"].str.len() > 0).sum())
    checks = lineage_total + len(versions) + len(qq)
    passed = lineage_ok + min(ver_ok, len(versions)) + q_ok
    fair = json.loads((run_dir / "03_fairness_check.json").read_text(encoding="utf-8"))
    leak = json.loads((run_dir / "03_leakage_check.json").read_text(encoding="utf-8"))
    t = cfg["metrics_targets"]
    m = {
        "plan_relevance_strict": round(strict_n / total, 4) if total else 0.0,
        "plan_relevance_prereq_aware": round(aware_n / total, 4) if total else 0.0,
        "gap_coverage": round(covered / gap_total, 4) if gap_total else 1.0,
        "rubric_clarity": round(complete / total, 4) if total else 0.0,
        "auditability": round(passed / checks, 4) if checks else 0.0,
        "fairness_parity_gap": fair["cohort"]["group_parity_gap"],
        "fairness_counterfactual_max_change": fair["counterfactual"]["max_fitment_feature_change"],
        "leakage_check_pass": leak["pass"],
        "skill_lift": skill_lift(cfg, run_dir),
        "per_case": dict(sorted(per_case.items())),
        "targets": {"plan_relevance": t["plan_relevance"], "rubric_clarity": t["rubric_clarity"],
                    "auditability": t["auditability"], "fairness_parity_gap_max": cfg["fairness"]["parity_max_gap"],
                    "schedule_update_latency_ms": t["schedule_update_latency_ms"]},
        "latency_note": "schedule-update latency is measured per event in timing.json (wall clock, not hashed)",
    }
    m["targets_met"] = {
        "plan_relevance": m["plan_relevance_prereq_aware"] >= t["plan_relevance"],
        "rubric_clarity": m["rubric_clarity"] >= t["rubric_clarity"],
        "auditability": m["auditability"] >= t["auditability"],
        "fairness": m["fairness_parity_gap"] <= cfg["fairness"]["parity_max_gap"],
        "latency": all(v <= t["schedule_update_latency_ms"] for v in timings.get("event_latency_ms", {}).values()),
    }
    write_json(run_dir / "06_metrics.json", m)
    return m


def before_after(run_id: str, cfg: dict, run_dir) -> str:
    con = oltp.connect(cfg)
    L = ["# Before and after a schedule change", "",
         "Each plan is shown as generated (v1) and after the schedule events were applied. Every version is a draft "
         "with status PENDING_HUMAN_REVIEW; nothing here is a decision.", ""]
    for pid in oltp.plan_ids(con):
        last = oltp.latest_version(con, pid)
        v1, vn = oltp.load_plan(con, pid, 1), oltp.load_plan(con, pid, last)
        key = oltp.id_to_key(con, vn.employee_id)
        ev = [r["event_id"] for r in con.execute("SELECT event_id FROM plans WHERE plan_id=? AND version>1 ORDER BY version", (pid,))]
        L += ["## %s - %s (`%s`)" % (vn.case_id, vn.track, key), "",
              "Plan versions: v1 to v%d. Events: %s." % (last, ", ".join(e for e in ev if e) or "none")]
        end1, endn = max(i.checkpoint for i in v1.items), max(i.checkpoint for i in vn.items)
        L += ["Final checkpoint: %s before, %s after (%+d calendar days)." % (end1, endn, (endn - end1).days)]
        if vn.deadline:
            moved = "" if v1.deadline == vn.deadline else " (moved from %s)" % v1.deadline
            L.append("PoC deadline %s%s: %s before, %s after." % (
                vn.deadline, moved, "at risk" if v1.deadline_risk else "met", "at risk" if vn.deadline_risk else "met"))
        L += ["", "| Module | Before (start - end) | After (start - end) | Change |", "|---|---|---|---|"]
        old = {i.module_id: i for i in v1.items}
        for i in sorted(vn.items, key=lambda x: x.seq):
            o = old[i.module_id]
            d = (i.end - o.end).days
            L.append("| %s %s | %s - %s | %s - %s | %s |" % (
                i.module_id, i.title, o.start, o.end, i.start, i.end,
                "unchanged" if (o.start, o.end) == (i.start, i.end) else "moved %+d days" % d))
        L.append("")
    con.close()
    text = "\n".join(L) + "\n"
    (run_dir / "06_before_after_summary.md").write_text(text, encoding="utf-8", newline="\n")
    return text
