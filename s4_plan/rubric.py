# === s4_plan --- Owner: E --- contract v1 ===
"""Rubric attachment and evaluation.

Every plan item carries a rubric: a concrete task, 3-5 criteria, a pass rule and a named reviewer role.
Scoring: each criterion 1-5; pass = mean >= pass_mean (3.5) and no criterion below pass_min_criterion (3).
The rubric is evidence for a human reviewer; it never decides an outcome by itself.
"""
from __future__ import annotations

import pandas as pd

from common.contracts import ROLES, Rubric, StageError


def pass_rule_text(cfg: dict) -> str:
    r = cfg["rubric"]
    return "Score each criterion %d-%d. Pass when the mean is at least %s and no criterion is below %d." % (
        r["scale_min"], r["scale_max"], r["pass_mean"], r["pass_min_criterion"])


def build_rubric(module: pd.Series, rubrics: pd.DataFrame, skill_names: list[str], cfg: dict) -> tuple[Rubric, list[str]]:
    """Return (Rubric, warnings). Uses the template version the module declares."""
    warns: list[str] = []
    rows = rubrics[(rubrics["template_id"] == module["rubric_template_id"])
                   & (rubrics["version"] == int(module["rubric_version"]))]
    if rows.empty:
        raise StageError("no rubric template %s v%s for %s" % (
            module["rubric_template_id"], module["rubric_version"], module["module_id"]))
    t = rows.iloc[0]
    task = t["task_template"].replace("{title}", module["title"]).replace("{skills}", ", ".join(skill_names))
    criteria = [c for c in t["criteria"].split("|") if c]
    role = module["reviewer_role"] or t["reviewer_role"]
    if role not in ROLES:
        warns.append("reviewer role %s is not a defined role" % role)
    return Rubric(task=task, criteria=criteria, pass_rule=pass_rule_text(cfg), reviewer_role=role), warns


def is_complete(r: Rubric) -> bool:
    return bool(r.task.strip()) and 3 <= len(r.criteria) <= 5 and bool(r.pass_rule) and r.reviewer_role in ROLES


def evaluate(scores: list[int], cfg: dict, n_criteria: int | None = None) -> dict:
    """Apply the pass rule to a list of criterion scores (one per criterion)."""
    rb = cfg["rubric"]
    if not scores:
        raise StageError("no scores supplied")
    if n_criteria is not None and len(scores) != n_criteria:
        raise StageError("%d score(s) given for %d criteria" % (len(scores), n_criteria))
    for s in scores:
        if s < rb["scale_min"] or s > rb["scale_max"]:
            raise StageError("score %s outside scale %d-%d" % (s, rb["scale_min"], rb["scale_max"]))
    mean = sum(scores) / len(scores)
    ok = mean >= rb["pass_mean"] and min(scores) >= rb["pass_min_criterion"]
    return {"mean": round(mean, 2), "min": min(scores), "criteria_scored": len(scores), "meets_pass_rule": bool(ok)}
