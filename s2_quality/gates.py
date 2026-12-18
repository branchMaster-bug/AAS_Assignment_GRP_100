# === s2_quality --- Owner: C --- contract v1 ===
"""Stage 2: quality gates, quarantine routing and privacy scrubbing.

Rules (severity -> outcome):
  G00 BUNDLE_HELD          QUARANTINE  another record of the same employee failed its profile gate
  G01 SCHEMA_INVALID       QUARANTINE  JSON-schema / type / range / unknown reference
  G02 MANDATORY_MISSING    QUARANTINE  required field or required document absent
  G03 STALE_VERSION        QUARANTINE  JD / rubric version not the latest, or effective date > 12 months old
  G04 CONTRADICTORY_FIELDS QUARANTINE  e.g. promotion candidate joining in the future, STRENGTH scored 0
  G05 FEEDBACK_CONFLICT    WARN        one source says strength, another says gap, ratings differ by >= 2
  G06 MISSING_SCHEDULE_FEED WARN       no HRMS roster entry -> fallback 4 h/week, plan marked provisional
  G07 PII_DETECTED         WARN / MASK PII in a place where it is not expected (WARN) or expected (MASK)

Quarantined records never reach Silver. A quarantined profile holds all other records of that employee.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date

import yaml

from common.clock import add_months, parse_date
from common.config import ROOT
from common.contracts import (PASS, PASS_WITH_WARNING, QUARANTINE, GateResult, StageResult, to_dict)
from common.logging import get_logger
from common.stores import bronze_dir, quarantine_dir
from common.util import employee_key, pseudonymise, read_jsonl, sha256_obj, write_json
from s2_quality import pii, rbac, schemas
from s2_quality.silver import build_silver

STAGE = "s2_quality"
RULESET_VERSION = "gates-v1.0"

RULE_NAMES = {"G00": "BUNDLE_HELD", "G01": "SCHEMA_INVALID", "G02": "MANDATORY_MISSING",
              "G03": "STALE_VERSION", "G04": "CONTRADICTORY_FIELDS", "G05": "FEEDBACK_CONFLICT",
              "G06": "MISSING_SCHEDULE_FEED", "G07": "PII_DETECTED"}

REQUIRED_FIELDS = {"ONBOARDING": ["target_jd_id", "target_jd_version"],
                   "PROMOTION": ["current_jd_id", "current_jd_version", "target_jd_id", "target_jd_version"],
                   "STACK_SHIFT": ["current_jd_id", "current_jd_version"]}
REQUIRED_DOCS = {"ONBOARDING": ["resume", "interview"], "PROMOTION": ["appraisal"],
                 "STACK_SHIFT": ["poc_brief"]}
FEEDBACK_TYPES = ("interview", "appraisal", "feedback360", "project_history")
UNSTRUCTURED_TYPES = ("resume", "week1_note", "kt_document", "meeting_notes", "transcript", "poc_brief")
CATALOGUE_TYPES = ("catalogue_skills", "jd", "module", "rubric")


@dataclass
class Finding:
    rule: str          # G0x
    severity: str      # QUARANTINE | WARN | MASK | INFO
    detail: str
    action: str

    @property
    def name(self) -> str:
        return "%s_%s" % (self.rule, RULE_NAMES[self.rule])


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _is_date(s) -> bool:
    try:
        date.fromisoformat(str(s)[:10])
        return len(str(s)) >= 10
    except ValueError:
        return False


class Ctx:
    def __init__(self, cfg: dict, today: date, records: list[dict]):
        self.cfg, self.today = cfg, today
        self.stale_months = int(cfg["gates"]["stale_months"])
        self.conflict_diff = float(cfg["gates"]["conflict_min_diff"])
        self.jd_latest: dict = {}
        self.jd_eff: dict = {}
        self.skill_ids: set = set()
        self.employee_ids: set = {r["employee_id"] for r in records if r["doc_type"] == "profile"}
        for r in records:
            p = r["payload"]
            if r["doc_type"] == "jd":
                self.jd_latest[p["jd_id"]] = p.get("latest_version")
                self.jd_eff[(p["jd_id"], p["version"])] = p["effective_date"]
            elif r["doc_type"] == "catalogue_skills":
                self.skill_ids = {x["skill_id"] for x in p["rows"]}
        self.names = pii.load_name_lexicon(bronze_dir(cfg) / "raw" / "hr" / "people.csv")
        self.docs_by_emp: dict[str, set] = {}
        for r in records:
            if r["employee_id"]:
                self.docs_by_emp.setdefault(r["employee_id"], set()).add(r["doc_type"])

    def is_stale_date(self, eff: str) -> bool:
        return add_months(parse_date(eff), self.stale_months) < self.today


# ---------------------------------------------------------------------------------------------
def _q(rule: str, detail: str, action: str = "QUARANTINED") -> Finding:
    return Finding(rule, "QUARANTINE", detail, action)


def check_profile(rec: dict, ctx: Ctx) -> list[Finding]:
    p, out = rec["payload"], []
    for e in schemas.errors(schemas.PROFILE, p):
        out.append(_q("G01", e))
    track = p.get("track")
    for f in ["employee_id", "case_id", "track", "role_title", "joining_date"] + REQUIRED_FIELDS.get(track, []):
        if _blank(p.get(f)):
            out.append(_q("G02", "missing field " + f))
    present = ctx.docs_by_emp.get(rec["employee_id"], set())
    for dt in REQUIRED_DOCS.get(track, []):
        if dt not in present:
            out.append(_q("G02", "missing required document " + dt))
    for prefix in ("current", "target"):
        jid, ver = p.get(prefix + "_jd_id"), p.get(prefix + "_jd_version")
        if _blank(jid) or ver is None:
            continue
        latest = ctx.jd_latest.get(jid)
        if latest is None:
            out.append(_q("G01", "unknown %s JD %s" % (prefix, jid)))
        elif ver != latest:
            out.append(_q("G03", "%s JD %s version %s is not the latest (%s)" % (prefix, jid, ver, latest)))
        elif ctx.is_stale_date(ctx.jd_eff[(jid, ver)]):
            out.append(_q("G03", "%s JD %s v%s effective date older than %d months" % (prefix, jid, ver, ctx.stale_months)))
    jd = p.get("joining_date")
    if track in ("PROMOTION", "STACK_SHIFT") and _is_date(jd) and parse_date(jd) > ctx.today:
        out.append(_q("G04", "joining_date is in the future for an existing employee"))
    if track == "PROMOTION" and not _blank(p.get("target_jd_id")) and p.get("target_jd_id") == p.get("current_jd_id"):
        out.append(_q("G04", "target role equals current role"))
    return out


def check_feedback(rec: dict, ctx: Ctx) -> list[Finding]:
    out, seen = [], set()
    for r in rec["payload"].get("rows", []):
        n = r.get("row", "?")
        for e in schemas.errors(schemas.FEEDBACK_ROW, r):
            out.append(_q("G01", "row %s %s" % (n, e)))
        for f in ("skill_id", "source", "polarity"):
            if _blank(r.get(f)):
                out.append(_q("G02", "row %s missing %s" % (n, f)))
        if r.get("skill_id") and r["skill_id"] not in ctx.skill_ids:
            out.append(_q("G01", "row %s unknown skill" % n))
        rating = r.get("rating")
        if isinstance(rating, (int, float)):
            if r.get("polarity") == "STRENGTH" and rating <= 1:
                out.append(_q("G04", "row %s STRENGTH with rating %s" % (n, rating)))
            if r.get("polarity") == "GAP" and rating >= 4:
                out.append(_q("G04", "row %s GAP with rating %s" % (n, rating)))
    uniq = []
    for f in out:
        k = (f.rule, f.detail)
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq


def check_unstructured(rec: dict, ctx: Ctx) -> list[Finding]:
    p, out = rec["payload"], []
    if p.get("_parse_error"):
        out.append(_q("G01", "parser failed: " + p["_parse_error"]))
    header = p.get("header", {})
    for k in schemas.DOC_HEADER_KEYS:
        if _blank(header.get(k)):
            out.append(_q("G02", "missing header key " + k))
    if not _blank(header.get("event_time")) and not _is_date(header.get("event_time")):
        out.append(_q("G01", "header event_time is not a date"))
    if _blank(p.get("text")):
        out.append(_q("G02", "empty document body"))
    if rec["doc_type"] == "poc_brief":
        if not _is_date(p.get("deadline", "")):
            out.append(_q("G02", "PoC brief has no valid deadline"))
        if not p.get("target_stack"):
            out.append(_q("G02", "PoC brief has no target stack"))
        if p.get("unmapped_targets"):
            out.append(_q("G01", "PoC target skill not in the skill taxonomy: " + "; ".join(p["unmapped_targets"])))
    return out


def check_schedule(rec: dict, ctx: Ctx) -> list[Finding]:
    p, out = rec["payload"], []
    if not p.get("feed_present"):
        out.append(Finding("G06", "WARN", "no HRMS roster entry; capacity falls back to %s h/week" %
                           ctx.cfg["capacity"]["fallback_hours_per_week"], "FALLBACK_PROVISIONAL"))
    for l in p.get("leave", []):
        if not (_is_date(l.get("start_date")) and _is_date(l.get("end_date"))):
            out.append(_q("G01", "leave dates are not dates"))
        elif parse_date(l["end_date"]) < parse_date(l["start_date"]):
            out.append(_q("G04", "leave end before start"))
    for c in p.get("calendar", []):
        if _is_date(c.get("start_date")) and _is_date(c.get("end_date")) and \
                parse_date(c["end_date"]) < parse_date(c["start_date"]):
            out.append(_q("G04", "calendar window ends before it starts"))
    return out


def check_event(rec: dict, ctx: Ctx) -> list[Finding]:
    p, out = rec["payload"], []
    if p.get("_parse_error"):
        return [_q("G01", "event line is not valid JSON")]
    for e in schemas.errors(schemas.EVENT, p):
        out.append(_q("G01", e))
    if p.get("employee_id") not in ctx.employee_ids:
        out.append(_q("G01", "event refers to an unknown employee"))
    if _is_date(p.get("start")) and _is_date(p.get("end")) and parse_date(p["end"]) < parse_date(p["start"]):
        out.append(_q("G04", "event ends before it starts"))
    return out


def check_catalogue(rec: dict, ctx: Ctx) -> list[Finding]:
    p, dt, out = rec["payload"], rec["doc_type"], []
    if dt == "catalogue_skills":
        if not p.get("rows"):
            out.append(_q("G02", "empty skills taxonomy"))
    elif dt == "jd":
        for e in schemas.errors(schemas.JD, p):
            out.append(_q("G01", e))
        if p.get("is_latest") and _is_date(p.get("effective_date")) and ctx.is_stale_date(p["effective_date"]):
            out.append(_q("G03", "latest JD %s v%s effective date older than %d months" % (
                p.get("jd_id"), p.get("version"), ctx.stale_months)))
        if not p.get("is_latest"):
            out.append(Finding("G03", "INFO", "archived JD version kept for drift analysis only", "ARCHIVED"))
    elif dt == "module":
        for e in schemas.errors(schemas.MODULE, p):
            out.append(_q("G01", e))
        if p.get("rubric_version") != p.get("rubric_latest_version"):
            out.append(_q("G03", "rubric %s version %s is not the latest (%s)" % (
                p.get("rubric_template_id"), p.get("rubric_version"), p.get("rubric_latest_version"))))
        if _is_date(p.get("effective_date")) and ctx.is_stale_date(p["effective_date"]):
            out.append(_q("G03", "module effective date older than %d months" % ctx.stale_months))
    elif dt == "rubric":
        for e in schemas.errors(schemas.RUBRIC, p):
            out.append(_q("G01", e))
        if p.get("version") != p.get("latest_version"):
            out.append(_q("G03", "rubric template is not the latest version"))
    return out


# ---------------------------------------------------------------------------------------------
def conflict_findings(records: list[dict], status: dict, ctx: Ctx) -> dict[str, list[Finding]]:
    """G05: per employee and skill, latest rating per source; polarity differs and |diff| >= 2."""
    by_emp: dict[str, dict[str, dict[str, tuple]]] = {}
    for r in records:
        if r["doc_type"] not in FEEDBACK_TYPES or status.get(r["record_id"]) == QUARANTINE:
            continue
        for row in r["payload"].get("rows", []):
            if not _is_date(row.get("event_time")) or parse_date(row["event_time"]) > ctx.today:
                continue                        # point in time: future rows are not evidence yet
            if not isinstance(row.get("rating"), (int, float)):
                continue
            slot = by_emp.setdefault(r["employee_id"], {}).setdefault(row["skill_id"], {})
            cur = slot.get(row["source"])
            if cur is None or row["event_time"] >= cur[3]:
                slot[row["source"]] = (row["rating"], row["polarity"], r["record_id"], row["event_time"])
    out: dict[str, list[Finding]] = {}
    for eid, skills in sorted(by_emp.items()):
        for sk, srcs in sorted(skills.items()):
            items = sorted(srcs.items())
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    (sa, (ra, pa, rida, _)), (sb, (rb, pb, ridb, _)) = items[i], items[j]
                    if pa != pb and abs(ra - rb) >= ctx.conflict_diff:
                        det = "%s: %s=%s(%s) vs %s=%s(%s)" % (sk, sa, ra, pa, sb, rb, pb)
                        for rid in {rida, ridb}:
                            out.setdefault(rid, []).append(Finding("G05", "WARN", det, "HUMAN_REVIEW"))
    return out


def catalogue_graph_findings(records: list[dict], status: dict) -> dict[str, list[Finding]]:
    """G04 for modules whose prerequisites are missing, quarantined or form a cycle (iterated to a fixpoint)."""
    mods = {r["payload"]["module_id"]: r for r in records
            if r["doc_type"] == "module" and status.get(r["record_id"]) != QUARANTINE}
    out: dict[str, list[Finding]] = {}
    changed = True
    while changed:
        changed = False
        for mid, r in sorted(mods.items()):
            missing = [p for p in r["payload"].get("prereqs", []) if p not in mods]
            if missing:
                out.setdefault(r["record_id"], []).append(_q("G04", "prerequisite unavailable: " + ",".join(missing)))
                del mods[mid]
                changed = True
                break
    state: dict[str, int] = {}

    def dfs(m, stack):
        state[m] = 1
        for p in mods[m]["payload"].get("prereqs", []):
            if p not in mods:
                continue
            if state.get(p) == 1:
                return stack + [m, p]
            if state.get(p) is None:
                cyc = dfs(p, stack + [m])
                if cyc:
                    return cyc
        state[m] = 2
        return None
    for mid in sorted(mods):
        if state.get(mid) is None:
            cyc = dfs(mid, [])
            if cyc:
                for m in set(cyc):
                    out.setdefault(mods[m]["record_id"], []).append(_q("G04", "prerequisite cycle"))
    return out


def decide(findings: list[Finding]) -> str:
    if any(f.severity == "QUARANTINE" for f in findings):
        return QUARANTINE
    if any(f.severity == "WARN" for f in findings):
        return PASS_WITH_WARNING
    return PASS


def run_gates(run_id: str, cfg: dict) -> StageResult:
    lg = get_logger(run_id)
    lg.log(STAGE, "INFO", "stage_start", "", "gates begin (ruleset %s)" % RULESET_VERSION)
    bz = bronze_dir(cfg)
    records = read_jsonl(bz / "records.jsonl")
    ctx = Ctx(cfg, lg.clock.today(), records)
    findings: dict[str, list[Finding]] = {}
    masked_payloads: dict[str, dict] = {}
    masked_fields: dict[str, list[str]] = {}

    for r in records:
        rid, dt = r["record_id"], r["doc_type"]
        if dt == "profile":
            f = check_profile(r, ctx)
        elif dt in FEEDBACK_TYPES:
            f = check_feedback(r, ctx)
        elif dt in UNSTRUCTURED_TYPES:
            f = check_unstructured(r, ctx)
        elif dt == "schedule":
            f = check_schedule(r, ctx)
        elif dt == "schedule_event":
            f = check_event(r, ctx)
        elif dt in CATALOGUE_TYPES:
            f = check_catalogue(r, ctx)
        else:                                   # a typo in a document header must not pass silently
            f = [_q("G01", "unknown doc_type '%s'" % dt)]
        masked, fields, unexpected = pii.mask_payload(r["payload"], dt, ctx.names)
        masked_payloads[rid], masked_fields[rid] = masked, fields
        bad_tokens = {}
        for path, tok in unexpected:
            bad_tokens.setdefault(tok, []).append(path)
        for tok, paths in sorted(bad_tokens.items()):
            f.append(Finding("G07", "WARN", "%s found outside expected fields (%d place(s): %s)" % (
                tok, len(paths), ",".join(sorted(set(paths))[:3])), "MASKED"))
        ok_tokens: dict[str, int] = {}
        for fld in fields:
            tok = fld.rsplit(":", 1)[1]
            if tok not in bad_tokens:
                ok_tokens[tok] = ok_tokens.get(tok, 0) + 1
        for tok, n in sorted(ok_tokens.items()):
            f.append(Finding("G07", "MASK", "%s masked in %d expected field(s)" % (tok, n), "MASKED"))
        findings[rid] = f

    status = {rid: decide(f) for rid, f in findings.items()}
    for rid, extra in catalogue_graph_findings(records, status).items():
        findings[rid].extend(extra)
    status = {rid: decide(f) for rid, f in findings.items()}
    for rid, extra in conflict_findings(records, status, ctx).items():
        findings[rid].extend(extra)
    status = {rid: decide(f) for rid, f in findings.items()}
    # A quarantined required document (e.g. the appraisal for PROMOTION) would leave a plan built on partial
    # evidence, so the profile is held. A quarantined schedule record falls back to provisional capacity.
    bad_docs: dict[str, set] = {}
    for r in records:
        if r["employee_id"] and r["doc_type"] != "profile" and status[r["record_id"]] == QUARANTINE:
            bad_docs.setdefault(r["employee_id"], set()).add(r["doc_type"])
    for r in records:
        if r["doc_type"] != "profile":
            continue
        bad = bad_docs.get(r["employee_id"], set())
        for dt in sorted(bad & set(REQUIRED_DOCS.get(r["payload"].get("track"), []))):
            findings[r["record_id"]].append(_q("G00", "required document %s quarantined; employee bundle held" % dt, "HELD"))
        if "schedule" in bad:
            findings[r["record_id"]].append(Finding("G06", "WARN", "schedule record quarantined; capacity falls back to %s h/week"
                                                    % ctx.cfg["capacity"]["fallback_hours_per_week"], "FALLBACK_PROVISIONAL"))
    status = {rid: decide(f) for rid, f in findings.items()}
    held = {r["employee_id"] for r in records if r["doc_type"] == "profile" and status[r["record_id"]] == QUARANTINE}
    for r in records:
        if r["employee_id"] in held and r["doc_type"] != "profile" and status[r["record_id"]] != QUARANTINE:
            findings[r["record_id"]].append(_q("G00", "profile record quarantined; employee bundle held", "HELD"))
    status = {rid: decide(f) for rid, f in findings.items()}

    # ---- outputs -----------------------------------------------------------------------
    run_dir = lg.run_dir
    results: list[GateResult] = []
    gate_rows, report_rows = [], []
    case_of = {r["record_id"]: r["case_id"] for r in records}
    type_of = {r["record_id"]: r["doc_type"] for r in records}
    for rid in sorted(findings):
        fl = findings[rid]
        failed = sorted({f.name for f in fl if f.severity == "QUARANTINE"})
        warned = sorted({f.name for f in fl if f.severity == "WARN"})
        gr = GateResult(rid, status[rid], failed, masked_fields[rid], warned)
        results.append(gr)
        gate_rows.append({"record_id": rid, "case_id": case_of[rid], "doc_type": type_of[rid],
                          "status": gr.status, "rules_failed": ";".join(failed), "rules_warned": ";".join(warned),
                          "masked_fields": ";".join(masked_fields[rid])})
        seen = set()
        for f in sorted(fl, key=lambda x: (x.rule, x.severity, x.detail)):
            key = (f.name, f.severity, f.detail)
            if key in seen:
                continue
            seen.add(key)
            report_rows.append({"record_id": rid, "case_id": case_of[rid], "doc_type": type_of[rid], "rule": f.name,
                                "severity": f.severity, "action": f.action, "detail": f.detail})
        lg.audit(STAGE, "GATE", rid, sha256_obj(masked_payloads[rid]), gr.status)
        lvl = "WARN" if gr.status != PASS else "INFO"
        lg.log(STAGE, lvl if gr.status != QUARANTINE else "ERROR", "gate_" + gr.status.lower(), rid,
               ",".join(failed or warned))

    def write_csv(name, rows, header):
        with open(run_dir / name, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=header, lineterminator="\n")
            w.writeheader()
            w.writerows([{k: (pseudonymise(v, cfg) if isinstance(v, str) else v) for k, v in row.items()} for row in rows])

    write_csv("02_gate_results.csv", gate_rows, ["record_id", "case_id", "doc_type", "status", "rules_failed",
                                                 "rules_warned", "masked_fields"])
    report_rows.sort(key=lambda r: (r["case_id"], r["record_id"], r["rule"], r["detail"]))
    write_csv("02_quarantine_report.csv", report_rows, ["record_id", "case_id", "doc_type", "rule", "severity",
                                                        "action", "detail"])
    rb = rbac.matrix_rows()
    write_csv("02_rbac_matrix.csv", rb, list(rb[0].keys()))
    dp = yaml.safe_load((ROOT / "s2_quality" / "dpdp_controls.yaml").read_text(encoding="utf-8"))["controls"]
    write_csv("02_dpdp_controls.csv", dp, ["principle", "act_reference", "control", "where", "evidence", "enforcement"])

    qd = quarantine_dir(cfg)
    qd.mkdir(parents=True, exist_ok=True)
    n_q = 0
    for r in records:
        if status[r["record_id"]] == QUARANTINE:
            n_q += 1
            # Raw employee IDs never appear outside Bronze and the OLTP identity map: the file name and every
            # string inside the quarantine record carry the salted key instead (DPDP data minimisation).
            safe = pseudonymise(r["record_id"], cfg).replace(":", "__").replace("@", "_at_")
            body = {
                "quarantined_on": lg.clock.today().isoformat(),
                "record_id": r["record_id"], "case_id": r["case_id"], "doc_type": r["doc_type"],
                "reasons": sorted({f.name + ": " + f.detail for f in findings[r["record_id"]]
                                   if f.severity == "QUARANTINE"}),
                "payload_masked": masked_payloads[r["record_id"]]}
            write_json(qd / (safe + ".json"), json.loads(pseudonymise(json.dumps(body, default=str), cfg)))

    passing = []
    for r in records:
        if status[r["record_id"]] != QUARANTINE:
            rr = dict(r)
            rr["payload"] = masked_payloads[r["record_id"]]
            passing.append(rr)
    counts = build_silver(cfg, passing)
    summary = {"ruleset_version": RULESET_VERSION, "records": len(records),
               "pass": sum(1 for s in status.values() if s == PASS),
               "pass_with_warning": sum(1 for s in status.values() if s == PASS_WITH_WARNING),
               "quarantine": n_q, "silver_rows": counts}
    write_json(run_dir / "02_gate_summary.json", summary)
    lg.log(STAGE, "INFO", "stage_end", "", "records=%d quarantined=%d" % (len(records), n_q))
    return StageResult(STAGE, run_id, True, len(records), len(passing), n_q, 0,
                       ["02_gate_results.csv", "02_quarantine_report.csv", "02_rbac_matrix.csv",
                        "02_dpdp_controls.csv", "02_gate_summary.json"])
