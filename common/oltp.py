# === common --- Owner: B --- contract v1 ===
"""Low-latency operational store (SQLite): active plans, versioned timelines, diffs, online features.

The identity_map table is the only place that links a hashed employee key to the employee ID.
Plan history is append-only: every change, including a rollback, writes a new version.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date

from common.contracts import Plan, PlanItem, Rubric, TimelineDiff
from common.stores import oltp_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS identity_map(employee_key TEXT PRIMARY KEY, employee_id TEXT, case_id TEXT, track TEXT);
CREATE TABLE IF NOT EXISTS plans(
  plan_id TEXT, version INTEGER, employee_id TEXT, case_id TEXT, track TEXT, approval TEXT,
  provisional INTEGER, baseline_hours REAL, deadline TEXT, deadline_risk INTEGER, warnings TEXT,
  uncovered TEXT, lineage TEXT, event_id TEXT, parent_version INTEGER, note TEXT,
  PRIMARY KEY(plan_id, version));
CREATE TABLE IF NOT EXISTS plan_items(
  plan_id TEXT, version INTEGER, seq INTEGER, module_id TEXT, title TEXT, hours REAL, start TEXT, end TEXT,
  checkpoint TEXT, status TEXT, prereqs TEXT, gap_skills TEXT, rubric TEXT, lineage TEXT,
  PRIMARY KEY(plan_id, version, module_id));
CREATE TABLE IF NOT EXISTS timeline_diffs(
  plan_id TEXT, from_v INTEGER, to_v INTEGER, event_id TEXT, module_id TEXT, old_start TEXT, old_end TEXT,
  new_start TEXT, new_end TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS events_applied(event_id TEXT PRIMARY KEY, plan_id TEXT, to_v INTEGER);
CREATE TABLE IF NOT EXISTS online_features(
  employee_key TEXT, as_of TEXT, feature_set_version TEXT, feature TEXT, value REAL,
  PRIMARY KEY(employee_key, as_of, feature));
CREATE TABLE IF NOT EXISTS reviews(
  plan_id TEXT, version INTEGER, module_id TEXT, reviewer_role TEXT, decision TEXT, scores TEXT,
  result TEXT, note TEXT, recorded_at TEXT);
CREATE TABLE IF NOT EXISTS online_gaps(
  employee_key TEXT, as_of TEXT, skill_id TEXT, origin TEXT, required REAL, current REAL, gap REAL,
  importance INTEGER, severity REAL, PRIMARY KEY(employee_key, as_of, skill_id));
"""


def connect(cfg: dict) -> sqlite3.Connection:
    p = oltp_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.row_factory = sqlite3.Row
    return con


def init_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()


def put_identity(con, rows: list[dict]) -> None:
    con.executemany("INSERT OR REPLACE INTO identity_map VALUES(?,?,?,?)",
                    [(r["employee_key"], r["employee_id"], r["case_id"], r["track"]) for r in rows])
    con.commit()


def key_to_id(con, key: str) -> str:
    row = con.execute("SELECT employee_id FROM identity_map WHERE employee_key=?", (key,)).fetchone()
    return row["employee_id"] if row else ""


def id_to_key(con, emp_id: str) -> str:
    row = con.execute("SELECT employee_key FROM identity_map WHERE employee_id=?", (emp_id,)).fetchone()
    return row["employee_key"] if row else ""


def plan_id_for(con, employee_id: str) -> str:
    """Plan IDs carry the salted key, never the raw employee ID, so they are safe in outputs."""
    return "PLAN-" + id_to_key(con, employee_id)


def plan_id_for_key(key: str) -> str:
    return "PLAN-" + key


def latest_version(con, plan_id: str) -> int:
    row = con.execute("SELECT MAX(version) AS v FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
    return int(row["v"]) if row and row["v"] is not None else 0


def plan_ids(con) -> list[str]:
    return [r["plan_id"] for r in con.execute("SELECT DISTINCT plan_id FROM plans ORDER BY plan_id")]


def save_plan(con, plan: Plan, event_id: str = "", parent_version: int | None = None, note: str = "") -> None:
    con.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        plan.plan_id, plan.version, plan.employee_id, plan.case_id, plan.track, plan.approval,
        int(plan.provisional), plan.baseline_hours, plan.deadline, int(plan.deadline_risk),
        json.dumps(plan.warnings), json.dumps(plan.uncovered_gaps), json.dumps(plan.lineage, sort_keys=True),
        event_id, parent_version, note))
    for it in plan.items:
        con.execute("INSERT INTO plan_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            plan.plan_id, plan.version, it.seq, it.module_id, it.title, it.hours, it.start.isoformat(),
            it.end.isoformat(), it.checkpoint.isoformat(), it.status, json.dumps(it.prereqs),
            json.dumps(it.gap_skills), json.dumps(it.rubric.__dict__, sort_keys=True),
            json.dumps(it.lineage, sort_keys=True)))
    con.commit()


def load_plan(con, plan_id: str, version: int | None = None) -> Plan:
    v = version if version is not None else latest_version(con, plan_id)
    p = con.execute("SELECT * FROM plans WHERE plan_id=? AND version=?", (plan_id, v)).fetchone()
    if p is None:
        raise KeyError("no such plan version: %s v%s" % (plan_id, v))
    items = []
    for r in con.execute("SELECT * FROM plan_items WHERE plan_id=? AND version=? ORDER BY seq", (plan_id, v)):
        items.append(PlanItem(
            module_id=r["module_id"], seq=r["seq"], start=date.fromisoformat(r["start"]),
            end=date.fromisoformat(r["end"]), checkpoint=date.fromisoformat(r["checkpoint"]),
            prereqs=json.loads(r["prereqs"]), gap_skills=json.loads(r["gap_skills"]),
            rubric=Rubric(**json.loads(r["rubric"])), status=r["status"], title=r["title"], hours=r["hours"],
            lineage=json.loads(r["lineage"])))
    return Plan(plan_id=p["plan_id"], version=p["version"], employee_id=p["employee_id"], track=p["track"],
                items=items, approval=p["approval"], case_id=p["case_id"], provisional=bool(p["provisional"]),
                baseline_hours=p["baseline_hours"], warnings=json.loads(p["warnings"]),
                uncovered_gaps=json.loads(p["uncovered"]), deadline=p["deadline"],
                deadline_risk=bool(p["deadline_risk"]), lineage=json.loads(p["lineage"]))


def save_diff(con, diff: TimelineDiff) -> None:
    con.executemany("INSERT INTO timeline_diffs VALUES(?,?,?,?,?,?,?,?,?,?)", [
        (diff.plan_id, diff.from_v, diff.to_v, diff.event_id, r["module_id"], r["old_start"], r["old_end"],
         r["new_start"], r["new_end"], r["reason"]) for r in diff.rows])
    con.commit()


def event_applied(con, event_id: str) -> bool:
    return con.execute("SELECT 1 FROM events_applied WHERE event_id=?", (event_id,)).fetchone() is not None


def mark_event(con, event_id: str, plan_id: str, to_v: int) -> None:
    con.execute("INSERT INTO events_applied VALUES(?,?,?)", (event_id, plan_id, to_v))
    con.commit()


def applied_events(con, plan_id: str) -> list[str]:
    return [r["event_id"] for r in con.execute(
        "SELECT event_id FROM events_applied WHERE plan_id=? ORDER BY to_v", (plan_id,))]
