# === s3_features --- Owner: D --- contract v1 ===
"""Shared feature logic. Offline (batch) and online (single employee) paths both call
compute_features(): no training-serving skew by construction.

Inputs are plain rows already filtered to event_time <= as_of by the loader (store.py).
Nothing here reads leave, shift or travel data for fitment, gap or readiness values; those feed
only the capacity features, which the registry tags timeline_only.

Formulas (proficiency scale 0-4, importance 1-3):
  current(skill)  = mean over sources of the latest rating per source (INTERVIEW, APPRAISAL, 360, MENTOR, PROJECT);
                    if no observed rating: min(resume claim, resume_claim_cap); else 0
  gap             = max(0, required - current)
  severity        = gap * importance
  fitment_score   = sum(importance * min(current, required) / required) / sum(importance)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from common.capacity import CapacityModel, calendar_overrides
from common.contracts import GapRow
from common.util import r2

OBSERVED_SOURCES = ("INTERVIEW", "APPRAISAL", "360", "MENTOR", "PROJECT")
UNSAID_DOC_TYPES = ("week1_note", "kt_document")


@dataclass
class Inputs:
    employee_key: str
    track: str
    case_id: str = ""
    jd_rows: list = field(default_factory=list)       # target JD: skill_id, required_level, importance
    poc_rows: list = field(default_factory=list)      # PoC target stack
    mentions: list = field(default_factory=list)      # skill_id, label, level, doc_type
    evidence: list = field(default_factory=list)      # source, skill_id, rating, polarity, event_time
    feed_present: bool = True
    leave_days: set = field(default_factory=set)
    calendar: list = field(default_factory=list)      # start_date, end_date, load_level
    deadline: str = ""
    modules: dict = field(default_factory=dict)       # module_id -> {"prereqs": [...], "skills": {sid: level}}
    sources_used: list = field(default_factory=list)


def latest_rows(evidence: list) -> list:
    """Latest rating per (source, skill) for observed sources."""
    best: dict = {}
    for e in evidence:
        if e["source"] not in OBSERVED_SOURCES:
            continue
        k = (e["source"], e["skill_id"])
        if k not in best or e["event_time"] >= best[k]["event_time"]:
            best[k] = e
    return [best[k] for k in sorted(best)]


def current_levels(evidence: list, cfg: dict) -> dict:
    obs: dict = {}
    for e in latest_rows(evidence):
        obs.setdefault(e["skill_id"], []).append(float(e["rating"]))
    claims: dict = {}
    for e in evidence:
        if e["source"] == "RESUME":
            claims[e["skill_id"]] = max(claims.get(e["skill_id"], 0.0), float(e["rating"]))
    cap = float(cfg["features"]["resume_claim_cap"])
    out = {}
    for sk in sorted(set(obs) | set(claims)):
        out[sk] = r2(sum(obs[sk]) / len(obs[sk])) if sk in obs else r2(min(claims[sk], cap))
    return out


def derive_requirements(inp: Inputs, cfg: dict) -> list:
    """[(skill_id, required, importance, origin)] for the employee's track."""
    reqs: dict = {}
    if inp.track in ("ONBOARDING", "PROMOTION"):
        for r in inp.jd_rows:
            reqs[r["skill_id"]] = (float(r["required_level"]), int(r["importance"]), "JD")
    if inp.track == "ONBOARDING":
        unsaid: dict = {}
        for m in inp.mentions:
            if m["label"] == "NEW_RESPONSIBILITY" and m["doc_type"] in UNSAID_DOC_TYPES:
                unsaid[m["skill_id"]] = max(unsaid.get(m["skill_id"], 0), int(m["level"]))
        for sk, lvl in sorted(unsaid.items()):
            if sk not in reqs:
                reqs[sk] = (float(max(lvl, 1)), 2, "UNSAID")
    if inp.track == "STACK_SHIFT":
        for r in inp.poc_rows:
            reqs[r["skill_id"]] = (float(r["required_level"]), int(r["importance"]), "POC")
    return [(sk, v[0], v[1], v[2]) for sk, v in sorted(reqs.items())]


def _depth(mid: str, modules: dict, memo: dict) -> int:
    if mid in memo:
        return memo[mid]
    pre = [p for p in modules[mid]["prereqs"] if p in modules]
    memo[mid] = 0 if not pre else 1 + max(_depth(p, modules, memo) for p in pre)
    return memo[mid]


def capacity_model(inp: Inputs, cfg: dict) -> CapacityModel:
    c = cfg["capacity"]
    base = float(c["baseline_hours_per_week"] if inp.feed_present else c["fallback_hours_per_week"])
    overrides = calendar_overrides(inp.calendar, c["high_load_hours_per_week"])
    return CapacityModel(base, set(inp.leave_days), overrides, tuple(c["working_weekdays"]), int(c["horizon_days"]))


def compute_features(inp: Inputs, as_of: date, cfg: dict) -> tuple[dict, list]:
    """Return ({feature: value}, [GapRow])."""
    cur = current_levels(inp.evidence, cfg)
    reqs = derive_requirements(inp, cfg)
    gaps: list = []
    for sk, req, imp, origin in reqs:
        c = cur.get(sk, 0.0)
        gap = max(0.0, req - c)
        gaps.append(GapRow(inp.employee_key, sk, origin, req, c, r2(gap), imp, r2(gap * imp)))

    tot_imp = sum(g.importance for g in gaps) or 1
    fit = sum(g.importance * (min(g.current, g.required) / g.required) for g in gaps if g.required > 0) / tot_imp

    rows = latest_rows(inp.evidence)
    strengths = [float(e["rating"]) for e in rows if e["polarity"] == "STRENGTH"]
    gap_rows = [float(e["rating"]) for e in rows if e["polarity"] == "GAP"]
    sev_total = sum(g.severity for g in gaps)
    unsaid_sev = sum(g.severity for g in gaps if g.origin == "UNSAID")
    conflicts = len({m["skill_id"] for m in inp.mentions if m["label"] == "CONFLICTS_JD"})
    poc = [g for g in gaps if g.origin == "POC"]
    poc_sev = sum(g.severity for g in poc)
    weeks_to_deadline = 0.0
    if inp.track == "STACK_SHIFT" and inp.deadline:
        weeks_to_deadline = max(1.0, (date.fromisoformat(inp.deadline) - as_of).days / 7.0)
    urgency = 0.0
    if weeks_to_deadline > 0:
        urgency = min(1.0, poc_sev / (float(cfg["features"]["urgency_severity_per_week"]) * weeks_to_deadline))

    cap = capacity_model(inp, cfg)
    window = int(cfg["features"]["capacity_window_days"])
    avail = cap.minutes_between(as_of, as_of + timedelta(days=window - 1)) / 60.0
    horizon = as_of + timedelta(days=int(cfg["features"]["load_window_days"]) - 1)
    weeks = set()
    for ev in inp.calendar:
        if ev["load_level"] != "HIGH":
            continue
        d, end = date.fromisoformat(ev["start_date"]), date.fromisoformat(ev["end_date"])
        while d <= end:
            if as_of <= d <= horizon:
                weeks.add(d.isocalendar()[:2])
            d += timedelta(days=1)
    gap_skills = {g.skill_id for g in gaps if g.gap > 0}
    memo: dict = {}
    depths = [_depth(mid, inp.modules, memo) for mid, m in sorted(inp.modules.items())
              if gap_skills & set(m["skills"])]

    values = {
        "fitment_score": r2(fit),
        "req_skill_count": float(len(gaps)),
        "gap_skill_count": float(len(gap_skills)),
        "gap_total_severity": r2(sev_total),
        "interview_strength_index": r2(sum(strengths) / len(strengths) / 4.0) if strengths else 0.0,
        "improvement_severity": r2(sum((4.0 - x) / 4.0 for x in gap_rows) / len(gap_rows)) if gap_rows else 0.0,
        "unsaid_responsibility_delta": r2(unsaid_sev),
        "unsaid_conflict_count": float(conflicts),
        "promotion_readiness_gap": r2(1.0 - fit) if inp.track == "PROMOTION" else 0.0,
        "stack_delta_count": float(sum(1 for g in poc if g.gap > 0)),
        "stack_delta_severity": r2(poc_sev),
        "ramp_up_urgency": r2(urgency),
        "weekly_hours_baseline": float(cap.baseline_hours),
        "schedule_feed_present": 1.0 if inp.feed_present else 0.0,
        "avail_hours_next_4w": r2(avail),
        "high_load_weeks_next_8w": float(len(weeks)),
        "prereq_depth_max": float(max(depths) if depths else 0),
    }
    return values, gaps
