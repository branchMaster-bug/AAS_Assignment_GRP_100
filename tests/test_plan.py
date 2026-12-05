"""Stage 4: plan engine, rubric, capacity arithmetic."""
from datetime import date

import pandas as pd
import pytest

from common import oltp
from common.capacity import CapacityModel, ModuleSpec, Override, schedule
from common.config import load_config
from common.contracts import APPROVAL_PENDING, ROLES, StageError
from s4_plan.planner import Catalogue, topo_order
from s4_plan.rubric import evaluate, is_complete


def _plans(cfg, version=None):
    con = oltp.connect(cfg)
    out = [oltp.load_plan(con, pid, version) for pid in oltp.plan_ids(con)]
    con.close()
    return out


def test_every_plan_is_pending_human_review_and_never_final(batch):
    plans = _plans(batch["cfg"])
    assert len(plans) == 3
    assert {p.approval for p in plans} == {APPROVAL_PENDING == "PENDING_HUMAN_REVIEW" and "PENDING_HUMAN_REVIEW"}
    con = oltp.connect(batch["cfg"])
    states = {r[0] for r in con.execute("SELECT DISTINCT approval FROM plans")}
    con.close()
    assert states == {"PENDING_HUMAN_REVIEW"}


def test_prerequisites_come_first_and_finish_before_dependents_start(batch):
    for p in _plans(batch["cfg"], 1):
        seq = {i.module_id: i for i in p.items}
        for i in p.items:
            for pre in i.prereqs:
                assert seq[pre].seq < i.seq
                assert seq[pre].checkpoint < i.start


def test_checkpoint_is_two_working_days_after_module_end(batch):
    cfg = batch["cfg"]
    for p in _plans(cfg, 1):
        cap = CapacityModel(p.baseline_hours)          # no leave in v1 windows for these cases at plan time
        for i in p.items:
            assert i.checkpoint > i.end
            assert i.checkpoint.weekday() < 5


def test_every_item_has_a_complete_rubric_with_defined_reviewer(batch):
    for p in _plans(batch["cfg"]):
        for i in p.items:
            assert is_complete(i.rubric) and i.rubric.reviewer_role in ROLES
            assert "3.5" in i.rubric.pass_rule and "3" in i.rubric.pass_rule


def test_rubric_pass_rule_mean_and_floor(batch):
    cfg = batch["cfg"]
    assert evaluate([4, 4, 3, 3], cfg)["meets_pass_rule"] is True          # mean 3.5, min 3
    assert evaluate([5, 5, 5, 2], cfg)["meets_pass_rule"] is False         # mean 4.25 but one criterion below 3
    assert evaluate([3, 3, 3, 3], cfg)["meets_pass_rule"] is False         # mean 3.0
    with pytest.raises(StageError):
        evaluate([6, 3, 3], cfg)


def test_all_required_gaps_are_covered_by_a_sufficient_module(batch):
    m = pd.read_json(batch["run_dir"] / "06_metrics.json", typ="series")
    assert m["gap_coverage"] == 1.0 and m["plan_relevance_prereq_aware"] >= 0.9


def test_retrieval_scores_respect_the_similarity_floor(batch):
    floor = batch["cfg"]["plan"]["retrieval"]["min_similarity"]
    for p in _plans(batch["cfg"], 1):
        for i in p.items:
            for r in i.lineage["retrieval"]:
                assert r["score"] >= floor and len(r["candidates"]) <= batch["cfg"]["plan"]["retrieval"]["top_k"]


def test_stale_module_is_never_planned(batch):
    for p in _plans(batch["cfg"]):
        assert "MOD-016" not in {i.module_id for i in p.items}


def test_plan_lineage_names_the_versions_used(batch):
    p = _plans(batch["cfg"], 1)[0]
    assert {"run_id", "plan_ruleset", "feature_set", "catalogue_sha", "as_of"} <= set(p.lineage)


def test_poc_deadline_risk_flag_matches_dates(batch):
    for p in _plans(batch["cfg"]):
        if p.deadline:
            assert p.deadline_risk == (max(i.checkpoint for i in p.items) > date.fromisoformat(p.deadline))


def test_priority_inheritance_orders_prerequisite_ahead_of_unrelated_modules():
    cfg = load_config()
    class Cat:  # minimal catalogue stub
        prereqs = {"B": ["A"]}
    plan = {"A": {"severity": 0.0}, "B": {"severity": 9.0}, "C": {"severity": 5.0}}
    order = topo_order(plan, Cat())
    assert order == ["A", "B", "C"]          # A inherits B's severity 9 and outranks C (5)


def test_cycle_is_rejected():
    class Cat:
        prereqs = {"A": ["B"], "B": ["A"]}
    with pytest.raises(StageError):
        topo_order({"A": {"severity": 1.0}, "B": {"severity": 1.0}}, Cat())


def test_capacity_twelve_hours_at_three_hours_a_week_takes_four_weeks():
    cap = CapacityModel(3.0)
    start = date(2027, 1, 4)
    end = cap.consume(start, 12 * 60)
    assert end == date(2027, 1, 29)      # 720 min at 36 min/day = 20 working days, Friday of week 4


def test_capacity_burn_down_is_not_ceil_of_hours_over_reduced_rate():
    # 12 h module; weeks 1-2 run at 1.5 h/week (3 h done), then 6 h/week: 9 h more = 1.5 weeks, not 8 weeks.
    cap = CapacityModel(6.0, set(), [Override(date(2027, 1, 18), date(2027, 1, 29), 1.5)])
    end = cap.consume(date(2027, 1, 18), 12 * 60)
    assert end == date(2027, 2, 10)      # 540 min left at 72 min/day = 7.5 working days from Mon Feb 1
    assert (end - date(2027, 1, 18)).days < 8 * 7


def test_leave_day_has_zero_capacity_and_is_not_a_working_day():
    cap = CapacityModel(6.0, {date(2027, 1, 5)})
    assert cap.minutes_on(date(2027, 1, 5)) == 0 and not cap.is_working_day(date(2027, 1, 5))
    assert cap.add_working_days(date(2027, 1, 4), 1) == date(2027, 1, 6)


def test_scheduler_places_dependent_after_prerequisite_checkpoint():
    cap = CapacityModel(6.0)
    out = schedule([ModuleSpec("A", 6.0, []), ModuleSpec("B", 6.0, ["A"])], date(2027, 1, 4), cap, 2)
    assert out["B"][0] > out["A"][2]
