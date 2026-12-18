# === s4_plan --- Owner: E --- contract v1 ===
"""Human review: plan sign-off and module assessment against the rubric.

The system only drafts (PENDING_HUMAN_REVIEW). A person records a decision here:
  plan review        a manager or L&D partner signs off a plan version or asks for changes
  module assessment  the module's designated reviewer scores the rubric criteria; the pass rule is applied
Reviews are stored per plan version in the OLTP `reviews` table, so a later schedule event (new version)
needs a new review: a sign-off never silently carries over to a changed timeline.
"""
from __future__ import annotations

import json

from common import oltp
from common.contracts import StageError
from common.logging import get_logger
from common.util import sha256_obj, write_json, pseudonymise
from common.stores import bronze_dir
from s2_quality.pii import mask_text, load_name_lexicon
from s4_plan.rubric import evaluate

PLAN_DECISIONS = ("SIGNED_OFF", "CHANGES_REQUESTED")
PLAN_REVIEWER_ROLES = ("manager", "ld_partner")

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews(
  plan_id TEXT, version INTEGER, module_id TEXT, reviewer_role TEXT, decision TEXT, scores TEXT,
  result TEXT, note TEXT, recorded_at TEXT);
"""


def _rows(con, plan_id: str) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT * FROM reviews WHERE plan_id=? ORDER BY version, recorded_at, module_id", (plan_id,))]


def record_review(employee_id: str, role: str, run_id: str, cfg: dict, decision: str = "", module_id: str = "",
                  scores: list[int] | None = None, note: str = "") -> dict:
    lg = get_logger(run_id)
    con = oltp.connect(cfg)
    con.executescript(SCHEMA)
    plan_id = oltp.plan_id_for(con, employee_id)
    v = oltp.latest_version(con, plan_id)
    if not v:
        con.close()
        raise StageError("no plan for %s (unknown or quarantined)" % employee_id)
    plan = oltp.load_plan(con, plan_id, v)
    if module_id:                                            # module assessment against its rubric
        item = next((i for i in plan.items if i.module_id == module_id), None)
        if item is None:
            con.close()
            raise StageError("%s is not in %s v%d" % (module_id, plan_id, v))
        if role != item.rubric.reviewer_role:
            con.close()
            raise StageError("%s is assessed by %s, not %s" % (module_id, item.rubric.reviewer_role, role))
        res = evaluate(list(scores or []), cfg, n_criteria=len(item.rubric.criteria))
        decision = "MEETS_PASS_RULE" if res["meets_pass_rule"] else "BELOW_PASS_RULE"
        result = json.dumps(res, sort_keys=True)
    else:                                                    # plan sign-off
        if decision not in PLAN_DECISIONS:
            con.close()
            raise StageError("decision must be one of %s" % ", ".join(PLAN_DECISIONS))
        if role not in PLAN_REVIEWER_ROLES:
            con.close()
            raise StageError("plan sign-off is for %s, not %s" % (" or ".join(PLAN_REVIEWER_ROLES), role))
        result = ""
    # Mask sensitive information before storing reviewer notes
    names = load_name_lexicon(bronze_dir(cfg) / "raw" / "hr" / "people.csv")
    note, _ = mask_text(note, names)
    note = pseudonymise(note, cfg)
    at = lg.clock.stamp()
    con.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?,?)",
                (plan_id, v, module_id, role, decision, json.dumps(list(scores or [])), result, note, at))
    con.commit()
    rows = _rows(con, plan_id)
    con.close()
    write_json(lg.run_dir / ("09_reviews_%s.json" % plan.case_id), {"plan_id": plan_id, "reviews": rows})
    lg.audit("s4_plan", "HUMAN_REVIEW", plan_id, sha256_obj(rows[-1]), "v%d %s %s" % (v, module_id or "plan", decision),
             actor="role:" + role)
    return {"plan_id": plan_id, "version": v, "module_id": module_id, "role": role, "decision": decision}
