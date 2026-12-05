"""Stage 2: every gate rule fires where designed, and only there."""
import json

import pandas as pd

from common.stores import read_table
from s2_quality.pii import mask_text


def _ek(cfg, emp_id):
    from common.util import employee_key
    return employee_key(emp_id, cfg)


def _gates(run_dir):
    return pd.read_csv(run_dir / "02_gate_results.csv", dtype=str, keep_default_na=False)


def _rules(run_dir):
    q = pd.read_csv(run_dir / "02_quarantine_report.csv", dtype=str, keep_default_na=False)
    return q


def test_case4_quarantined_by_at_least_three_distinct_rules(batch):
    q = _rules(batch["run_dir"])
    c4 = q[(q["case_id"] == "CASE-4") & (q["action"] == "QUARANTINED")]
    assert len(set(c4["rule"])) >= 3
    assert {"G01_SCHEMA_INVALID", "G02_MANDATORY_MISSING", "G04_CONTRADICTORY_FIELDS"} <= set(c4["rule"])


def test_case4_never_reaches_silver_or_plans(batch):
    emp = read_table(batch["cfg"], "employees")
    assert "CASE-4" not in set(emp["case_id"])
    summary = pd.read_csv(batch["run_dir"] / "04_plan_summary.csv", dtype=str, keep_default_na=False)
    row = summary[summary["case_id"] == "CASE-4"].iloc[0]
    assert row["approval"] == "NO_PLAN_QUARANTINED" and row["plan_id"] == ""
    assert not (batch["run_dir"] / "04_plan_CASE-4.md").exists()


def test_quarantined_profile_holds_the_employees_other_records(batch):
    g = _gates(batch["run_dir"])
    held = g[(g["case_id"] == "CASE-4") & (g["doc_type"].isin(["resume", "schedule"]))]
    assert len(held) >= 1 and set(held["status"]) == {"QUARANTINE"}
    assert any("G00_BUNDLE_HELD" in r for r in held["rules_failed"])


def test_g03_stale_catalogue_module_quarantined(batch):
    q = _rules(batch["run_dir"])
    assert ((q["rule"] == "G03_STALE_VERSION") & q["record_id"].str.contains("MOD-016")).any()
    assert "MOD-016" not in set(read_table(batch["cfg"], "modules")["module_id"])


def test_g05_conflict_is_a_warning_on_both_sources(batch):
    q = _rules(batch["run_dir"])
    g5 = q[q["rule"] == "G05_FEEDBACK_CONFLICT"]
    k = _ek(batch["cfg"], "EMP-002")
    assert set(g5["record_id"]) == {k + ":appraisal", k + ":feedback360"}
    assert set(g5["severity"]) == {"WARN"}


def test_g05_ignores_future_dated_rows(batch):
    ev = read_table(batch["cfg"], "evidence")
    future = ev[ev["event_time"] > batch["cfg"]["sim_now"][:10]]
    assert len(future) >= 1               # the future-dated mentor row exists in Silver ...
    g5 = _rules(batch["run_dir"])
    assert "MENTOR" not in " ".join(g5[g5["rule"] == "G05_FEEDBACK_CONFLICT"]["detail"])  # ... but is not a conflict source


def test_g06_missing_schedule_feed_is_a_warning_with_fallback(batch):
    q = _rules(batch["run_dir"])
    row = q[q["rule"] == "G06_MISSING_SCHEDULE_FEED"].iloc[0]
    assert row["record_id"] == _ek(batch["cfg"], "EMP-001") + ":schedule" and row["action"] == "FALLBACK_PROVISIONAL"
    plan = pd.read_csv(batch["run_dir"] / "04_plan_summary.csv")
    assert bool(plan[plan["case_id"] == "CASE-1"].iloc[0]["provisional"]) is True


def test_g07_pii_masked_in_silver_documents(batch):
    docs = read_table(batch["cfg"], "documents")
    text = " ".join(docs["text"])
    for token in ("[EMAIL]", "[PHONE]"):
        assert token in text
    assert "@" not in text


def test_mask_text_covers_every_token_type():
    out, found = mask_text("Mail a.b@corp.com call +91 98765 43210 aadhaar 1234 5678 9012 PAN ABCDE1234F dob 12/03/1990",
                           ["Sanjay"])
    for tok in ("[EMAIL]", "[PHONE]", "[AADHAAR]", "[PAN]", "[DOB]"):
        assert tok in out
    assert "98765" not in out and "ABCDE1234F" not in out


def test_gate_states_are_only_the_three_defined(batch):
    assert set(_gates(batch["run_dir"])["status"]) <= {"PASS", "PASS_WITH_WARNING", "QUARANTINE"}
    s = json.loads((batch["run_dir"] / "02_gate_summary.json").read_text())
    assert s["pass"] + s["pass_with_warning"] + s["quarantine"] == s["records"]
