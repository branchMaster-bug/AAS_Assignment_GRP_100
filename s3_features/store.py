# === s3_features --- Owner: D --- contract v1 ===
"""Feature store: offline (batch, Gold SQL) and online (single employee, OLTP) paths.

Both paths load rows through load_inputs(), which applies the same point-in-time filter
(event_time <= as_of) and then call transforms.compute_features(), the only place feature
values are produced. The offline table, the online store and an on-demand recompute must agree.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from common import oltp
from common.clock import parse_date
from common.contracts import FeatureRow, LeakageError, StageError, StageResult
from common.logging import get_logger
from common.stores import open_labels, read_table, shared_gold, silver_format
from common.util import sha256_obj, write_json
from s3_features import registry as reg_mod
from s3_features.transforms import Inputs, compute_features

STAGE = "s3_features"
FEATURE_NAMES = [
    "fitment_score", "req_skill_count", "gap_skill_count", "gap_total_severity", "interview_strength_index",
    "improvement_severity", "unsaid_responsibility_delta", "unsaid_conflict_count", "promotion_readiness_gap",
    "stack_delta_count", "stack_delta_severity", "ramp_up_urgency", "weekly_hours_baseline",
    "schedule_feed_present", "avail_hours_next_4w", "high_load_weeks_next_8w", "prereq_depth_max"]
TIME_TABLES = ["employees", "evidence", "mentions", "poc_targets", "leave", "calendar", "sched_feed",
               "jd_skills", "modules"]
FITMENT_FEATURES = [f for f in FEATURE_NAMES if f not in (
    "weekly_hours_baseline", "schedule_feed_present", "avail_hours_next_4w", "high_load_weeks_next_8w")]


def as_of_of(cfg: dict, as_of: str | None = None) -> date:
    return parse_date(as_of or cfg["sim_now"])


def _days(start: str, end: str) -> list:
    d, e, out = date.fromisoformat(start), date.fromisoformat(end), []
    while d <= e:
        out.append(d)
        d += timedelta(days=1)
    return out


class Loader:
    """Point-in-time reader over the Gold layer. Counts what it excluded for the leakage report."""

    def __init__(self, cfg: dict, as_of: date):
        self.cfg, self.as_of, self.iso = cfg, as_of, as_of.isoformat()
        self.gold = shared_gold(cfg)

    def close(self) -> None:
        self.gold.close()

    def _q(self, table: str, where: str, params: tuple = (), time_col: str = "event_time") -> pd.DataFrame:
        df = self.gold.query("SELECT * FROM " + table + " WHERE " + time_col + " <= ? " + where
                             + " ORDER BY 1, 2, 3", (self.iso,) + params)
        return df

    def exclusion_report(self) -> tuple[dict, dict]:
        """(rows_total, rows_after_as_of) per time-filtered table, counted once over the whole table."""
        cols = {"jd_skills": "effective_date", "modules": "effective_date"}
        totals, excluded = {}, {}
        for t in TIME_TABLES:
            col = cols.get(t)
            if t == "sched_feed":
                continue
            col = col or "event_time"
            totals[t] = int(self.gold.query("SELECT COUNT(*) AS n FROM " + t).iloc[0]["n"])
            excluded[t] = int(self.gold.query("SELECT COUNT(*) AS n FROM " + t + " WHERE " + col + " > ?",
                                              (self.iso,)).iloc[0]["n"])
        return totals, excluded

    def employees(self) -> pd.DataFrame:
        return self._q("employees", "")

    def inputs(self, emp: pd.Series) -> Inputs:
        key = emp["employee_key"]
        ev = self._q("evidence", "AND employee_key = ?", (key,))
        men = self._q("mentions", "AND employee_key = ?", (key,))
        poc = self._q("poc_targets", "AND employee_key = ?", (key,))
        lv = self._q("leave", "AND employee_key = ?", (key,))
        cal = self._q("calendar", "AND employee_key = ?", (key,))
        feed = self.gold.query("SELECT feed_present FROM sched_feed WHERE employee_key = ?", (key,))
        jd = pd.DataFrame()
        if emp["target_jd_id"]:
            jd = self._q("jd_skills", "AND jd_id = ? AND version = ?",
                         (emp["target_jd_id"], int(emp["target_jd_version"])), time_col="effective_date")
        mods = self.modules()
        leave_days = set()
        ignored = {t.upper() for t in self.cfg["capacity"].get("leave_ignored_types", [])}
        for _, r in lv.iterrows():
            if str(r.get("leave_type", "")).upper() not in ignored:       # cancelled/rejected leave frees the days
                leave_days.update(_days(r["start_date"], r["end_date"]))
        deadline = str(poc["deadline"].max()) if len(poc) else ""
        used = ["employees", "evidence", "mentions"]
        used += ["jd_skills"] if len(jd) else []
        used += ["poc_targets"] if len(poc) else []
        used += ["sched_feed", "leave", "calendar", "modules", "module_skills", "module_prereqs"]
        return Inputs(employee_key=key, track=emp["track"], case_id=emp["case_id"],
                      jd_rows=jd.to_dict("records"), poc_rows=poc.to_dict("records"),
                      mentions=men.to_dict("records"), evidence=ev.to_dict("records"),
                      feed_present=bool(len(feed) and int(feed.iloc[0]["feed_present"]) == 1),
                      leave_days=leave_days, calendar=cal.to_dict("records"), deadline=deadline,
                      modules=mods, sources_used=sorted(used))

    def modules(self) -> dict:
        m = self.gold.query("SELECT module_id FROM modules WHERE effective_date <= ? ORDER BY 1", (self.iso,))
        ids = list(m["module_id"])
        out = {i: {"prereqs": [], "skills": {}} for i in ids}
        for _, r in self.gold.query("SELECT * FROM module_skills ORDER BY 1,2").iterrows():
            if r["module_id"] in out:
                out[r["module_id"]]["skills"][r["skill_id"]] = int(r["level_out"])
        for _, r in self.gold.query("SELECT * FROM module_prereqs ORDER BY 1,2").iterrows():
            if r["module_id"] in out:
                out[r["module_id"]]["prereqs"].append(r["prereq_id"])
        return out


def compute_for(loader: Loader, emp: pd.Series, cfg: dict) -> tuple[FeatureRow, list]:
    inp = loader.inputs(emp)
    values, gaps = compute_features(inp, loader.as_of, cfg)
    row = FeatureRow(emp["employee_key"], loader.iso, reg_mod.feature_set_version(), values, inp.sources_used)
    return row, gaps


# --- batch ---------------------------------------------------------------------------------
def build_features(run_id: str, cfg: dict, as_of: str | None = None) -> StageResult:
    lg = get_logger(run_id)
    asof = as_of_of(cfg, as_of)
    reg = reg_mod.load_registry()
    reg_mod.assert_valid(reg, FEATURE_NAMES)
    lg.log(STAGE, "INFO", "features_start", "", "as_of=%s feature_set=%s" % (asof, reg_mod.feature_set_version()))

    loader = Loader(cfg, asof)
    rows, gap_rows, per_emp = [], [], {}
    emps = loader.employees()
    for _, emp in emps.iterrows():
        row, gaps = compute_for(loader, emp, cfg)
        rows.append(row)
        gap_rows += gaps
        per_emp[emp["employee_key"]] = emp
        lg.audit(STAGE, "FEATURES_COMPUTED", emp["employee_key"], sha256_obj(row.values), "OK")
    totals, excluded = loader.exclusion_report()
    loader.close()

    keys = {r.employee_id for r in rows}
    off = pd.DataFrame([{"employee_key": r.employee_id, "as_of": r.as_of,
                         "feature_set_version": r.feature_set_version, **r.values} for r in rows])
    off = off.sort_values("employee_key").reset_index(drop=True)
    name = "03_features_offline.csv"
    off.to_csv(lg.run_dir / name, index=False, lineterminator="\n")
    if silver_format(cfg) == "parquet":
        off.to_parquet(lg.run_dir / "03_features_offline.parquet", index=False)
    gaps_df = pd.DataFrame([g.__dict__ for g in gap_rows]).sort_values(
        ["employee_key", "skill_id"]).reset_index(drop=True)
    gaps_df.to_csv(lg.run_dir / "03_gap_detail.csv", index=False, lineterminator="\n")

    # online store
    con = oltp.connect(cfg)
    oltp.init_schema(con)
    con.execute("DELETE FROM online_features WHERE as_of = ?", (asof.isoformat(),))
    con.execute("DELETE FROM online_gaps WHERE as_of = ?", (asof.isoformat(),))
    for r in rows:
        con.executemany("INSERT INTO online_features VALUES(?,?,?,?,?)",
                        [(r.employee_id, r.as_of, r.feature_set_version, k, float(v)) for k, v in sorted(r.values.items())])
    con.executemany("INSERT INTO online_gaps VALUES(?,?,?,?,?,?,?,?,?)",
                    [(g.employee_key, asof.isoformat(), g.skill_id, g.origin, g.required, g.current, g.gap,
                      g.importance, g.severity) for g in gap_rows])
    con.commit()
    con.close()

    check = online_offline_check(cfg, asof, off)
    check.to_csv(lg.run_dir / "03_online_vs_offline_check.csv", index=False, lineterminator="\n")
    mism = int((~check["match"]).sum())
    leak = leakage_report(cfg, asof, reg, excluded, totals)
    write_json(lg.run_dir / "03_leakage_check.json", leak)
    fair = fairness_report(cfg, asof)
    write_json(lg.run_dir / "03_fairness_check.json", fair)
    if mism:
        raise StageError("online/offline feature mismatch: %d cells" % mism)
    if not fair["pass"]:
        raise StageError("fairness check failed (parity gap %s, limit %s): plans are not generated" % (
            fair["cohort"]["group_parity_gap"], fair["threshold"]))
    if not leak["pass"]:
        raise StageError("leakage check failed: %s" % (leak["registry_violations"] or leak["feature_code_label_references"]))
    lg.log(STAGE, "INFO", "features_end", "", "employees=%d gaps=%d mismatches=%d fairness_pass=%s" % (
        len(rows), len(gap_rows), mism, fair["pass"]))
    outs = [name, "03_gap_detail.csv", "03_online_vs_offline_check.csv", "03_leakage_check.json", "03_fairness_check.json"]
    return StageResult("s3_features", run_id, True, len(emps), len(rows), len(emps) - len(rows), 0, outs)


# --- online --------------------------------------------------------------------------------
def get_online_features(employee_id: str, cfg: dict, as_of: str | None = None) -> FeatureRow:
    """Low-latency read of one employee's features from the OLTP online store (no recompute)."""
    asof = as_of_of(cfg, as_of).isoformat()
    con = oltp.connect(cfg)
    key = oltp.id_to_key(con, employee_id)
    if not key:
        con.close()
        raise StageError("unknown employee " + employee_id)
    rows = con.execute("SELECT feature, value, feature_set_version FROM online_features WHERE employee_key=? "
                       "AND as_of=? ORDER BY feature", (key, asof)).fetchall()
    con.close()
    if not rows:
        raise StageError("no online features for %s as of %s" % (employee_id, asof))
    return FeatureRow(key, asof, rows[0]["feature_set_version"], {r["feature"]: r["value"] for r in rows}, ["oltp.online_features"])


def recompute_online(employee_id: str, cfg: dict, as_of: str | None = None) -> FeatureRow:
    """On-demand path: load one employee through the same Loader and compute (used for the equality check)."""
    asof = as_of_of(cfg, as_of)
    con = oltp.connect(cfg)
    key = oltp.id_to_key(con, employee_id)
    con.close()
    loader = Loader(cfg, asof)
    emps = loader.employees()
    sel = emps[emps["employee_key"] == key]
    if sel.empty:
        loader.close()
        raise StageError("employee not in point-in-time view: " + employee_id)
    row, _ = compute_for(loader, sel.iloc[0], cfg)
    loader.close()
    return row


def online_gaps(employee_id: str, cfg: dict, as_of: str | None = None) -> pd.DataFrame:
    asof = as_of_of(cfg, as_of).isoformat()
    con = oltp.connect(cfg)
    key = oltp.id_to_key(con, employee_id)
    df = pd.read_sql_query("SELECT skill_id, origin, required, current, gap, importance, severity FROM online_gaps "
                           "WHERE employee_key=? AND as_of=? ORDER BY skill_id", con, params=(key, asof))
    con.close()
    return df


def online_offline_check(cfg: dict, asof: date, off: pd.DataFrame) -> pd.DataFrame:
    con = oltp.connect(cfg)
    out = []
    for _, r in off.iterrows():
        emp_id = oltp.key_to_id(con, r["employee_key"])
        on = get_online_features(emp_id, cfg, asof.isoformat()).values
        rc = recompute_online(emp_id, cfg, asof.isoformat()).values
        for f in FEATURE_NAMES:
            a, b, c = float(r[f]), float(on[f]), float(rc[f])
            out.append({"employee_key": r["employee_key"], "feature": f, "offline": a, "online_store": b,
                        "recompute": c, "match": bool(abs(a - b) < 1e-9 and abs(a - c) < 1e-9)})
    con.close()
    return pd.DataFrame(out)


# --- leakage ------------------------------------------------------------------------------
_LABEL_READ = re.compile(r'labels_path\(|labels\.csv|open_labels\((?!"features")')


def label_references(folder: Path | None = None) -> list[str]:
    """file:line of every place in the feature code that could reach the labels store (the guard probe excepted)."""
    folder = Path(folder or Path(__file__).resolve().parent)
    hits = []
    for p in sorted(folder.glob("*.py")):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if _LABEL_READ.search(line) and not line.lstrip().startswith(("#", "_LABEL_READ")):
                hits.append("%s:%d" % (p.name, n))
    return hits


def leakage_report(cfg: dict, asof: date, reg: dict, excluded: dict, totals: dict) -> dict:
    guard_ok = False
    try:
        open_labels("features", cfg)
    except LeakageError:
        guard_ok = True
    problems = reg_mod.validate_registry(reg, FEATURE_NAMES)
    refs = label_references()
    return {
        "as_of": asof.isoformat(),
        "rule": "event_time <= as_of for every transactional table; catalogue rows effective_date <= as_of",
        "rows_total": {k: totals[k] for k in sorted(totals)},
        "rows_excluded_after_as_of": {k: excluded[k] for k in sorted(excluded)},
        "labels_store_read_by_features": bool(refs),          # measured: static scan of s3_features/*.py
        "feature_code_label_references": refs,
        "labels_guard_blocks_feature_code": guard_ok,
        "registry_violations": problems,
        "feature_set_version": reg_mod.feature_set_version(),
        "pass": bool(guard_ok and not problems and not refs),
    }


# --- fairness -----------------------------------------------------------------------------
def _cohort_inputs(row: pd.Series, jd_rows: list, skill_cols: list, cfg: dict) -> Inputs:
    ev = [{"source": "INTERVIEW", "skill_id": s, "rating": float(row[s]), "polarity": "STRENGTH",
           "event_time": "2026-12-01"} for s in skill_cols]
    n = int(row["leave_days_90d"])
    base = date(2026, 12, 1)
    leave = {base + timedelta(days=i) for i in range(n)}
    return Inputs(employee_key=row["employee_id"], track="PROMOTION", jd_rows=jd_rows, evidence=ev,
                  leave_days=leave, feed_present=True)


def fairness_report(cfg: dict, asof: date) -> dict:
    """(a) counterfactual: changing only schedule data must not move any fitment feature.
    (b) matched pairs: same skills, different shift/leave -> fitment parity gap <= threshold."""
    loader = Loader(cfg, asof)
    emps = loader.employees()
    cf_rows, max_cf = [], 0.0
    for _, emp in emps.iterrows():
        inp = loader.inputs(emp)
        base, _ = compute_features(inp, asof, cfg)
        alt = Inputs(**{**inp.__dict__})
        alt.feed_present = not inp.feed_present
        alt.leave_days = set(inp.leave_days) | {asof + timedelta(days=i) for i in range(1, 15)}
        alt.calendar = list(inp.calendar) + [{"start_date": asof.isoformat(),
                                              "end_date": (asof + timedelta(days=40)).isoformat(),
                                              "load_level": "HIGH"}]
        pert, _ = compute_features(alt, asof, cfg)
        diff = max(abs(base[f] - pert[f]) for f in FITMENT_FEATURES)
        timeline_moved = any(abs(base[f] - pert[f]) > 1e-9 for f in (
            "avail_hours_next_4w", "weekly_hours_baseline", "high_load_weeks_next_8w"))
        max_cf = max(max_cf, diff)
        cf_rows.append({"employee_key": emp["employee_key"], "max_fitment_feature_change": round(diff, 6),
                        "timeline_features_responded": bool(timeline_moved)})
    jd = loader.gold.query("SELECT * FROM jd_skills WHERE jd_id = 'JD-DE-01' AND version = 3 ORDER BY skill_id")
    loader.close()

    from common.config import ROOT
    cohort = pd.read_csv(ROOT / cfg["paths"]["data"] / "fairness" / "cohort.csv", dtype=str, keep_default_na=False)
    skill_cols = [c for c in cohort.columns if c.startswith("SKILL-")]
    jd_rows = jd.to_dict("records")
    fit = {}
    for _, r in cohort.iterrows():
        v, _ = compute_features(_cohort_inputs(r, jd_rows, skill_cols, cfg), asof, cfg)
        fit[r["employee_id"]] = (r["pair_id"], r["shift_group"], v["fitment_score"], v["avail_hours_next_4w"])
    by_group: dict = {}
    for pid, grp, f, a in fit.values():
        by_group.setdefault(grp, []).append(f)
    means = {g: round(sum(v) / len(v), 4) for g, v in sorted(by_group.items())}
    gap = round(max(means.values()) - min(means.values()), 4) if means else 0.0
    pair_gaps = {}
    for pid in sorted({p for p, *_ in fit.values()}):
        vals = [f for p, g, f, a in fit.values() if p == pid]
        pair_gaps[pid] = round(max(vals) - min(vals), 4)
    thr = float(cfg["fairness"]["parity_max_gap"])
    ok = bool(gap <= thr and max(pair_gaps.values(), default=0.0) <= thr and max_cf <= 1e-9)
    return {"threshold": thr, "as_of": asof.isoformat(),
            "counterfactual": {"description": "leave, roster feed and calendar perturbed; fitment features compared",
                               "max_fitment_feature_change": round(max_cf, 6), "employees": cf_rows},
            "cohort": {"pairs": len(pair_gaps), "mean_fitment_by_shift_group": means,
                       "group_parity_gap": gap, "max_pair_gap": max(pair_gaps.values(), default=0.0),
                       "pair_gaps": pair_gaps},
            "pass": ok}
