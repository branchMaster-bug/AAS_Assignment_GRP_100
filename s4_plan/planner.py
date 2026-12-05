# === s4_plan --- Owner: E --- contract v1 ===
"""Plan engine: gaps -> retrieval -> closest sufficient module -> prerequisite closure ->
topological order with priority inheritance -> schedule -> rubric -> PENDING_HUMAN_REVIEW.

Steps (all deterministic, tie-breaks are stated):
 1  gaps with gap > 0, ordered by severity desc, skill_id asc
 2  retrieval: TF-IDF over module documents, top_k 5, min similarity 0.20, query = skill name + aliases
 3  candidate = retrieved module that the catalogue says teaches the skill (module_skills)
 4  choose the closest sufficient module: smallest level_out >= ceil(required); tie -> higher score, lower id.
    If none is sufficient, take the highest level_out and record a PARTIAL warning.
 5  prerequisite closure over module_prereqs (skip a prerequisite whose skills the employee already evidences)
 6  Kahn topological sort; ready modules ordered by effective severity desc (a prerequisite inherits the
    severity of the modules that depend on it), then module_id asc
 7  schedule with the shared capacity model (checkpoint = 2 working days after the module ends)
 8  attach the rubric, set status PENDING_HUMAN_REVIEW
"""
from __future__ import annotations

import heapq
import math
from datetime import date

import pandas as pd

from common import oltp
from common.capacity import ModuleSpec, schedule
from common.clock import parse_date
from common.contracts import APPROVAL_PENDING, Plan, PlanItem, StageError, StageResult
from common.logging import get_logger
from common.stores import read_table
from common.util import sha256_obj, write_json
from s1_ingest.vector import VectorIndex
from s3_features import registry as reg_mod
from s3_features.store import Loader, online_gaps, get_online_features
from s3_features.transforms import capacity_model, current_levels, latest_rows
from s5_schedule.recalc import build_capacity
from s2_quality import rbac
from s4_plan.rubric import build_rubric, is_complete

STAGE = "s4_plan"


class Catalogue:
    def __init__(self, cfg: dict, as_of: date):
        iso = as_of.isoformat()
        mods = read_table(cfg, "modules")
        self.modules = mods[mods["effective_date"] <= iso].set_index("module_id", drop=False)
        ms = read_table(cfg, "module_skills")
        self.skills_of: dict = {}
        self.teachers: dict = {}
        for _, r in ms.iterrows():
            if r["module_id"] not in self.modules.index:
                continue
            self.skills_of.setdefault(r["module_id"], {})[r["skill_id"]] = int(r["level_out"])
            self.teachers.setdefault(r["skill_id"], {})[r["module_id"]] = int(r["level_out"])
        self.prereqs: dict = {}
        for _, r in read_table(cfg, "module_prereqs").iterrows():
            self.prereqs.setdefault(r["module_id"], []).append(r["prereq_id"])
        sk = read_table(cfg, "skills")
        self.skill_name = dict(zip(sk["skill_id"], sk["name"]))
        self.skill_query = {r["skill_id"]: (r["name"] + " " + r["aliases"].replace("|", " ")).strip()
                            for _, r in sk.iterrows()}
        self.rubrics = read_table(cfg, "rubrics")
        self.sha = sha256_obj({"modules": mods.to_dict("records"), "skills": ms.to_dict("records"),
                               "prereqs": self.prereqs})[:12]


def select_modules(gaps: pd.DataFrame, cat: Catalogue, index: VectorIndex, cfg: dict) -> tuple[dict, list, list]:
    """Return ({module_id: info}, uncovered_skill_ids, warnings)."""
    rt = cfg["plan"]["retrieval"]
    chosen: dict = {}
    uncovered, warns = [], []
    for _, g in gaps.sort_values(["severity", "skill_id"], ascending=[False, True]).iterrows():
        if g["gap"] <= 0:
            continue
        sk = g["skill_id"]
        need = int(math.ceil(g["required"] - 1e-9))
        hits = index.search(cat.skill_query.get(sk, sk), "module", rt["top_k"], rt["min_similarity"])
        cands = [(h.ref_id, h.score, cat.teachers.get(sk, {}).get(h.ref_id)) for h in hits
                 if cat.teachers.get(sk, {}).get(h.ref_id) is not None]
        if not cands:
            uncovered.append(sk)
            warns.append("No catalogue module found for %s (%s); route to the L&D partner." % (sk, cat.skill_name.get(sk, sk)))
            continue
        suff = [c for c in cands if c[2] >= need]
        pool, partial = (suff, False) if suff else (cands, True)
        if partial:
            pick = sorted(pool, key=lambda c: (-c[2], -c[1], c[0]))[0]
            warns.append("PARTIAL coverage for %s: best module %s reaches level %d, level %d needed." % (
                sk, pick[0], pick[2], need))
        else:
            pick = sorted(pool, key=lambda c: (c[2], -c[1], c[0]))[0]
        info = chosen.setdefault(pick[0], {"gap_skills": [], "severity": 0.0, "retrieval": [], "role": "gap"})
        info["gap_skills"].append(sk)
        info["severity"] = max(info["severity"], float(g["severity"]))
        info["retrieval"].append({"skill": sk, "score": pick[1], "level_out": pick[2], "needed": need,
                                  "candidates": [c[0] for c in cands]})
    return chosen, sorted(set(uncovered)), warns


def close_prerequisites(chosen: dict, cat: Catalogue, cur: dict) -> tuple[dict, list]:
    warns: list[str] = []
    plan = dict(chosen)
    stack = sorted(plan)
    while stack:
        m = stack.pop()
        for p in sorted(cat.prereqs.get(m, [])):
            if p not in cat.modules.index:
                warns.append("Prerequisite %s of %s is not in the active catalogue." % (p, m))
                continue
            if p in plan:
                continue
            sk = cat.skills_of.get(p, {})
            if sk and all(cur.get(s, 0.0) >= lvl for s, lvl in sk.items()):
                warns.append("Prerequisite %s skipped: existing evidence already meets its outcomes." % p)
                continue
            plan[p] = {"gap_skills": [], "severity": 0.0, "retrieval": [], "role": "prerequisite", "needed_by": m}
            stack.append(p)
    return plan, warns


def _assert_acyclic(deps: dict) -> None:
    indeg = {m: len(ps) for m, ps in deps.items()}
    ready = [m for m, n in sorted(indeg.items()) if n == 0]
    seen = 0
    while ready:
        m = ready.pop()
        seen += 1
        for c, ps in deps.items():
            if m in ps:
                indeg[c] -= 1
                if indeg[c] == 0:
                    ready.append(c)
    if seen != len(deps):
        raise StageError("prerequisite cycle among selected modules")


def topo_order(plan: dict, cat: Catalogue) -> list:
    """Kahn with priority inheritance. Returns module ids in plan order."""
    deps: dict = {m: [p for p in cat.prereqs.get(m, []) if p in plan] for m in plan}
    children: dict = {m: [] for m in plan}
    for m, ps in deps.items():
        for p in ps:
            children[p].append(m)
    _assert_acyclic(deps)
    eff: dict = {}

    def effective(m: str) -> float:
        if m not in eff:
            eff[m] = max([plan[m]["severity"]] + [effective(c) for c in children[m]])
        return eff[m]

    for m in sorted(plan):
        effective(m)
    indeg = {m: len(deps[m]) for m in plan}
    heap = [(-eff[m], m) for m in sorted(plan) if indeg[m] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, m = heapq.heappop(heap)
        order.append(m)
        for c in sorted(children[m]):
            indeg[c] -= 1
            if indeg[c] == 0:
                heapq.heappush(heap, (-eff[c], c))
    if len(order) != len(plan):
        raise StageError("prerequisite cycle among selected modules")
    for m in plan:
        plan[m]["effective_severity"] = eff[m]
    return order


def conflict_warnings(inp, cat: "Catalogue", cfg: dict) -> list:
    """Conflicts a reviewer must see next to the plan (the gate flags them; the plan must not hide them).

    Feedback conflict : latest ratings from two sources disagree in polarity by >= gates.conflict_min_diff (G05).
    Expectation conflict: a Week-1 / KT note asks for a level 2+ away from the JD (CONFLICTS_JD); the plan
                          follows the JD level until a human decides."""
    out, min_diff = [], float(cfg["gates"]["conflict_min_diff"])
    by_skill: dict = {}
    for e in latest_rows(inp.evidence):
        by_skill.setdefault(e["skill_id"], []).append(e)
    for sk, rows in sorted(by_skill.items()):
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                if a["polarity"] != b["polarity"] and abs(float(a["rating"]) - float(b["rating"])) >= min_diff:
                    out.append("Feedback conflict on %s (%s): %s=%g (%s) vs %s=%g (%s); the current level uses their "
                               "mean, so confirm it before sign-off." % (
                                   sk, cat.skill_name.get(sk, sk), a["source"], float(a["rating"]), a["polarity"],
                                   b["source"], float(b["rating"]), b["polarity"]))
    jd = {r["skill_id"]: int(r["required_level"]) for r in inp.jd_rows}
    seen = set()
    for m in sorted(inp.mentions, key=lambda m: (m["skill_id"], -int(m["level"]))):
        if m["label"] == "CONFLICTS_JD" and m["skill_id"] not in seen:
            seen.add(m["skill_id"])
            out.append("Expectation conflict on %s (%s): a %s asks for level %d, the JD requires %s; planned to the JD "
                       "level until the manager confirms." % (
                           m["skill_id"], cat.skill_name.get(m["skill_id"], m["skill_id"]), m["doc_type"].replace("_", " "),
                           int(m["level"]), jd.get(m["skill_id"], "?")))
    return out


def build_plan(employee_id: str, key: str, case_id: str, track: str, gaps: pd.DataFrame, feats: dict,
               inp, cat: Catalogue, index: VectorIndex, cfg: dict, run_id: str, as_of: date,
               events: list = ()) -> Plan:
    """events: schedule events already applied to this employee's plan; a regenerated plan keeps them."""
    cur = current_levels(inp.evidence, cfg)
    chosen, uncovered, warns = select_modules(gaps, cat, index, cfg)
    full, w2 = close_prerequisites(chosen, cat, cur)
    warns += w2 + conflict_warnings(inp, cat, cfg)
    order = topo_order(full, cat)
    cap = capacity_model(inp, cfg)
    if events:
        cap = build_capacity(cfg, cap.baseline_hours, inp.leave_days, list(events), inp.calendar)
    specs = [ModuleSpec(m, float(cat.modules.loc[m, "hours"]), [p for p in cat.prereqs.get(m, []) if p in full])
             for m in order]
    start = as_of
    sched = schedule(specs, start, cap, int(cfg["plan"]["checkpoint_working_days"]))
    lineage = {"run_id": run_id, "plan_ruleset": cfg["plan"]["ruleset_version"],
               "feature_set": reg_mod.feature_set_version(), "catalogue_sha": cat.sha, "as_of": as_of.isoformat()}
    items = []
    for i, m in enumerate(order, 1):
        mod = cat.modules.loc[m]
        info = full[m]
        names = [cat.skill_name.get(s, s) for s in (info["gap_skills"] or sorted(cat.skills_of.get(m, {})))]
        rubric, rw = build_rubric(mod, cat.rubrics, names, cfg)
        warns += rw
        s, e, c = sched[m]
        items.append(PlanItem(
            module_id=m, seq=i, start=s, end=e, checkpoint=c, prereqs=[p for p in cat.prereqs.get(m, []) if p in full],
            gap_skills=sorted(info["gap_skills"]), rubric=rubric, status="PLANNED", title=mod["title"],
            hours=float(mod["hours"]),
            lineage={"role": info["role"], "needed_by": info.get("needed_by", ""),
                     "effective_severity": info["effective_severity"], "retrieval": info["retrieval"],
                     "rubric_template": "%s@v%d" % (mod["rubric_template_id"], int(mod["rubric_version"]))}))
    deadline = inp.deadline if track == "STACK_SHIFT" else ""
    risk = bool(deadline and items and max(it.checkpoint for it in items) > date.fromisoformat(deadline))
    plan_end = max((it.checkpoint for it in items), default=as_of)
    for o in cap.overrides:                     # known calendar busy windows (applied events are in the timeline diff)
        if o.event_id.startswith("CAL:") and o.end >= as_of and o.start <= plan_end:
            warns.append("High-load window %s %s to %s: study time planned at %g h/week." % (
                o.event_id.replace("CAL:", ""), o.start, o.end, o.hours_per_week))
    provisional = not inp.feed_present
    if provisional:
        warns.append("No usable HRMS schedule data (roster missing or schedule record quarantined): provisional plan at %s h/week; "
                     "refresh when valid roster data arrives." %
                     cfg["capacity"]["fallback_hours_per_week"])
    if risk:
        warns.append("Deadline risk: the final checkpoint falls after the PoC deadline %s." % deadline)
    return Plan(plan_id=oltp.plan_id_for_key(key), version=1, employee_id=employee_id, track=track,
                items=items, approval=APPROVAL_PENDING, case_id=case_id, provisional=provisional,
                baseline_hours=cap.baseline_hours, warnings=sorted(set(warns)), uncovered_gaps=uncovered,
                deadline=deadline, deadline_risk=risk, lineage=lineage)


# RBAC field each kind of plan warning reveals (prefix -> field in rbac_matrix.yaml). Unlisted -> "plan".
WARNING_FIELDS = (("Feedback conflict", "appraisal_ratings"), ("Expectation conflict", "week1_notes"),
                  ("High-load window", "availability_hours"), ("No usable HRMS schedule data", "availability_hours"))


def warning_field(w: str) -> str:
    return next((f for prefix, f in WARNING_FIELDS if w.startswith(prefix)), "plan")


STATUS_LABEL = {"DONE": "planned complete", "SHIFTED": "shifted", "PLANNED": "planned"}


def plan_markdown(plan: Plan, key: str, role: str | None = None) -> str:
    """The plan as Markdown. With `role`, only what that role may see (rbac_matrix.yaml, default deny)."""
    see = (lambda field: True) if role is None else (lambda field: rbac.can_view(role, field))
    if not see("plan"):
        raise StageError("role %s may not view plans" % role)
    title = "# Development plan - %s (%s)" % (plan.case_id, plan.track)
    L = [title + ("" if role is None else " - view for role %s" % role), "",
         "Status: **%s**. This plan is a draft for a named human reviewer; the system makes no decision." % plan.approval,
         "", "- Employee key: `%s`" % key, "- Plan: `%s` version %d" % (plan.plan_id, plan.version)]
    if see("availability_hours"):
        L.append("- Study capacity: %s h/week%s" % (plan.baseline_hours, " (provisional: no usable HRMS schedule data)" if plan.provisional else ""))
    L.append("- Lineage: " + ", ".join("%s=%s" % kv for kv in sorted(plan.lineage.items())))
    if plan.deadline:
        L.append("- PoC deadline: %s (%s)" % (plan.deadline, "at risk" if plan.deadline_risk else "met by the final checkpoint"))
    L += ["", "| # | Module | Hours | Start | End | Checkpoint | Prerequisites | Gap skills | Reviewer | Status |",
          "|---|--------|-------|-------|-----|------------|---------------|------------|----------|--------|"]
    for it in plan.items:
        L.append("| %d | %s %s | %g | %s | %s | %s | %s | %s | %s | %s |" % (
            it.seq, it.module_id, it.title, it.hours, it.start, it.end, it.checkpoint,
            ", ".join(it.prereqs) or "-", ", ".join(it.gap_skills) or "(prerequisite)", it.rubric.reviewer_role,
            STATUS_LABEL.get(it.status, it.status)))
    if any(it.status == "DONE" for it in plan.items):
        L += ["", "*Planned complete*: the planned end date has passed. There is no LMS completion feed, so the "
                  "reviewer confirms it at the module checkpoint."]
    if see("rubric"):
        L += ["", "## Rubrics", ""]
    for it in (plan.items if see("rubric") else []):
        L += ["### %s %s" % (it.module_id, it.title), "", "Task: " + it.rubric.task, "",
              "Criteria:"] + ["%d. %s" % (n, c) for n, c in enumerate(it.rubric.criteria, 1)] + [
              "", it.rubric.pass_rule, "Reviewer: " + it.rubric.reviewer_role, ""]
    shown = [w for w in plan.warnings if see(warning_field(w))]
    if shown:
        L += ["## Warnings", ""] + ["- " + w for w in shown] + [""]
    if len(shown) < len(plan.warnings):
        L += ["(%d warning(s) hidden for this role.)" % (len(plan.warnings) - len(shown)), ""]
    return "\n".join(L) + "\n"


def generate_plans(run_id: str, cfg: dict, as_of: str | None = None, employee: str | None = None) -> StageResult:
    """Batch: one plan per clean employee. On-demand: pass employee='EMP-001'."""
    lg = get_logger(run_id)
    asof = parse_date(as_of or cfg["sim_now"])
    cat = Catalogue(cfg, asof)
    index = VectorIndex(cfg)
    loader = Loader(cfg, asof)
    emps = loader.employees()
    con = oltp.connect(cfg)
    outs, n, summary = [], 0, []
    from s5_schedule.listener import load_events       # local import: listener imports this module
    all_events = load_events(cfg) if employee else {}
    for _, emp in emps.iterrows():
        eid = oltp.key_to_id(con, emp["employee_key"])
        if employee and eid != employee:
            continue
        gaps = online_gaps(eid, cfg, asof.isoformat())
        feats = get_online_features(eid, cfg, asof.isoformat()).values
        inp = loader.inputs(emp)
        pid = oltp.plan_id_for_key(emp["employee_key"])
        applied = [all_events[e] for e in oltp.applied_events(con, pid) if e in all_events]
        plan = build_plan(eid, emp["employee_key"], emp["case_id"], emp["track"], gaps, feats, inp, cat, index,
                          cfg, run_id, asof, applied)
        for it in plan.items:
            if not is_complete(it.rubric):
                raise StageError("incomplete rubric for " + it.module_id)
        existing = oltp.latest_version(con, plan.plan_id)
        prev = oltp.load_plan(con, plan.plan_id, existing) if existing else None
        if prev is not None and _same_plan(prev, plan):
            plan = prev                                   # nothing changed: no new version
        else:
            if existing:
                plan.version = existing + 1
            oltp.save_plan(con, plan, note="initial plan" if not existing else "regenerated on demand")
        fn = "04_plan_%s.md" % emp["case_id"]
        (lg.run_dir / fn).write_text(plan_markdown(plan, emp["employee_key"]), encoding="utf-8", newline="\n")
        outs.append(fn)
        n += 1
        lg.audit(STAGE, "PLAN_GENERATED", plan.plan_id, sha256_obj(plan.lineage), "v%d PENDING_HUMAN_REVIEW" % plan.version)
        summary.append({"case_id": emp["case_id"], "employee_key": emp["employee_key"], "track": emp["track"],
                        "plan_id": plan.plan_id, "version": plan.version, "modules": len(plan.items),
                        "planned_hours": sum(i.hours for i in plan.items),
                        "first_start": min(i.start for i in plan.items).isoformat() if plan.items else "",
                        "last_checkpoint": max(i.checkpoint for i in plan.items).isoformat() if plan.items else "",
                        "provisional": plan.provisional, "deadline_risk": plan.deadline_risk,
                        "uncovered_gaps": plan.uncovered_gaps, "approval": plan.approval})
    con.close()
    loader.close()
    if employee and not n:
        raise StageError("no plan generated: %s is unknown or quarantined" % employee)
    quarantined = _quarantined_cases(lg.run_dir, {s["case_id"] for s in summary})
    for case_id in quarantined:
        summary.append({"case_id": case_id, "employee_key": "", "track": "", "plan_id": "", "version": 0,
                        "modules": 0, "planned_hours": 0, "first_start": "", "last_checkpoint": "",
                        "provisional": False, "deadline_risk": False, "uncovered_gaps": [],
                        "approval": "NO_PLAN_QUARANTINED"})
    if not employee:
        pd.DataFrame(summary).sort_values("case_id").to_csv(lg.run_dir / "04_plan_summary.csv", index=False, lineterminator="\n")
        outs.append("04_plan_summary.csv")
    lg.log(STAGE, "INFO", "plans_end", "", "plans=%d quarantined_cases=%s" % (n, ",".join(quarantined)))
    return StageResult("s4_plan", run_id, True, len(emps), n, len(quarantined), 0, outs)


def _same_plan(a: Plan, b: Plan) -> bool:
    def sig(p):
        return ([(i.module_id, i.start, i.end, i.checkpoint) for i in p.items], p.deadline, p.deadline_risk,
                p.provisional, sorted(p.warnings))
    return sig(a) == sig(b)


def _quarantined_cases(run_dir, planned_cases: set) -> list:
    """Employee cases with a quarantined or held record that did not get a plan."""
    p = run_dir / "02_quarantine_report.csv"
    if not p.exists():
        return []
    q = pd.read_csv(p, dtype=str, keep_default_na=False)
    q = q[q["action"].isin(["QUARANTINED", "HELD"])]
    return sorted({c for c in q["case_id"] if c.startswith("CASE-") and c not in planned_cases})
