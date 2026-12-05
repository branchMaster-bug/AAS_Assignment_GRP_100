# === orchestrate --- Owner: C --- contract v1 ===
"""Drift report: JD skill-set change, schedule slip, new-stack skills. Reads Bronze (all versions), OLTP, Silver."""
from __future__ import annotations

from datetime import date

import pandas as pd

from common import oltp
from common.stores import bronze_dir, read_table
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
    con = oltp.connect(cfg)
    days_thr, rate_thr = int(cfg["drift"]["slip_days_threshold"]), float(cfg["drift"]["slip_rate_threshold"])
    rows = []
    for pid in oltp.plan_ids(con):
        last = oltp.latest_version(con, pid)
        if last < 2:
            continue
        v1, vn = oltp.load_plan(con, pid, 1), oltp.load_plan(con, pid, last)
        old = {i.module_id: i for i in v1.items}
        slips = [(i.end - old[i.module_id].end).days for i in vn.items]
        moved = [s for s in slips if s > 0]
        rate = len(moved) / len(slips) if slips else 0.0
        rows.append({"plan_id": pid, "case_id": vn.case_id, "versions": last, "modules": len(slips),
                     "modules_slipped": len(moved), "slip_rate": round(rate, 4), "max_slip_days": max(slips or [0]),
                     "final_checkpoint_slip_days": (max(i.checkpoint for i in vn.items) - max(i.checkpoint for i in v1.items)).days,
                     "flag": bool(rate >= rate_thr or (max(slips or [0]) >= days_thr))})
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


def drift_report(run_id: str, cfg: dict, run_dir) -> dict:
    rep = {"jd_drift": jd_drift(cfg), "schedule_slip": slip_drift(cfg), "new_stack": stack_drift(cfg, run_dir),
           "thresholds": cfg["drift"]}
    rep["any_flag"] = any(r["flag"] for k in ("jd_drift", "schedule_slip", "new_stack") for r in rep[k])
    write_json(run_dir / "06_drift_report.json", rep)
    return rep
