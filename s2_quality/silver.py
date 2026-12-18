# === s2_quality --- Owner: C --- contract v1 ===
"""Build the Silver tables from records that passed the gates (payloads already masked)."""
from __future__ import annotations

import pandas as pd

from common.stores import SILVER_SCHEMA, write_table
from common.util import employee_key, pseudonymise

DOC_TYPES_WITH_MENTIONS = ("week1_note", "kt_document", "meeting_notes", "transcript", "poc_brief")
DOC_TYPES_WITH_TEXT = ("resume", "week1_note", "kt_document", "meeting_notes", "transcript", "poc_brief")


def _d(x) -> str:
    return str(x or "")[:10]


def build_silver(cfg: dict, records: list[dict]) -> dict[str, int]:
    rows: dict[str, list[dict]] = {name: [] for name in SILVER_SCHEMA}
    for r in records:
        dt, p, eid = r["doc_type"], r["payload"], r["employee_id"]
        ek = employee_key(eid, cfg) if eid else ""
        rid, et = pseudonymise(r["record_id"], cfg), _d(r["event_time"])
        if dt == "profile":
            rows["employees"].append({
                "employee_key": ek, "case_id": r["case_id"], "track": p["track"], "role_title": p.get("role_title", ""),
                "joining_date": _d(p.get("joining_date")), "current_jd_id": p.get("current_jd_id") or "",
                "current_jd_version": p.get("current_jd_version") or 0, "target_jd_id": p.get("target_jd_id") or "",
                "target_jd_version": p.get("target_jd_version") or 0, "event_time": et})
        elif dt == "catalogue_skills":
            rows["skills"].extend(p["rows"])
        elif dt == "jd":
            for q in p["skills"]:
                rows["jd_skills"].append({
                    "jd_id": p["jd_id"], "version": p["version"], "effective_date": p["effective_date"],
                    "role_title": p.get("role_title", ""), "skill_id": q["skill_id"],
                    "required_level": q["required_level"], "importance": q["importance"],
                    "is_latest": int(bool(p.get("is_latest")))})
        elif dt == "module":
            rows["modules"].append({k: p[k] for k in ("module_id", "title", "description", "hours",
                                                       "rubric_template_id", "rubric_version", "reviewer_role",
                                                       "effective_date")})
            for sk, lvl in sorted(p["skills"].items()):
                rows["module_skills"].append({"module_id": p["module_id"], "skill_id": sk, "level_out": lvl})
            for pre in p["prereqs"]:
                rows["module_prereqs"].append({"module_id": p["module_id"], "prereq_id": pre})
        elif dt == "rubric":
            rows["rubrics"].append({"template_id": p["template_id"], "version": p["version"],
                                    "effective_date": p["effective_date"], "task_type": p["task_type"],
                                    "task_template": p["task_template"], "criteria": "|".join(p["criteria"]),
                                    "reviewer_role": p["reviewer_role"]})
        elif dt in ("interview", "appraisal", "feedback360", "project_history"):
            for q in p["rows"]:
                rows["evidence"].append({"employee_key": ek, "source": q["source"], "skill_id": q["skill_id"],
                                         "rating": q["rating"], "polarity": q["polarity"],
                                         "event_time": _d(q["event_time"]), "record_id": rid})
        elif dt == "schedule":
            rows["sched_feed"].append({"employee_key": ek, "feed_present": int(bool(p.get("feed_present")))})
            for s in p.get("shift", []):
                rows["shift"].append({"employee_key": ek, "shift_group": s["shift_group"],
                                      "event_time": _d(s["from_date"])})
            for l in p.get("leave", []):
                rows["leave"].append({"employee_key": ek, "start_date": l["start_date"], "end_date": l["end_date"],
                                      "leave_type": l["leave_type"], "event_time": _d(l["recorded_on"])})
            for c in p.get("calendar", []):
                rows["calendar"].append({"employee_key": ek, "event_type": c["event_type"],
                                         "start_date": c["start_date"], "end_date": c["end_date"],
                                         "load_level": c["load_level"], "event_time": _d(c["recorded_on"])})
        elif dt == "schedule_event":
            rows["events"].append({"event_id": p["event_id"], "employee_key": ek, "kind": p["kind"],
                                   "start_date": p["start"], "end_date": p["end"],
                                   "hours_per_week": p["hours_per_week"], "received_at": p["received_at"],
                                   "event_time": _d(p["received_at"]), "new_deadline": p.get("new_deadline", "")})
        if dt == "resume":
            for c in p.get("claims", []):
                rows["evidence"].append({"employee_key": ek, "source": "RESUME", "skill_id": c["skill_id"],
                                         "rating": c["level"], "polarity": "CLAIM", "event_time": et,
                                         "record_id": rid})
        if dt in DOC_TYPES_WITH_MENTIONS:
            for m in p.get("mentions", []):
                rows["mentions"].append({"employee_key": ek, "doc_type": dt, "skill_id": m["skill_id"],
                                         "label": m["label"], "level": m["level"], "event_time": et,
                                         "record_id": rid, "locator": "sentence %s" % m["sentence_idx"]})
        if dt == "poc_brief":
            for t in p.get("target_stack", []):
                rows["poc_targets"].append({"employee_key": ek, "skill_id": t["skill_id"],
                                            "required_level": t["required_level"], "importance": t["importance"],
                                            "deadline": _d(p.get("deadline")), "event_time": et, "record_id": rid})
        if dt in DOC_TYPES_WITH_TEXT:
            rows["documents"].append({"record_id": rid, "employee_key": ek, "doc_type": dt, "event_time": et,
                                      "sensitivity": p.get("sensitivity", ""),
                                      "source_system": r["prov"]["source_system"],
                                      "source_file": pseudonymise(r["prov"]["source_file"], cfg), "sha256": r["prov"]["sha256"],
                                      "text": p.get("text", "")})
    counts = {}
    for name, rs in rows.items():
        df = pd.DataFrame(rs, columns=list(SILVER_SCHEMA[name])) if rs else pd.DataFrame(columns=list(SILVER_SCHEMA[name]))
        write_table(cfg, name, df)
        counts[name] = len(df)
    return counts
