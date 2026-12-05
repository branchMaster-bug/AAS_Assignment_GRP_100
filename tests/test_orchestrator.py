"""Orchestration: determinism, retries, fail-fast, modes, and proof that outputs follow the inputs."""
import json
import shutil

import pandas as pd

from tests.conftest import copy_data, make_cfg
from orchestrate.run_pipeline import run_batch, run_event, run_ondemand, run_rollback


def _hashes(manifest):
    return {a["file"]: a["sha256"] for a in manifest["artefacts"]}


def test_two_runs_produce_identical_artefacts(batch, tmp_path):
    again = run_batch(make_cfg(tmp_path))
    assert again["status"] == "COMPLETED"
    assert _hashes(batch["manifest"]) == _hashes(again["manifest"])
    assert batch["manifest"]["versions"] == again["manifest"]["versions"]


def test_timing_is_isolated_from_hashed_artefacts(batch):
    assert "timing.json" not in _hashes(batch["manifest"]) and (batch["run_dir"] / "timing.json").exists()


def test_run_outputs_exist_in_fixed_order(batch):
    expected = ["01_ingest_summary.json", "02_gate_results.csv", "02_quarantine_report.csv", "02_rbac_matrix.csv",
                "02_dpdp_controls.csv", "03_features_offline.csv", "03_gap_detail.csv", "04_plan_CASE-1.md",
                "04_plan_CASE-2.md", "04_plan_CASE-3.md", "05_event_EVT-001.json", "05_plan_CASE-1_v2.md",
                "06_metrics.json", "06_drift_report.json", "06_before_after_summary.md", "07_manifest.json"]
    for f in expected:
        assert (batch["run_dir"] / f).exists(), f


def test_manifest_records_versions_and_every_plan_version(batch):
    v = batch["manifest"]["versions"]
    assert v["dataset"].startswith("DS-") and v["config"].startswith("CFG-") and v["code"].startswith("CODE-")
    assert len(batch["manifest"]["plans"]) == 8 and batch["manifest"]["status"] == "COMPLETED"


def test_flaky_feed_is_retried_and_logged(batch):
    s = json.loads((batch["run_dir"] / "01_ingest_summary.json").read_text())
    assert [r["attempt"] for r in s["retries"]] == [1, 2] and s["retries"][0]["file"].endswith("hrms_leave.csv")


def test_feed_failing_three_times_stops_the_run_at_ingest(tmp_path):
    cfg = make_cfg(tmp_path, ingest={"flaky_feed": {"name": "hrms_leave.csv", "fail_first_n": 3}})
    r = run_batch(cfg)
    assert r["status"] == "FAILED" and r["failed_stage"] == "ingest" and "feed unavailable" in r["error"]
    assert json.loads((r["run_dir"] / "07_manifest.json").read_text())["status"] == "FAILED"


def test_transient_stage_failure_recovers_within_three_attempts(tmp_path):
    cfg = make_cfg(tmp_path, chaos={"fail_stage": "features", "mode": "transient", "times": 2})
    r = run_batch(cfg)
    assert r["status"] == "COMPLETED"
    log = (r["run_dir"] / "pipeline.log").read_text()
    assert log.count('"event":"stage_retry"') == 2


def test_stage_failing_every_attempt_fails_fast_with_partial_outputs(tmp_path):
    cfg = make_cfg(tmp_path, chaos={"fail_stage": "features", "mode": "transient", "times": 3})
    r = run_batch(cfg)
    assert r["status"] == "FAILED" and r["failed_stage"] == "features"
    d = r["run_dir"]
    assert (d / "02_gate_results.csv").exists() and not (d / "03_features_offline.csv").exists()
    assert not list(d.glob("04_plan_*"))                       # nothing downstream ran
    m = json.loads((d / "07_manifest.json").read_text())
    assert m["status"] == "FAILED" and [s["stage"] for s in m["stages"]] == ["ingest", "gates", "storage"]


def test_hard_failure_is_not_retried(tmp_path):
    cfg = make_cfg(tmp_path, chaos={"fail_stage": "plans", "mode": "hard", "times": 1})
    r = run_batch(cfg)
    assert r["status"] == "FAILED" and r["failed_stage"] == "plans"
    assert '"event":"stage_retry"' not in (r["run_dir"] / "pipeline.log").read_text()


def test_outputs_follow_the_inputs_not_hard_coded_values(tmp_path):
    base = run_batch(make_cfg(tmp_path / "a"))
    data = copy_data(tmp_path / "data")
    p = data / "hr" / "interview_feedback.csv"
    rows = p.read_text().splitlines()
    out = []
    for line in rows:
        if line.startswith("EMP-001,INTERVIEW,SKILL-003,"):
            line = line.replace(",1,GAP,", ",3,STRENGTH,")
        out.append(line)
    assert out != rows
    p.write_text("\n".join(out) + "\n")
    changed = run_batch(make_cfg(tmp_path / "b", paths={"data": str(data)}))
    assert changed["status"] == "COMPLETED"
    f0 = pd.read_csv(base["run_dir"] / "03_features_offline.csv").set_index("employee_key")
    f1 = pd.read_csv(changed["run_dir"] / "03_features_offline.csv").set_index("employee_key")
    key = [k for k in f0.index if k in f1.index][0]
    assert (f0["fitment_score"] != f1["fitment_score"]).any()
    p0 = (base["run_dir"] / "04_plan_CASE-1.md").read_text()
    p1 = (changed["run_dir"] / "04_plan_CASE-1.md").read_text()
    assert p0 != p1 and "MOD-002" in p0 and "MOD-002" not in p1
    assert base["manifest"]["versions"]["dataset"] != changed["manifest"]["versions"]["dataset"]


def test_ondemand_event_and_rollback_modes(tmp_path):
    cfg = make_cfg(tmp_path)
    r = run_batch(cfg, with_events=False)
    assert r["status"] == "COMPLETED"
    od = run_ondemand(cfg, "EMP-002", r["run_id"])
    assert od["version"] == 1 and od["approval"] == "PENDING_HUMAN_REVIEW"
    ev = run_event(cfg, "EVT-002", r["run_id"])
    assert ev["status"] == "APPLIED"
    rb = run_rollback(cfg, "EMP-002", 1, r["run_id"])
    assert rb["new_version"] == 3


def test_drift_and_metrics_are_measured(batch):
    d = json.loads((batch["run_dir"] / "06_drift_report.json").read_text())
    assert any(r["flag"] for r in d["jd_drift"]) or d["jd_drift"]          # JD versions compared from Bronze
    assert {r["case_id"] for r in d["schedule_slip"]} == {"CASE-1", "CASE-2", "CASE-3"}
    assert not any(r["flag"] for r in d["schedule_slip"])              # one announced event each: not recurring
    assert d["new_stack"][0]["new_stack_skills"]
    m = json.loads((batch["run_dir"] / "06_metrics.json").read_text())
    assert all(m["targets_met"].values())
