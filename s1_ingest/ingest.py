# === s1_ingest --- Owner: B --- contract v1 ===
"""Stage 1: multi-source ingestion into Bronze with provenance, retries and an audit trail.

Four data categories (plus outcome labels, which go to a separate store):
  profiles   : employees, resumes, interview / appraisal / 360 feedback, Week-1 notes, PoC briefs
  catalogues : skills, JDs, modules, rubric templates
  schedule   : HRMS shift roster and leave, sprint / PoC calendar, schedule-change events
  adhoc      : KT documents, meeting notes, transcripts
Every source file is copied verbatim to Bronze, hashed, and listed in the manifest. Parsed records
(raw, PII still present) are written to storage/bronze/records.jsonl for the quality gates.
"""
from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path

from common.clock import SimClock
from common.config import path_of
from common.contracts import (LABEL_UNRECONCILED, Provenance, Record, StageError, StageResult,
                              TransientIOError, to_dict)
from common.logging import get_logger
from common.stores import bronze_dir, labels_path, storage_dir
from common.util import employee_key, retry_call, sha256_bytes, sha256_obj, write_json, write_jsonl
from s1_ingest import parsers

STAGE = "s1_ingest"
_FLAKY_COUNTS: dict[str, int] = {}


# Columns each CSV source must have; a renamed or missing column stops ingest with a clear message.
REQUIRED_COLUMNS = {
    "catalogue/skills.csv": ["skill_id", "name", "category", "aliases"],
    "catalogue/jd_skills.csv": ["jd_id", "version", "effective_date", "role_title", "skill_id", "required_level",
                                "importance"],
    "hr/employees.csv": ["employee_id", "case_id", "track", "role_title", "joining_date", "record_time"],
    "feedback": ["employee_id", "source", "skill_id", "rating", "polarity", "comment", "event_time"],
    "feeds/hrms_shift.csv": ["employee_id", "shift_group", "from_date"],
    "feeds/hrms_leave.csv": ["employee_id", "start_date", "end_date", "leave_type", "recorded_on"],
    "feeds/calendar.csv": ["employee_id", "event_type", "start_date", "end_date", "load_level", "recorded_on"],
    "labels/outcomes.csv": ["employee_id", "label_type", "value", "event_time"],
}


def _rows(text: str, rel: str = "", need_key: str = "") -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    need = REQUIRED_COLUMNS.get(need_key or rel, [])
    missing = [c for c in need if c not in (reader.fieldnames or [])]
    if missing:
        raise StageError("%s is missing column(s): %s" % (rel, ", ".join(missing)))
    return list(reader)


def _int_or(v, default=None):
    try:
        return int(str(v).strip())
    except (ValueError, TypeError):
        return default


def _num_or_raw(v):
    """Ratings and levels: a number when it parses, otherwise the raw text so the gate can flag it."""
    s = str(v).strip()
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return s


class _Ctx:
    """Everything the file readers share inside one ingest call."""

    def __init__(self, run_id: str, cfg: dict):
        self.run_id, self.cfg = run_id, cfg
        self.lg = get_logger(run_id)
        self.data = path_of(cfg, "data")
        self.bronze = bronze_dir(cfg)
        self.manifest: list[dict] = []
        self.records: list[Record] = []
        self.retries: list[dict] = []
        self.files_by_category: dict[str, int] = {}

    # -- reading with retry ----------------------------------------------------------------
    def read(self, rel: str, category: str, source_system: str) -> tuple[str, str]:
        src = self.data / rel
        icfg = self.cfg["ingest"]
        flaky = icfg.get("flaky_feed")

        def attempt() -> bytes:
            if flaky and rel.endswith(flaky["name"]):
                n = _FLAKY_COUNTS.get(rel, 0)
                _FLAKY_COUNTS[rel] = n + 1
                if n < int(flaky["fail_first_n"]):
                    raise TransientIOError("simulated feed timeout reading " + rel)
            return src.read_bytes()

        def on_retry(k, exc, delay):
            self.retries.append({"file": rel, "attempt": k, "backoff_s": delay})
            self.lg.log(STAGE, "WARN", "retry", rel, "attempt %d failed (%s); back-off %.1fs" % (k, exc, delay))

        try:
            raw = retry_call(attempt, int(icfg["attempts"]), float(icfg["backoff_base_s"]), on_retry,
                             bool(icfg["real_sleep"]), (TransientIOError,))
        except TransientIOError as exc:
            self.lg.log(STAGE, "ERROR", "feed_unavailable", rel, str(exc))
            raise StageError("feed unavailable after %d attempts: %s" % (int(icfg["attempts"]), rel)) from exc
        except FileNotFoundError as exc:
            self.lg.log(STAGE, "ERROR", "missing_source", rel, "file not found")
            raise StageError("missing source file: " + rel) from exc
        digest = sha256_bytes(raw)
        dst = self.bronze / "raw" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        self.manifest.append({
            "object_id": "BRZ-%03d" % (len(self.manifest) + 1), "object_uri": "raw/" + rel, "layer": "bronze",
            "category": category, "source_file": rel, "source_system": source_system, "sha256": digest,
            "size_bytes": len(raw), "ingested_at": self.lg.clock.stamp(),
            "parser_version": icfg["parser_version"], "run_id": self.run_id})
        self.files_by_category[category] = self.files_by_category.get(category, 0) + 1
        self.lg.log(STAGE, "INFO", "file_ingested", rel, "category=%s bytes=%d" % (category, len(raw)))
        return raw.decode("utf-8-sig"), digest   # utf-8-sig: Excel "CSV UTF-8" adds a BOM

    def prov(self, system: str, rel: str, sha: str, locator: str = "") -> Provenance:
        return Provenance(system, rel, sha, self.lg.clock.stamp(), self.cfg["ingest"]["parser_version"], locator)

    def add(self, rec: Record) -> None:
        self.records.append(rec)


def ingest(run_id: str, cfg: dict) -> StageResult:
    lg = get_logger(run_id)
    _FLAKY_COUNTS.clear()
    ctx = _Ctx(run_id, cfg)
    lg.log(STAGE, "INFO", "stage_start", "", "ingest begins")
    bronze = ctx.bronze
    if bronze.exists():
        shutil.rmtree(bronze)
    bronze.mkdir(parents=True, exist_ok=True)

    # ---- catalogues ---------------------------------------------------------------------
    skills_txt, skills_sha = ctx.read("catalogue/skills.csv", "catalogues", "TAXONOMY")
    skills = _rows(skills_txt, "catalogue/skills.csv")
    lex = parsers.SkillLexicon(skills)
    ctx.add(Record("CAT:skills", "", "CATALOGUE", "catalogue_skills", "", {"rows": skills},
                   ctx.prov("TAXONOMY", "catalogue/skills.csv", skills_sha)))

    jd_txt, jd_sha = ctx.read("catalogue/jd_skills.csv", "catalogues", "JD_REPO")
    cat_txt, _ = ctx.read("catalogue/jd_catalogue.json", "catalogues", "JD_REPO")
    latest = json.loads(cat_txt)["latest_versions"]
    jd_groups: dict[tuple, list] = {}
    for i, r in enumerate(_rows(jd_txt, "catalogue/jd_skills.csv"), start=2):
        jd_groups.setdefault((r["jd_id"], _int_or(r["version"], 0)), []).append((i, r))
    jd_levels: dict[tuple, dict] = {}
    for (jd_id, ver), items in sorted(jd_groups.items()):
        first = items[0][1]
        reqs = [{"skill_id": r["skill_id"], "required_level": _num_or_raw(r["required_level"]),
                 "importance": _num_or_raw(r["importance"])} for _, r in items]
        jd_levels[(jd_id, ver)] = {q["skill_id"]: q["required_level"] for q in reqs
                                   if isinstance(q["required_level"], int)}
        payload = {"jd_id": jd_id, "version": ver, "effective_date": first["effective_date"],
                   "role_title": first["role_title"], "skills": reqs,
                   "latest_version": latest.get(jd_id), "is_latest": latest.get(jd_id) == ver}
        ctx.add(Record("JD:%s@v%d" % (jd_id, ver), "", "CATALOGUE", "jd", first["effective_date"], payload,
                       ctx.prov("JD_REPO", "catalogue/jd_skills.csv", jd_sha,
                                "rows %d-%d" % (items[0][0], items[-1][0]))))

    mod_txt, mod_sha = ctx.read("catalogue/modules.json", "catalogues", "LMS")
    mods = json.loads(mod_txt)
    rub_txt, rub_sha = ctx.read("catalogue/rubrics.json", "catalogues", "LMS")
    rubs = json.loads(rub_txt)
    for m in mods["modules"]:
        m = dict(m)
        m["rubric_latest_version"] = rubs["latest_versions"].get(m["rubric_template_id"])
        ctx.add(Record("MOD:" + m["module_id"], "", "CATALOGUE", "module", m["effective_date"], m,
                       ctx.prov("LMS", "catalogue/modules.json", mod_sha, m["module_id"])))
    for t in rubs["templates"]:
        t = dict(t)
        t["latest_version"] = rubs["latest_versions"].get(t["template_id"])
        ctx.add(Record("RUB:" + t["template_id"], "", "CATALOGUE", "rubric", t["effective_date"], t,
                       ctx.prov("LMS", "catalogue/rubrics.json", rub_sha, t["template_id"])))

    # ---- profiles -----------------------------------------------------------------------
    emp_txt, emp_sha = ctx.read("hr/employees.csv", "profiles", "HRIS")
    employees = []
    for i, r in enumerate(_rows(emp_txt, "hr/employees.csv"), start=2):
        r["current_jd_version"] = _int_or(r.get("current_jd_version"))
        r["target_jd_version"] = _int_or(r.get("target_jd_version"))
        employees.append(r)
        ctx.add(Record(r["employee_id"] + ":profile", r["employee_id"], r["case_id"], "profile",
                       r["record_time"], dict(r), ctx.prov("HRIS", "hr/employees.csv", emp_sha, "row %d" % i)))
    emp_by_id = {e["employee_id"]: e for e in employees}

    ctx.read("hr/people.csv", "profiles", "HRIS")   # name directory: Bronze copy only (PII lexicon)

    for rel, doc_type, system in (("hr/interview_feedback.csv", "interview", "ATS"),
                                  ("hr/appraisals.csv", "appraisal", "HRIS"),
                                  ("hr/feedback_360.csv", "feedback360", "HRIS"),
                                  ("hr/project_history.csv", "project_history", "PMO")):
        txt, sha = ctx.read(rel, "profiles", system)
        grouped: dict[str, list] = {}
        for i, r in enumerate(_rows(txt, rel, "feedback"), start=2):
            row = {"source": r["source"], "skill_id": r["skill_id"], "rating": _num_or_raw(r["rating"]),
                   "polarity": r["polarity"], "comment": r["comment"], "event_time": r["event_time"],
                   "row": i}
            grouped.setdefault(r["employee_id"], []).append(row)
        for eid, rows in sorted(grouped.items()):
            case = emp_by_id.get(eid, {}).get("case_id", "UNKNOWN")
            ctx.add(Record("%s:%s" % (eid, doc_type), eid, case, doc_type, max(r["event_time"] for r in rows),
                           {"rows": rows}, ctx.prov(system, rel, sha, "rows %d-%d" % (rows[0]["row"], rows[-1]["row"]))))

    default_level = int(cfg["features"]["default_unsaid_level"])

    def reference_levels(emp: dict | None) -> dict | None:
        """The formal reference a note is reconciled against: target JD, or current JD for a PoC."""
        if not emp:
            return None
        if emp["track"] == "STACK_SHIFT":
            key = (emp.get("current_jd_id"), emp.get("current_jd_version"))
        else:
            key = (emp.get("target_jd_id"), emp.get("target_jd_version"))
        return jd_levels.get(key)

    def md_docs(folder: str, category: str, doc_types_default: str | None = None) -> None:
        files = sorted((ctx.data / folder).glob("*.md"))
        for f in files:
            rel = f.relative_to(ctx.data).as_posix()
            text, sha = ctx.read(rel, category, "UNKNOWN")
            header, body = parsers.split_front_matter(text)
            system = header.get("source_system", "UNKNOWN")
            ctx.manifest[-1]["source_system"] = system
            doc_type = header.get("doc_type", doc_types_default or "unknown")
            eid = header.get("employee_id", "")
            emp = emp_by_id.get(eid)
            payload: dict = {"header": header, "text": body, "sensitivity": header.get("sensitivity", "")}
            try:
                if doc_type == "resume":
                    ms = parsers.extract_mentions(body, lex, use_years=True)
                    payload["claims"] = [{"skill_id": m["skill_id"],
                                          "level": m["level"] if m["level"] is not None else 2,
                                          "cue": m["cue"]} for m in ms]
                else:
                    ms = parsers.extract_mentions(body, lex, use_years=False, skip_target_lines=(doc_type == "poc_brief"))
                    ref = reference_levels(emp)
                    payload["mentions"] = parsers.reconcile(ms, ref, default_level)
                    payload["reference"] = (None if ref is None else "formal JD / current assignment")
                    if doc_type == "poc_brief":
                        payload["target_stack"] = parsers.parse_target_stack(body, lex)
                        unmapped = parsers.unmapped_targets(body, lex)
                        if unmapped:                      # key only when needed: clean briefs stay byte-identical
                            payload["unmapped_targets"] = unmapped
                        payload["deadline"] = header.get("deadline", "")
            except Exception as exc:                      # a parse failure becomes a gate failure, not a crash
                payload["_parse_error"] = type(exc).__name__
                lg.log(STAGE, "ERROR", "parse_error", rel, type(exc).__name__)
            rid = "%s:%s" % (eid or Path(rel).stem, doc_type) if doc_type in (
                "resume", "week1_note", "poc_brief") else "%s:%s:%s" % (eid, doc_type, Path(rel).stem)
            ctx.add(Record(rid, eid, emp["case_id"] if emp else "UNKNOWN", doc_type,
                           header.get("event_time", ""), payload, ctx.prov(system, rel, sha, "lines 1-end")))

    md_docs("docs/resumes", "profiles")
    md_docs("docs/notes", "profiles")
    md_docs("docs/poc", "profiles")
    md_docs("docs/adhoc", "adhoc")

    # ---- schedule signals -----------------------------------------------------------------
    shift_txt, shift_sha = ctx.read("feeds/hrms_shift.csv", "schedule", "HRMS")
    leave_txt, leave_sha = ctx.read("feeds/hrms_leave.csv", "schedule", "HRMS")   # the flaky feed
    cal_txt, cal_sha = ctx.read("feeds/calendar.csv", "schedule", "SPRINT_CALENDAR")
    ev_txt, ev_sha = ctx.read("feeds/schedule_events.jsonl", "schedule", "HRMS_EVENTS")
    shift_rows, leave_rows, cal_rows = (_rows(shift_txt, "feeds/hrms_shift.csv"), _rows(leave_txt, "feeds/hrms_leave.csv"),
                                      _rows(cal_txt, "feeds/calendar.csv"))
    for e in employees:
        eid = e["employee_id"]
        sh = [r for r in shift_rows if r["employee_id"] == eid]
        payload = {"feed_present": bool(sh),
                   "shift": [{"shift_group": r["shift_group"], "from_date": r["from_date"]} for r in sh],
                   "leave": [{"start_date": r["start_date"], "end_date": r["end_date"],
                              "leave_type": r["leave_type"], "recorded_on": r["recorded_on"]}
                             for r in leave_rows if r["employee_id"] == eid],
                   "calendar": [{"event_type": r["event_type"], "start_date": r["start_date"],
                                 "end_date": r["end_date"], "load_level": r["load_level"],
                                 "recorded_on": r["recorded_on"]} for r in cal_rows if r["employee_id"] == eid]}
        ctx.add(Record(eid + ":schedule", eid, e["case_id"], "schedule", e["record_time"], payload,
                       ctx.prov("HRMS", "feeds/hrms_shift.csv", shift_sha, "roster for " + eid)))
    for i, line in enumerate(ev_txt.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            ev = {"event_id": "EVT-BAD-%d" % i, "_parse_error": "JSONDecodeError"}
        eid = ev.get("employee_id", "")
        ctx.add(Record("EVT:" + str(ev.get("event_id")), eid, emp_by_id.get(eid, {}).get("case_id", "UNKNOWN"),
                       "schedule_event", str(ev.get("received_at", ""))[:10], ev,
                       ctx.prov("HRMS_EVENTS", "feeds/schedule_events.jsonl", ev_sha, "line %d" % i)))

    # ---- outcome labels: separate store, never read by features --------------------------------
    lab_txt, _ = ctx.read("labels/outcomes.csv", "labels", "OUTCOMES")
    lab_rows = [{"employee_key": employee_key(r["employee_id"], cfg), "label_type": r["label_type"],
                 "value": r["value"], "event_time": r["event_time"]} for r in _rows(lab_txt, "labels/outcomes.csv")]
    lp = labels_path(cfg)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["employee_key", "label_type", "value", "event_time"], lineterminator="\n")
        w.writeheader()
        w.writerows(lab_rows)
    ctx.read("fairness/cohort.csv", "fairness", "SYNTHETIC")

    # ---- persist --------------------------------------------------------------------------
    ctx.records.sort(key=lambda r: r.record_id)
    write_jsonl(bronze / "records.jsonl", [to_dict(r) for r in ctx.records])
    write_jsonl(bronze / "manifest.jsonl", ctx.manifest)
    by_type: dict[str, int] = {}
    for r in ctx.records:
        by_type[r.doc_type] = by_type.get(r.doc_type, 0) + 1
        lg.audit(STAGE, "INGEST", r.record_id, sha256_obj(r.payload), "OK")
    summary = {"run_id": run_id, "files_ingested": len(ctx.manifest),
               "bytes_ingested": sum(m["size_bytes"] for m in ctx.manifest),
               "files_by_category": dict(sorted(ctx.files_by_category.items())),
               "records_total": len(ctx.records), "records_by_doc_type": dict(sorted(by_type.items())),
               "retries": ctx.retries, "manifest_sha256": sha256_obj(ctx.manifest),
               "labels_rows_routed_to_labels_store": len(lab_rows),
               "sample_sources": sorted({m["source_system"] for m in ctx.manifest})}
    run_dir = lg.run_dir
    write_json(run_dir / "01_ingest_summary.json", summary)
    lg.log(STAGE, "INFO", "stage_end", "", "records=%d files=%d retries=%d" % (
        len(ctx.records), len(ctx.manifest), len(ctx.retries)))
    return StageResult(STAGE, run_id, True, len(ctx.manifest), len(ctx.records), 0, 0,
                       ["01_ingest_summary.json", "audit.log"])
