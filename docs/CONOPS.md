# Concept of operations (CONOPS)

Brief Task 1. This page describes how the pipeline is operated and by whom. Every boundary below is enforced by code or a test, named in the last column, so the document cannot drift from the system. Numbers come from the frozen run `runs/RUN-20270104-0900/`.

## 1. Purpose and scope

The system drafts a personalised development plan for an employee in transition, attaches objective evaluation criteria to every module, and keeps the timeline correct when the employee's workload changes. **It recommends and drafts; people decide.** Every plan it writes is `PENDING_HUMAN_REVIEW`.

Inside the system boundary:
- ingestion of HR, learning and schedule data
- quality gates and privacy scrubbing
- layered storage
- features
- plan and rubric drafting
- schedule recalculation
- versioning and monitoring

Outside the boundary:
- the HRMS, LMS and calendar systems themselves (simulated by `data/synthetic/`)
- user interfaces and single sign-on
- every final decision (sign-off, rubric scores, promotion, probation)

## 2. The three employee journeys

| Journey | Case | Trigger | Evidence used | Output |
|---|---|---|---|---|
| New-hire onboarding | CASE-1 | Week-1 check-in | resume, interview strengths and gaps, target JD, Week-1 unsaid-expectation note | onboarding plan; Week-1 duties reconciled against the JD |
| Internal promotion | CASE-2 | promotion nomination or periodic sweep | current and target JD, appraisals, 360 feedback, promotion-calibration transcript | readiness gap and development plan; never a promotion decision |
| Work-stack / PoC shift | CASE-3 | PoC or assignment tagging | current stack, PoC brief with target stack and deadline, KT and kick-off notes | ramp-up plan checked against the PoC deadline |
| Malformed record (test) | CASE-4 | any | deliberately broken profile, appraisal and resume | quarantine with reasons; `NO_PLAN_QUARANTINED` |

## 3. Personas and interaction posture

Data access follows `s2_quality/rbac_matrix.yaml`: deny by default, with a scope per role.

| Persona (role in code) | Goal | What the system does for them | What only they can do | Data scope |
|---|---|---|---|---|
| Employee (`employee`) | learn what the job really needs, at a realistic pace | shows their own plan, gaps, rubrics, timeline and changes | correct their own data (DPDP right of access); study and submit tasks | self |
| Reporting / hiring / PoC manager (`manager`) | ramp-up without delivery risk | drafts the plan; flags feedback conflicts, Week-1 conflicts and deadline risk | sign off a plan version or ask for changes (`--mode review --decision`) | own team; never 360 comments or committee inputs |
| L&D partner (`ld_partner`) | relevant, available content | drafts plans; lists quarantined records and gap coverage | sign off a plan version; fix catalogue gaps | assigned cases |
| SME assessor (`sme_assessor`) | clear, objective pass criteria | attaches a rubric, task, pass rule and named reviewer to each module | score a module's criteria (`--mode review --module --scores`) | assigned modules only (plan, rubric, timeline, PoC brief) |
| HR admin (`hr_admin`) | compliance and data quality | quarantine report, audit log, DPDP control map | fix source records; handle data-principal requests | all |
| Promotion committee (`promo_committee`) | evidence-based nominations | readiness gap with appraisal and 360 evidence | the promotion decision (outside the system) | nominated candidates |

**Human–AI posture**
- **The AI drafts and people decide.** Only a manager or L&D partner can sign off a plan. Only the module's named reviewer can score it, with exactly one score per rubric criterion. Wrong reviewers and wrong score counts are refused (`s4_plan/review.py`).
- **Sign-off is per version.** A schedule event creates a new plan version, which needs a new review. Approval never silently carries over to a changed timeline.
- **Conflicts go to people.** Disagreeing feedback (G05) and Week-1 notes that contradict the JD are shown to the reviewer as warnings. They are never averaged away.

## 4. Must-not-do boundaries

| The system must never… | Enforced by |
|---|---|
| approve a plan, promote anyone, or fail a probation | `APPROVAL_PENDING` on every plan; `test_forbidden_decision_words_absent_from_outputs` |
| let leave, shift, roster or calendar data change fitment, gap or readiness scores | `timeline_only` scope in `feature_registry.yaml`; `test_capacity_features_do_not_move_fitment`; counterfactual check in `03_fairness_check.json` |
| use outcomes (post-training scores, promotion or PoC results) as features | labels store behind `open_labels()`; `test_labels_store_is_closed_to_feature_code`; code scan in `03_leakage_check.json` |
| use information dated after the plan's as-of time | point-in-time filter; `test_point_in_time_excludes_future_rows` |
| build a plan on quarantined or partial evidence | G00 bundle hold; `test_case4_never_reaches_silver_or_plans` |
| show raw PII outside Bronze and the OLTP identity map | masking in `s2_quality/pii.py`; `test_no_raw_pii_in_run_outputs_or_silver` |
| show committee inputs to a manager, or leave reasons to anyone but the employee and HR | `rbac_matrix.yaml`; `test_promotion_committee_material_not_visible_to_manager` |
| edit history (plans, events, reviews) | append-only versions; rollback creates a new version |

## 5. Run modes

| Mode | When it runs | Command (`uv run python -m orchestrate.run_pipeline …`) |
|---|---|---|
| **Batch** | nightly pre-joining preparation; periodic promotion sweep; catalogue or JD refresh | *(no flags)* |
| **On-demand** | Week-1 check-in, promotion nomination, PoC tagging: one employee is re-gated and re-planned | `--mode ondemand --employee EMP-001` |
| **Event-driven** | leave, release crunch, PoC deadline shift, travel: plan v(n+1) plus a timeline diff, idempotent | `--mode event --event EVT-002` |
| Human review | sign-off and module assessment | `--mode review …` |
| Role view / rollback | role-filtered plan; new version copying an older one | `--mode view …`, `--mode rollback …` |

## 6. Operational constraints

- **Logical clock:** `sim_now = 2027-01-04T09:00+05:30`. No code reads the wall clock (`test_no_wall_clock_in_logic`), and the seed is 42.
- **Capacity:** baseline weekly study hours come from the HRMS feed. With no feed, capacity falls back to 4 h/week and the plan is marked provisional (G06). Known high-load windows are planned at 3 h/week, and leave days count as zero.
- **Event rules:**
  - Events only reduce capacity.
  - Finished modules are frozen, and nothing moves earlier.
  - Dependants start after their prerequisite's checkpoint.
  - A backdated event is flagged for the reviewer.
- **Latency:** schedule-update latency must stay under 5,000 ms. Measured per event in `timing.json`, it is tens of milliseconds on the machines tried (80–130 ms on a slower laptop).
- **Data protection:** processing follows the DPDP Act 2023 control map in `s2_quality/dpdp_controls.yaml`, and every audit line records its purpose.

## 7. Data-source map

| Category | Structured sources | Unstructured / semi-structured sources |
|---|---|---|
| Employee and role profiles | `hr/employees.csv`, `hr/appraisals.csv`, `hr/feedback_360.csv`, `hr/interview_feedback.csv`, `hr/project_history.csv`, `hr/people.csv` (name directory for masking) | `docs/resumes/*.md`, `docs/notes/*_week1_note.md`, `docs/poc/*_poc_brief.md` |
| Learning and rubric catalogues | `catalogue/skills.csv`, `catalogue/jd_catalogue.json`, `catalogue/jd_skills.csv`, `catalogue/modules.json`, `catalogue/rubrics.json` | module and rubric text (indexed in the vector store) |
| Schedule and workload signals | `feeds/hrms_leave.csv`, `feeds/hrms_shift.csv`, `feeds/calendar.csv`, `feeds/schedule_events.jsonl` | — |
| Ad-hoc documents | — | `docs/adhoc/` (KT handoff, PoC kick-off notes, promotion-calibration transcript) |
| Outcomes (restricted) | `labels/outcomes.csv`, readable only by evaluation code | — |

## 8. Success metrics

| Type | Metric | Definition | Target | Frozen run |
|---|---|---|---|---|
| Business | Plan relevance | share of plan modules that close a required gap (strict / prerequisite-aware) | ≥ 0.90 | 0.9444 / 1.0 |
| Business | Gap coverage | share of required gaps with a module that reaches the required level | 1.0 | 1.0 |
| Business | Skill lift after training | post-training rubric score (rescaled 0-1) minus pre-training fitment, from the restricted labels store | > 0 | 0.175 (n = 1, evaluation only; never fed back as a feature) |
| ML / AI | Rubric clarity | share of modules with task, criteria, pass rule and named reviewer | 1.0 | 1.0 |
| ML / AI | Train–serve consistency | offline store = online store = recompute | 0 mismatches | 0 of 51 values (`03_online_vs_offline_check.csv`) |
| Fairness | Parity across shift and leave | matched-pair fitment gap between shift groups; counterfactual change when only leave or roster data changes | ≤ 0.05; 0 | 0.0; 0.0 |
| NFR | Schedule-update latency | event received → new plan version committed | < 5,000 ms | `timing.json` |
| NFR | Auditability | share of plan versions and records with complete lineage in `audit.log` | 1.0 | 1.0 |
