"""Regression tests for the issues listed in REVIEW_FINDINGS.md (one test per finding id)."""
from pathlib import Path

import pandas as pd

from orchestrate.run_pipeline import run_batch
from tests.conftest import copy_data, make_cfg


def _run_with(tmp_path: Path, rel: str, edit, with_events: bool = True) -> dict:
    """Batch run on a private copy of the data where `rel` was rewritten by `edit(text) -> text`."""
    data = copy_data(tmp_path / "data")
    p = data / rel
    p.write_text(edit(p.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    r = run_batch(make_cfg(tmp_path, paths={"data": str(data)}), with_events=with_events)
    return r


def _summary(run_dir) -> pd.DataFrame:
    return pd.read_csv(run_dir / "04_plan_summary.csv", dtype=str, keep_default_na=False)


def test_a1_any_quarantined_employee_is_listed_without_a_plan(tmp_path):
    r = _run_with(tmp_path, "hr/employees.csv", lambda t: t.replace("JD-LDE-03,2,2026-12-15", "JD-LDE-03,,2026-12-15"))
    assert r["status"] == "COMPLETED"
    s = _summary(r["run_dir"]).set_index("case_id")
    assert s.loc["CASE-2", "approval"] == "NO_PLAN_QUARANTINED"
    assert s.loc["CASE-4", "approval"] == "NO_PLAN_QUARANTINED"
    assert s.loc["CASE-1", "approval"] == "PENDING_HUMAN_REVIEW"


def test_a6_excel_bom_csv_is_read_and_a_missing_column_is_named(tmp_path):
    data = copy_data(tmp_path / "data")
    p = data / "hr" / "employees.csv"
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())                    # Excel "CSV UTF-8"
    r = run_batch(make_cfg(tmp_path / "bom", paths={"data": str(data)}))
    assert r["status"] == "COMPLETED"
    assert set(_summary(r["run_dir"])["approval"]) == {"PENDING_HUMAN_REVIEW", "NO_PLAN_QUARANTINED"}
    bad = _run_with(tmp_path / "col", "feeds/hrms_leave.csv", lambda t: t.replace("leave_type", "type", 1))
    assert bad["status"] == "FAILED" and bad["failed_stage"] == "ingest"
    assert "feeds/hrms_leave.csv is missing column(s): leave_type" in bad["error"]


def test_b12_unknown_doc_type_is_quarantined(tmp_path):
    r = _run_with(tmp_path, "docs/notes/EMP-001_week1_note.md",
                  lambda t: t.replace("doc_type: week1_note", "doc_type: week-1 note"))
    q = pd.read_csv(r["run_dir"] / "02_quarantine_report.csv", dtype=str, keep_default_na=False)
    row = q[q["doc_type"] == "week-1 note"]
    assert list(row[row["severity"] == "QUARANTINE"]["rule"]) == ["G01_SCHEMA_INVALID"]
    assert "unknown doc_type" in row["detail"].iloc[0]


def test_a7_failed_stage_is_named_correctly_without_events(tmp_path):
    cfg = make_cfg(tmp_path, chaos={"fail_stage": "evidence", "mode": "hard", "times": 1})
    r = run_batch(cfg, with_events=False)
    assert r["status"] == "FAILED" and r["failed_stage"] == "evidence"


def test_b1_known_high_load_window_slows_the_first_plan(batch):
    from datetime import date
    from common import oltp
    from s3_features.transforms import Inputs, capacity_model
    cfg = batch["cfg"]
    cap = capacity_model(Inputs("k", "PROMOTION", calendar=[
        {"event_type": "RELEASE", "start_date": "2027-01-18", "end_date": "2027-01-29", "load_level": "HIGH"}]), cfg)
    assert cap.minutes_on(date(2027, 1, 15)) == 72 and cap.minutes_on(date(2027, 1, 18)) == 36   # 6 h vs 3 h/week
    con = oltp.connect(cfg)
    pid = [p for p in oltp.plan_ids(con) if oltp.load_plan(con, p, 1).case_id == "CASE-2"][0]
    v1 = oltp.load_plan(con, pid, 1)
    con.close()
    mod010 = {i.module_id: i for i in v1.items}["MOD-010"]
    assert mod010.end == date(2027, 1, 29)            # 6 h module stretched by the known release window and leave
    assert any(w.startswith("High-load window RELEASE") for w in v1.warnings)


def test_b2_quarantined_required_document_holds_the_plan(tmp_path):
    r = _run_with(tmp_path, "hr/appraisals.csv",
                  lambda t: t.replace("EMP-002,APPRAISAL,SKILL-001,4,", "EMP-002,APPRAISAL,SKILL-001,44,"))
    assert r["status"] == "COMPLETED"
    s = _summary(r["run_dir"]).set_index("case_id")
    assert s.loc["CASE-2", "approval"] == "NO_PLAN_QUARANTINED"          # no plan built on partial evidence
    q = pd.read_csv(r["run_dir"] / "02_quarantine_report.csv", dtype=str, keep_default_na=False)
    assert q["detail"].str.contains("required document appraisal quarantined").any()


def test_b2_quarantined_schedule_falls_back_with_the_true_reason(tmp_path):
    r = _run_with(tmp_path, "feeds/hrms_leave.csv",
                  lambda t: t + "EMP-002,2027-02-10,2027-02-01,APPROVED_LEAVE,2026-12-21\n")
    g = pd.read_csv(r["run_dir"] / "02_gate_results.csv", dtype=str, keep_default_na=False).set_index("record_id")
    prof = [i for i in g.index if i.endswith(":profile") and g.loc[i, "case_id"] == "CASE-2"][0]
    assert g.loc[prof, "status"] == "PASS_WITH_WARNING" and "G06" in g.loc[prof, "rules_warned"]
    plan = (r["run_dir"] / "04_plan_CASE-2.md").read_text(encoding="utf-8")
    assert "no usable HRMS schedule data" in plan and "schedule feed missing" not in plan


def test_b4_conflicts_are_shown_to_the_plan_reviewer(batch):
    p1 = (batch["run_dir"] / "04_plan_CASE-1.md").read_text(encoding="utf-8")
    p2 = (batch["run_dir"] / "04_plan_CASE-2.md").read_text(encoding="utf-8")
    assert "Expectation conflict on SKILL-020 (Apache Spark)" in p1 and "level 4, the JD requires 2" in p1
    assert "Feedback conflict on SKILL-011 (Stakeholder Communication): 360=1 (GAP) vs APPRAISAL=4 (STRENGTH)" in p2
    p3 = (batch["run_dir"] / "04_plan_CASE-3.md").read_text(encoding="utf-8")
    assert "conflict" not in p3                     # no false alarms where sources agree


def test_e12_poc_deadline_shift_moves_the_deadline_and_reassesses_risk(batch):
    import json
    from common import oltp
    j = json.loads((batch["run_dir"] / "05_event_EVT-004.json").read_text(encoding="utf-8"))
    assert j["status"] == "APPLIED" and j["modules_changed"] == 0 and j["deadline"] == "2027-03-12"
    con = oltp.connect(batch["cfg"])
    pid = [p for p in oltp.plan_ids(con) if oltp.load_plan(con, p, 1).case_id == "CASE-3"][0]
    v2, v3 = oltp.load_plan(con, pid, 2), oltp.load_plan(con, pid, 3)
    con.close()
    assert v2.deadline == "2027-02-26" and v2.deadline_risk                    # history kept
    assert v3.deadline == "2027-03-12" and not v3.deadline_risk
    assert [(i.start, i.end) for i in v3.items] == [(i.start, i.end) for i in v2.items]
    assert "Deadline moved from 2027-02-26 to 2027-03-12 by EVT-004." in v3.warnings


def test_e16_role_views_hide_what_rbac_denies(fresh):
    import pytest
    from common.contracts import StageError
    from orchestrate.run_pipeline import run_view
    cfg, rid, d = fresh["cfg"], fresh["run_id"], fresh["run_dir"]
    run_view(cfg, "EMP-002", "sme_assessor", rid)
    run_view(cfg, "EMP-002", "manager", rid)
    sme = (d / "08_view_CASE-2_sme_assessor.md").read_text(encoding="utf-8")
    mgr = (d / "08_view_CASE-2_manager.md").read_text(encoding="utf-8")
    assert "MOD-010" in sme and "## Rubrics" in sme                       # plan and rubric are allowed
    assert "Feedback conflict" not in sme and "Study capacity" not in sme   # appraisal ratings, availability denied
    assert "warning(s) hidden for this role" in sme
    assert "Feedback conflict" in mgr and "Study capacity" in mgr
    with pytest.raises(StageError):
        run_view(cfg, "EMP-002", "nobody", rid)


def test_b3_reviewer_sign_off_and_rubric_assessment_are_recorded_per_version(fresh):
    import json
    import pytest
    from common.contracts import StageError
    from orchestrate.run_pipeline import run_review
    from s5_schedule.listener import on_schedule_event
    from common.contracts import ScheduleEvent
    from datetime import date
    cfg, rid, d = fresh["cfg"], fresh["run_id"], fresh["run_dir"]
    r = run_review(cfg, "EMP-002", "manager", decision="SIGNED_OFF", run_id=rid)
    assert r["version"] == 2 and r["decision"] == "SIGNED_OFF"
    a = run_review(cfg, "EMP-002", "ld_partner", module="MOD-010", scores="4,4,3,5", run_id=rid)
    assert a["decision"] == "MEETS_PASS_RULE"
    with pytest.raises(StageError):                    # only the module's designated reviewer may assess it
        run_review(cfg, "EMP-002", "sme_assessor", module="MOD-010", scores="4,4,4,4", run_id=rid)
    with pytest.raises(StageError):                    # the system's vocabulary never says "approved"
        run_review(cfg, "EMP-002", "manager", decision="APPROVED", run_id=rid)
    on_schedule_event(ScheduleEvent("EVT-LATE", "EMP-002", "TRAVEL", date(2027, 2, 15), date(2027, 2, 19), 0.0,
                                    "2027-02-10T10:00:00+05:30"), rid, cfg)
    rows = json.loads((d / "09_reviews_CASE-2.json").read_text(encoding="utf-8"))["reviews"]
    assert {x["version"] for x in rows} == {2}         # the new v3 from the event is not signed off yet


def test_a8_pass_rule_needs_one_score_per_criterion():
    import pytest
    from common.config import load_config
    from common.contracts import StageError
    from s4_plan.rubric import evaluate
    cfg = load_config()
    with pytest.raises(StageError):
        evaluate([5], cfg, n_criteria=4)
    assert evaluate([4, 4, 3, 5], cfg, n_criteria=4)["meets_pass_rule"]


def test_b5_ondemand_picks_up_new_input_keeps_events_and_history(tmp_path):
    from datetime import date
    from common import oltp
    from orchestrate.run_pipeline import run_ondemand
    data = copy_data(tmp_path / "data")
    cfg = make_cfg(tmp_path, paths={"data": str(data)})
    r = run_batch(cfg)                                           # CASE-1: v1, v2 (leave EVT-001), v3 (travel EVT-005)
    frozen = sorted(p.name for p in r["run_dir"].iterdir())
    same = run_ondemand(cfg, "EMP-001")
    assert same["version"] == 3 and not same["changed"]          # nothing new: no new version
    p = data / "hr" / "interview_feedback.csv"                   # new interview evidence lands for EMP-001
    p.write_text(p.read_text().replace("EMP-001,INTERVIEW,SKILL-003,1,GAP,", "EMP-001,INTERVIEW,SKILL-003,3,STRENGTH,"))
    out = run_ondemand(cfg, "EMP-001")
    assert out["changed"] and out["version"] == 4 and out["run_id"].endswith("-ONDEMAND")
    con = oltp.connect(cfg)
    v4 = oltp.load_plan(con, out["plan_id"], 4)
    con.close()
    assert "MOD-002" not in {i.module_id for i in v4.items}      # the closed gap is no longer planned
    leave = {date(2027, 1, 18) + __import__("datetime").timedelta(days=k) for k in range(5)}
    assert not any(i.end in leave or i.start in leave for i in v4.items)   # applied leave EVT-001 still respected
    assert sorted(p.name for p in r["run_dir"].iterdir()) == frozen         # the batch run folder is untouched


def test_a2_rollback_releases_later_events_so_leave_can_be_reapplied(fresh):
    from datetime import date, timedelta
    from common import oltp
    from s5_schedule.listener import on_schedule_event, rollback
    cfg, rid = fresh["cfg"], fresh["run_id"]
    res = rollback("EMP-001", 1, rid, cfg, "reviewer asked for the original dates")
    con = oltp.connect(cfg)
    v4 = oltp.load_plan(con, res["plan_id"], 4)
    con.close()
    assert any("EVT-001, EVT-005 are no longer reflected" in w for w in v4.warnings)
    again = on_schedule_event("EVT-001", rid, cfg)
    assert again["status"] == "APPLIED" and again["to_version"] == 5
    con = oltp.connect(cfg)
    v5 = oltp.load_plan(con, res["plan_id"], 5)
    con.close()
    leave = {date(2027, 1, 18) + timedelta(days=k) for k in range(5)}
    assert {i.module_id: i for i in v5.items}["MOD-009"].end == date(2027, 1, 27)
    assert not any(i.start in leave for i in v5.items)


def test_a3_label_leak_is_measured_by_scanning_the_feature_code(tmp_path, batch):
    import json
    from s3_features.store import label_references
    assert label_references() == []                                     # the shipped feature code never reaches labels
    (tmp_path / "bad.py").write_text("x = open_labels('planner')\ny = open_labels(\"features\")\n", encoding="utf-8")
    assert label_references(tmp_path) == ["bad.py:1"]                    # the guard probe on line 2 is allowed
    rep = json.loads((batch["run_dir"] / "03_leakage_check.json").read_text(encoding="utf-8"))
    assert rep["feature_code_label_references"] == [] and rep["labels_store_read_by_features"] is False


def test_a4_auditability_checks_every_plan_version(fresh):
    import json
    from orchestrate.metrics import compute_metrics
    cfg, run_dir = fresh["cfg"], fresh["run_dir"]
    assert compute_metrics(fresh["run_id"], cfg, run_dir, {})["auditability"] == 1.0
    log = run_dir / "audit.log"
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    # drop the audit entry of one later version (v2 of some plan): v1 of the same plan is still audited
    drop = next(i for i, a in enumerate(lines) if a["action"] == "PLAN_VERSION_CREATED")
    log.write_text("".join(json.dumps(a) + "\n" for i, a in enumerate(lines) if i != drop), encoding="utf-8")
    assert compute_metrics(fresh["run_id"], cfg, run_dir, {})["auditability"] < 1.0


def test_a5_failed_fairness_check_stops_before_plans(tmp_path):
    r = run_batch(make_cfg(tmp_path, fairness={"parity_max_gap": -1}))
    assert r["status"] == "FAILED" and r["failed_stage"] == "features"
    assert "fairness check failed" in r["error"]
    assert (r["run_dir"] / "03_fairness_check.json").exists()             # the evidence is still written
    assert not list(r["run_dir"].glob("04_*"))


def test_b7_past_modules_read_as_planned_complete_not_done(fresh):
    from common import oltp
    from s4_plan.planner import plan_markdown
    cfg = fresh["cfg"]
    con = oltp.connect(cfg)
    pid = oltp.plan_id_for(con, "EMP-003")
    plan = oltp.load_plan(con, pid)                       # v3: EVT-004 arrives after the first modules ended
    con.close()
    md = plan_markdown(plan, "k")
    assert "| Status |" in md
    if any(i.status == "DONE" for i in plan.items):
        assert "planned complete" in md and "no LMS completion feed" in md


def test_b8_cancelled_leave_frees_days_and_backdated_events_are_flagged(tmp_path):
    from datetime import date
    from common import oltp
    from common.contracts import ScheduleEvent
    from s5_schedule.listener import on_schedule_event
    ok = _run_with(tmp_path / "a", "feeds/hrms_leave.csv", lambda t: t, with_events=False)
    cx = _run_with(tmp_path / "b", "feeds/hrms_leave.csv", lambda t: t.replace("APPROVED_LEAVE", "CANCELLED"),
                   with_events=False)
    a = _summary(ok["run_dir"]).set_index("case_id").loc["CASE-2"]
    b = _summary(cx["run_dir"]).set_index("case_id").loc["CASE-2"]
    assert b["last_checkpoint"] < a["last_checkpoint"]               # the cancelled leave no longer blocks two days
    cfg = make_cfg(tmp_path / "a")
    ev = ScheduleEvent("EVT-LATE", "EMP-001", "LEAVE", date(2027, 1, 11), date(2027, 1, 12), 0.0,
                       "2027-01-14T09:00:00+05:30")
    res = on_schedule_event(ev, ok["run_id"], cfg)                  # sick days inside a module already in progress
    assert res["status"] == "APPLIED" and res["modules_changed"] > 0  # the lost days are no longer counted as study
    con = oltp.connect(cfg)
    plan = oltp.load_plan(con, res["plan_id"])
    con.close()
    assert any("EVT-LATE starts 2027-01-11 but was received 2027-01-14 (backdated)" in w for w in plan.warnings)


def test_b11_slip_drift_ignores_leave_and_flags_recurring_slips(fresh):
    from datetime import date
    from common.contracts import ScheduleEvent
    from orchestrate.drift import slip_drift
    from s5_schedule.listener import on_schedule_event
    cfg, rid = fresh["cfg"], fresh["run_id"]
    rows = {r["case_id"]: r for r in slip_drift(cfg)}
    assert rows["CASE-1"]["leave_events_excluded"] == ["EVT-001"] and rows["CASE-1"]["slipping_events"] == ["EVT-005"]
    assert not rows["CASE-1"]["flag"]                                     # leave + one trip: not recurring
    assert not rows["CASE-2"]["flag"]                                     # a single release crunch is expected
    second = ScheduleEvent("EVT-T2", "EMP-002", "RELEASE_CRUNCH", date(2027, 2, 1), date(2027, 2, 12), 1.5,
                           "2027-01-28T09:00:00+05:30")
    assert on_schedule_event(second, rid, cfg)["status"] == "APPLIED"
    rows = {r["case_id"]: r for r in slip_drift(cfg)}
    assert rows["CASE-2"]["slipping_events"] == ["EVT-002", "EVT-T2"] and rows["CASE-2"]["flag"]


def test_b13_parser_needs_a_nearby_cue_and_skips_negations():
    import csv
    from s1_ingest import parsers
    skills = list(csv.DictReader(open("data/synthetic/catalogue/skills.csv", encoding="utf-8")))
    lex = parsers.SkillLexicon(skills)
    sid = lambda name: lex.by_text(name)                                       # noqa: E731
    lv = lambda text, name: {m["skill_id"]: m["level"] for m in parsers.extract_mentions(text, lex)}.get(sid(name))  # noqa: E731
    assert lv("My team lead wants me to pick up Kubernetes over the next quarter.", "Kubernetes") is None
    assert lv("I led nothing yet; just learning Python basics.", "Python") is None
    assert lv("Some of the SQL jobs fail every night.", "SQL") is None
    assert lv("The committee compared Rohan on Team Leadership and Strategic Thinking against the Lead Data Engineer bar.", "Team Leadership") is None
    assert lv("I am proficient in Python.", "Python") == 3                     # real cues still work
    assert lv("Basic SQL only.", "SQL") == 1


def test_b14_pii_masking_short_names_case_and_aadhaar_prefix():
    from s2_quality.pii import mask_text
    names = sorted(["Raj Kumar", "Raj", "Mark Dsouza", "Mark"], key=lambda n: (-len(n), n))
    out, c = mask_text("Raj asked me to mark the RAJ KUMAR ticket done; Mark agreed.", names)
    assert out == "[NAME] asked me to mark the [NAME] ticket done; [NAME] agreed." and c["NAME"] == 3
    out, c = mask_text("Aadhaar 2345 6789 0123, order id 1234 5678 9012", [])
    assert out == "Aadhaar [AADHAAR], order id 1234 5678 9012" and c == {"AADHAAR": 1}


def test_e18_client_travel_event_reduces_study_time(batch):
    import json
    j = json.loads((batch["run_dir"] / "05_event_EVT-005.json").read_text(encoding="utf-8"))
    assert j["kind"] == "TRAVEL" and j["status"] == "APPLIED" and j["from_version"] == 2 and j["to_version"] == 3
    assert j["modules_changed"] > 0 and all(r["new_end"] >= r["old_end"] for r in j["changes"])


def test_c10_every_audit_line_states_its_purpose(batch):
    import json
    lines = [json.loads(x) for x in (batch["run_dir"] / "audit.log").read_text(encoding="utf-8").splitlines() if x]
    assert lines and all(a["purpose"] for a in lines)
    assert {a["purpose"] for a in lines if a["stage"] == "s5_schedule"} == {"ld_schedule_recalculation"}


def test_d1_target_label_maps_to_its_most_specific_skill():
    import csv
    from s1_ingest import parsers
    lex = parsers.SkillLexicon(list(csv.DictReader(open("data/synthetic/catalogue/skills.csv", encoding="utf-8"))))
    assert lex.by_text("Terraform on Azure") == "SKILL-022"                    # IaC, not Azure Cloud Services
    assert lex.by_text("Azure Cloud Services") == "SKILL-021"
    body = "- Semantic Kernel: required level 2, importance 2\n- Observability: required level 3, importance 2"
    assert [t["skill_id"] for t in parsers.parse_target_stack(body, lex)] == ["SKILL-023"]
    assert parsers.unmapped_targets(body, lex) == ["Semantic Kernel"]


def test_d2_poc_target_outside_the_taxonomy_quarantines_the_brief(tmp_path):
    r = _run_with(tmp_path, "docs/poc/EMP-003_poc_brief.md",
                  lambda t: t.replace("- Security Basics:", "- Semantic Kernel: required level 2, importance 2\n- Security Basics:"))
    assert r["status"] == "COMPLETED"
    s = _summary(r["run_dir"]).set_index("case_id")
    assert s.loc["CASE-3", "approval"] == "NO_PLAN_QUARANTINED"          # no PoC plan that silently skips a target
    assert s.loc["CASE-1", "approval"] == "PENDING_HUMAN_REVIEW"
    q = pd.read_csv(r["run_dir"] / "02_quarantine_report.csv", dtype=str, keep_default_na=False)
    assert q["detail"].str.contains("not in the skill taxonomy: Semantic Kernel").any()
