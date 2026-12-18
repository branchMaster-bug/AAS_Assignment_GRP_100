"""Regression tests for the audit fixes: ID leak, project history, skill lift, drift triggers, retention,
pickle-free vector index and the DPDP control map."""
from __future__ import annotations

import json
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from common.stores import quarantine_dir, read_table, vector_dir
from tests.conftest import copy_data, make_cfg

RAW_ID = re.compile(r"EMP-\d+")
SILVER = ["calendar", "documents", "employees", "events", "evidence", "jd_skills", "leave", "mentions",
          "module_prereqs", "module_skills", "modules", "poc_targets", "rubrics", "sched_feed", "shift", "skills",
          "project_history"]


def test_no_raw_employee_id_in_silver_tables(batch):
    for name in SILVER:
        try:
            df = read_table(batch["cfg"], name)
        except Exception:
            continue                                   # project_history is not a Silver table: it lands in evidence
        text = " ".join(df.astype(str).to_numpy().ravel().tolist())
        assert not RAW_ID.search(text), name


def test_quarantine_names_and_contents_use_hashed_keys(batch):
    qd = quarantine_dir(batch["cfg"])
    files = sorted(qd.glob("*.json"))
    assert files, "Case 4 must be quarantined"
    for f in files:
        assert not RAW_ID.search(f.name), f.name
        assert not RAW_ID.search(f.read_text(encoding="utf-8")), f.name
        assert "quarantined_on" in json.loads(f.read_text(encoding="utf-8"))


def test_vector_documents_csv_has_no_raw_ids(batch):
    vd = vector_dir(batch["cfg"])
    assert not RAW_ID.search((vd / "docs.csv").read_text(encoding="utf-8"))


def test_project_history_is_ingested_as_observed_evidence_without_new_conflicts(batch):
    ev = read_table(batch["cfg"], "evidence")
    proj = ev[ev["source"] == "PROJECT"]
    assert len(proj) == 6 and proj["employee_key"].nunique() == 1
    g5 = pd.read_csv(batch["run_dir"] / "02_quarantine_report.csv", dtype=str)
    g5 = g5[g5["rule"] == "G05_FEEDBACK_CONFLICT"]
    assert not any(":project_history" in r for r in g5["record_id"]), "project history must agree with other sources"


def test_project_history_requires_its_columns(tmp_path):
    from orchestrate.run_pipeline import run_batch
    data = copy_data(tmp_path / "data")
    p = data / "hr" / "project_history.csv"
    p.write_text(p.read_text(encoding="utf-8").replace("skill_id", "skill", 1), encoding="utf-8", newline="\n")
    r = run_batch(make_cfg(tmp_path, paths={"data": str(data)}))
    assert r["status"] == "FAILED" and r["failed_stage"] == "ingest"
    assert "hr/project_history.csv is missing column(s): skill_id" in r["error"]


def test_skill_lift_is_measured_from_restricted_labels(batch):
    m = json.loads((batch["run_dir"] / "06_metrics.json").read_text(encoding="utf-8"))["skill_lift"]
    assert m["n_scored"] == 1 and m["met"] is True
    assert m["mean_lift"] == pytest.approx(0.175, abs=1e-4)          # (4.1 - 1) / 4 - 0.60
    assert "evaluation only" in m["caveat"]


def test_skill_lift_code_is_not_reachable_from_feature_code():
    from pathlib import Path
    src = "\n".join(p.read_text(encoding="utf-8") for p in Path("s3_features").glob("*.py"))
    assert "skill_lift" not in src and "open_labels(\"evaluation\"" not in src


def test_drift_triggers_state_condition_action_and_owner(batch):
    rep = json.loads((batch["run_dir"] / "06_drift_report.json").read_text(encoding="utf-8"))
    ids = [t["id"] for t in rep["triggers"]]
    assert ids == ["T1_JD_DRIFT", "T2_NEW_STACK", "T3_SCHEDULE_SLIP", "T4_DATA_QUALITY", "T5_MODEL_READINESS"]
    for t in rep["triggers"]:
        assert t["condition"] and t["action"] and t["owner"] and isinstance(t["fired"], bool)
    by = {t["id"]: t for t in rep["triggers"]}
    assert by["T1_JD_DRIFT"]["fired"] and by["T1_JD_DRIFT"]["automatic"]
    assert by["T2_NEW_STACK"]["detail"]["catalogue_gap"] == []        # every new-stack skill has a module
    assert not by["T5_MODEL_READINESS"]["fired"]
    assert by["T5_MODEL_READINESS"]["detail"]["status"].startswith("BLOCKED: 3 of 30")
    assert not any(t["automatic"] for t in rep["triggers"] if t["id"] != "T1_JD_DRIFT")


def test_drift_mode_replans_affected_employees_and_keeps_history(fresh):
    from common import oltp
    from orchestrate.drift import act_on_drift
    con = oltp.connect(fresh["cfg"])
    before = {(r[0], r[1]) for r in con.execute("SELECT plan_id, version FROM plans")}
    con.close()
    out = act_on_drift(fresh["cfg"], fresh["run_dir"] / "06_drift_report.json", "DRIFT-TEST")
    assert out["replanned"], "T1 is automatic and must re-plan the employees on the changed JD"
    assert all(r["trigger"] == "T1_JD_DRIFT" for r in out["replanned"])
    assert {p["trigger"] for p in out["for_people"]} <= {"T2_NEW_STACK", "T3_SCHEDULE_SLIP", "T4_DATA_QUALITY",
                                                          "T5_MODEL_READINESS"}
    con = oltp.connect(fresh["cfg"])
    after = {(r[0], r[1]) for r in con.execute("SELECT plan_id, version FROM plans")}
    con.close()
    assert before <= after, "re-planning is append-only: no plan version may disappear"


def test_retention_report_retains_everything_today_and_flags_old_silver_rows(batch):
    from s2_quality.retention import retention_report
    rows = retention_report(batch["cfg"], date(2027, 1, 4))
    assert {r["layer"] for r in rows} == {"bronze", "quarantine", "silver"}
    assert all(r["action"] == "RETAIN" for r in rows if r["layer"] != "silver")
    ev = next(r for r in rows if r["object"] == "evidence")
    assert ev["action"].startswith("REBUILD_DUE")                     # the 2025-11-30 appraisal rows


def test_retention_apply_purges_due_files_and_audits(fresh):
    from common.logging import get_logger
    from s2_quality.retention import apply_retention, retention_report
    cfg = fresh["cfg"]
    later = date(2027, 6, 1)
    due = [r for r in retention_report(cfg, later) if r["action"] == "PURGE_DUE"]
    assert {r["layer"] for r in due} == {"bronze", "quarantine"}
    removed = apply_retention(cfg, later, get_logger(fresh["run_id"]))
    assert removed["quarantine"] and removed["bronze"]
    assert not list(quarantine_dir(cfg).glob("*.json"))
    assert "RETENTION_PURGE" in (fresh["run_dir"] / "audit.log").read_text(encoding="utf-8")


def test_vector_index_is_pickle_free(batch):
    from s1_ingest.vector import VectorIndex
    assert not list(vector_dir(batch["cfg"]).glob("*.pkl"))
    assert VectorIndex(batch["cfg"]).backend == "tfidf"


def test_manual_tfidf_query_equals_sklearn_weights():
    """The pickle-free query path must reproduce TfidfVectorizer(sublinear_tf=True) exactly."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from s1_ingest.vector import VectorIndex
    texts = ["spark pipeline orchestration reliability", "stakeholder communication for engineers",
             "incident management and on call rotation", "terraform infrastructure as code pipeline pipeline"]
    sk = TfidfVectorizer(stop_words="english", lowercase=True, sublinear_tf=True).fit(texts)
    ix = object.__new__(VectorIndex)
    ix.vocab = {t: int(i) for t, i in sk.vocabulary_.items()}
    ix.idf = np.array(sk.idf_, dtype=float)
    ix._analyzer = TfidfVectorizer(stop_words="english", lowercase=True).build_analyzer()
    for q in ("pipeline pipeline reliability on call", "terraform code", "nothing known here"):
        assert np.allclose(ix._tfidf_query(q), sk.transform([q]).toarray()[0])


def test_lsa_backend_builds_searches_and_is_deterministic(tmp_path):
    from orchestrate.run_pipeline import run_batch
    from s1_ingest.vector import VectorIndex
    cfg = make_cfg(tmp_path, vector={"backend": "lsa", "lsa_components": 6})
    res = run_batch(cfg, with_events=False)
    assert res["status"] == "COMPLETED", res["error"]
    q = "cloud infrastructure provisioning automation"
    a = VectorIndex(cfg).search(q, "module", 3, 0.0)
    b = VectorIndex(cfg).search(q, "module", 3, 0.0)
    assert a and a == b and VectorIndex(cfg).backend == "lsa"
    np.load(vector_dir(cfg) / "embeddings.npz", allow_pickle=False)   # loadable without pickle


def test_dpdp_control_map_cites_the_act_and_marks_enforcement(batch):
    df = pd.read_csv(batch["run_dir"] / "02_dpdp_controls.csv", dtype=str)
    assert {"act_reference", "enforcement"} <= set(df.columns)
    assert df["act_reference"].str.contains(r"s\.\d+|Rule \d+").all()
    assert df["enforcement"].str.len().gt(0).all()
    refs = " ".join(df["act_reference"])
    for needle in ("s.7", "s.8(6)", "s.8(7)", "s.11", "s.12", "s.16", "Rule 7", "Rule 8"):
        assert needle in refs, needle


def test_airflow_dag_module_imports_without_airflow():
    import orchestrate.airflow_dag as d
    assert d.STAGES == ["ingest", "gates", "storage", "features", "plans", "schedule", "evidence"]
