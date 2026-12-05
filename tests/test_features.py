"""Stage 3: shared transforms, point-in-time correctness, label guard, registry and fairness."""
import copy
from datetime import date

import pandas as pd
import pytest

from common.contracts import LeakageError
from common.stores import open_labels
from s3_features import registry as R
from s3_features.store import FEATURE_NAMES, get_online_features, recompute_online, build_features
from s3_features.transforms import Inputs, compute_features, current_levels


def test_offline_online_and_recompute_agree(batch):
    c = pd.read_csv(batch["run_dir"] / "03_online_vs_offline_check.csv")
    assert len(c) == 3 * len(FEATURE_NAMES) and c["match"].all()


def test_online_read_equals_recompute(batch):
    for emp in ("EMP-001", "EMP-002", "EMP-003"):
        a = get_online_features(emp, batch["cfg"]).values
        b = recompute_online(emp, batch["cfg"]).values
        assert a == pytest.approx(b)


def test_gap_arithmetic_by_hand(batch):
    g = pd.read_csv(batch["run_dir"] / "03_gap_detail.csv")
    row = g[(g["skill_id"] == "SKILL-003") & (g["origin"] == "JD") & (g["required"] == 2)].iloc[0]
    assert row["gap"] == max(0, row["required"] - row["current"]) and row["severity"] == row["gap"] * row["importance"]
    assert (g["gap"] >= 0).all() and ((g["gap"] * g["importance"] - g["severity"]).abs() < 1e-9).all()


def test_resume_claims_are_capped_and_observed_ratings_win(batch):
    cfg = batch["cfg"]
    ev = [{"source": "RESUME", "skill_id": "S", "rating": 4, "event_time": "2026-01-01", "polarity": "CLAIM"}]
    assert current_levels(ev, cfg)["S"] == cfg["features"]["resume_claim_cap"]
    ev.append({"source": "INTERVIEW", "skill_id": "S", "rating": 1, "event_time": "2026-02-01", "polarity": "GAP"})
    assert current_levels(ev, cfg)["S"] == 1


def test_point_in_time_excludes_future_rows(batch):
    import json
    leak = json.loads((batch["run_dir"] / "03_leakage_check.json").read_text())
    assert leak["rows_excluded_after_as_of"]["evidence"] >= 1       # the future-dated mentor row
    assert leak["labels_store_read_by_features"] is False and leak["pass"] is True


def test_as_of_changes_the_answer_when_future_data_arrives(fresh):
    cfg, rid = fresh["cfg"], fresh["run_id"]
    before = get_online_features("EMP-002", cfg).values
    from common import oltp
    build_features(rid, cfg, as_of="2027-02-15")           # the mentor row dated 2027-02-10 is now visible
    after = get_online_features("EMP-002", cfg, "2027-02-15").values
    assert before != after


def test_labels_store_is_closed_to_feature_code(batch):
    with pytest.raises(LeakageError):
        open_labels("features", batch["cfg"])
    assert open_labels("evaluation", batch["cfg"]).name == "labels.csv"


def test_registry_rejects_outcome_source_and_schedule_leak():
    reg = R.load_registry()
    assert R.validate_registry(reg, FEATURE_NAMES) == []
    bad = copy.deepcopy(reg)
    bad["features"][0]["sources"].append("labels")
    assert any("outcome source" in p for p in R.validate_registry(bad, FEATURE_NAMES))
    bad = copy.deepcopy(reg)
    bad["features"][0]["sources"].append("leave")
    assert any("schedule" in p for p in R.validate_registry(bad, FEATURE_NAMES))
    bad = copy.deepcopy(reg)
    bad["features"].pop()
    assert any("differ" in p for p in R.validate_registry(bad, FEATURE_NAMES))


def test_fairness_counterfactual_and_cohort_parity(batch):
    import json
    f = json.loads((batch["run_dir"] / "03_fairness_check.json").read_text())
    assert f["pass"] is True
    assert f["counterfactual"]["max_fitment_feature_change"] == 0
    assert f["cohort"]["group_parity_gap"] <= batch["cfg"]["fairness"]["parity_max_gap"]
    assert any(e["timeline_features_responded"] for e in f["counterfactual"]["employees"])   # capacity does react


def test_capacity_features_do_not_move_fitment():
    from common.config import load_config
    cfg = load_config()
    base = Inputs(employee_key="K", track="PROMOTION", jd_rows=[{"skill_id": "A", "required_level": 3, "importance": 2}],
                  evidence=[{"source": "INTERVIEW", "skill_id": "A", "rating": 2, "polarity": "GAP", "event_time": "2026-12-01"}])
    v1, _ = compute_features(base, date(2027, 1, 4), cfg)
    alt = copy.deepcopy(base)
    alt.feed_present = False
    alt.leave_days = {date(2027, 1, 5), date(2027, 1, 6)}
    v2, _ = compute_features(alt, date(2027, 1, 4), cfg)
    for f in ("fitment_score", "gap_total_severity", "gap_skill_count", "promotion_readiness_gap"):
        assert v1[f] == v2[f]
    assert v1["avail_hours_next_4w"] != v2["avail_hours_next_4w"]
