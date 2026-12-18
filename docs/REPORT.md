---
title: "Architecture & Pipeline Report"
subtitle: "AI-Enabled L&D Competency, Onboarding & Career Progression System: Architecting AI Systems, Assignment I (Group 100)"
---

# Summary

This report describes and evidences an end-to-end, governed data and feature pipeline that drafts personalised learning plans for three employee transitions (new-hire onboarding, internal promotion, work-stack or PoC shift), attaches objective evaluation criteria to every module, and recalculates timelines when a work-schedule event arrives. **The system recommends and drafts; people decide.** Every plan is `PENDING_HUMAN_REVIEW`.

All numbers below come from the frozen batch run `RUN-20270104-0900` (logical date 2027-01-04, seed 42) and the repository tests. All data is synthetic. The prototype is Python (pandas, scikit-learn, DuckDB, Parquet, SQLite); every tool choice is justified in section 7.

## Headline results

| Measure | Result | Note |
|---|---|---|
| Records ingested / pass / pass with warning / quarantined | 58 / 49 / 4 / 5 | Case 4 quarantined; no plan built |
| Plan relevance (strict / prerequisite-aware) | 0.9444 / 1.0 | target >= 0.90 |
| Gap coverage | 1.0 | target 1.0 |
| Rubric clarity | 1.0 | target 1.0 |
| Fairness parity gap / counterfactual change | 0.0 / 0.0 | limit 0.05 / 0 |
| Leakage check | pass | labels closed to features |
| Auditability | 1.0 | target 1.0 |
| Skill lift after training | 0.175 (n = 1) | target > 0; evaluation only; one employee |
| Schedule-update latency | tens of milliseconds per event | target < 5,000 ms (timing.json) |

# 1. Concept of Operations (CONOPS) and problem framing

![Figure 1. System context: sources, pipeline, people. Solid arrows are data; dashed amber arrows are human decisions.](diagrams/01_context_and_flows.png)


Brief Task 1. This page describes how the pipeline is operated and by whom. Every boundary below is enforced by code or a test, named in the last column, so the document cannot drift from the system. Numbers come from the frozen run `runs/RUN-20270104-0900/`.

## 1.1 Purpose and scope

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

## 1.2 The three employee journeys

| Journey | Case | Trigger | Evidence used | Output |
|---|---|---|---|---|
| New-hire onboarding | CASE-1 | Week-1 check-in | resume, interview strengths and gaps, target JD, Week-1 unsaid-expectation note | onboarding plan; Week-1 duties reconciled against the JD |
| Internal promotion | CASE-2 | promotion nomination or periodic sweep | current and target JD, appraisals, 360 feedback, promotion-calibration transcript | readiness gap and development plan; never a promotion decision |
| Work-stack / PoC shift | CASE-3 | PoC or assignment tagging | current stack, PoC brief with target stack and deadline, KT and kick-off notes | ramp-up plan checked against the PoC deadline |
| Malformed record (test) | CASE-4 | any | deliberately broken profile, appraisal and resume | quarantine with reasons; `NO_PLAN_QUARANTINED` |

## 1.3 Personas and interaction posture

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

## 1.4 Must-not-do boundaries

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

## 1.5 Run modes

| Mode | When it runs | Command (`uv run python -m orchestrate.run_pipeline …`) |
|---|---|---|
| **Batch** | nightly pre-joining preparation; periodic promotion sweep; catalogue or JD refresh | *(no flags)* |
| **On-demand** | Week-1 check-in, promotion nomination, PoC tagging: one employee is re-gated and re-planned | `--mode ondemand --employee EMP-001` |
| **Event-driven** | leave, release crunch, PoC deadline shift, travel: plan v(n+1) plus a timeline diff, idempotent | `--mode event --event EVT-002` |
| Human review | sign-off and module assessment | `--mode review …` |
| Role view / rollback | role-filtered plan; new version copying an older one | `--mode view …`, `--mode rollback …` |

## 1.6 Operational constraints

- **Logical clock:** `sim_now = 2027-01-04T09:00+05:30`. No code reads the wall clock (`test_no_wall_clock_in_logic`), and the seed is 42.
- **Capacity:** baseline weekly study hours come from the HRMS feed. With no feed, capacity falls back to 4 h/week and the plan is marked provisional (G06). Known high-load windows are planned at 3 h/week, and leave days count as zero.
- **Event rules:**
  - Events only reduce capacity.
  - Finished modules are frozen, and nothing moves earlier.
  - Dependants start after their prerequisite's checkpoint.
  - A backdated event is flagged for the reviewer.
- **Latency:** schedule-update latency must stay under 5,000 ms. Measured per event in `timing.json`, it is tens of milliseconds on the machines tried (80–130 ms on a slower laptop).
- **Data protection:** processing follows the DPDP Act 2023 control map in `s2_quality/dpdp_controls.yaml`, and every audit line records its purpose.

## 1.7 Data-source map

| Category | Structured sources | Unstructured / semi-structured sources |
|---|---|---|
| Employee and role profiles | `hr/employees.csv`, `hr/appraisals.csv`, `hr/feedback_360.csv`, `hr/interview_feedback.csv`, `hr/project_history.csv`, `hr/people.csv` (name directory for masking) | `docs/resumes/*.md`, `docs/notes/*_week1_note.md`, `docs/poc/*_poc_brief.md` |
| Learning and rubric catalogues | `catalogue/skills.csv`, `catalogue/jd_catalogue.json`, `catalogue/jd_skills.csv`, `catalogue/modules.json`, `catalogue/rubrics.json` | module and rubric text (indexed in the vector store) |
| Schedule and workload signals | `feeds/hrms_leave.csv`, `feeds/hrms_shift.csv`, `feeds/calendar.csv`, `feeds/schedule_events.jsonl` | — |
| Ad-hoc documents | — | `docs/adhoc/` (KT handoff, PoC kick-off notes, promotion-calibration transcript) |
| Outcomes (restricted) | `labels/outcomes.csv`, readable only by evaluation code | — |

## 1.8 Success metrics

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


# 2. Data ingestion and multi-layer storage

![Figure 2. Ingestion flow and storage layout.](diagrams/02_storage_and_ingestion.png)

## 2.1 Ingestion flows (four categories)

| Category | Sources in the repository | Notes |
|---|---|---|
| Employee and role profiles | `hr/employees.csv`, `interview_feedback.csv`, `appraisals.csv`, `feedback_360.csv`, **`project_history.csv`** (PMO feed), resumes, Week-1 notes, PoC briefs | Project delivery history is a structured source for Case 2 and enters as observed evidence (source `PROJECT`) |
| Learning and rubric catalogues | `catalogue/skills.csv`, `jd_catalogue.json`, `jd_skills.csv`, `modules.json`, `rubrics.json` | JDs, modules and rubrics are versioned; stale versions are archived or quarantined |
| Schedule and workload signals | `feeds/hrms_leave.csv`, `hrms_shift.csv`, `calendar.csv`, `schedule_events.jsonl` | `hrms_leave.csv` is a simulated flaky feed (fails twice) |
| Ad-hoc documents | `docs/adhoc/`: KT hand-off, PoC kick-off notes, promotion-calibration transcript | The promotion-calibration transcript is marked sensitive and is never indexed in the vector store |

**Error handling and audit.** A read retries up to 3 times with logged exponential back-off (the flaky leave feed succeeds on attempt 3, see `pipeline.log`). A missing source file or missing CSV column stops the stage with a named error. Every record writes an `audit.log` line with the SHA-256 of its masked content, the actor, the outcome and the DPDP purpose. Stage logs are JSON lines in `pipeline.log`.

## 2.2 Storage layers

| Layer | Contents | Engine here | Production mapping |
|---|---|---|---|
| Raw (Bronze) | verbatim copies, `manifest.jsonl` (SHA-256, source, parser version), `records.jsonl` | local files | object store with immutability |
| Cleansed (Silver) | 16 masked, typed tables | Parquet (CSV fallback) | Parquet / Delta / Iceberg |
| Analytical warehouse (OLAP / Gold) | the 16 Silver tables plus a manifest, queryable with SQL | DuckDB (SQLite fallback) | Snowflake, BigQuery, Databricks SQL |
| Vector / document store | modules, rubrics, JDs, PoC briefs, non-sensitive ad-hoc documents | sparse TF-IDF (default) or dense LSA embeddings; pickle-free `index.json` + `.npz` | embeddings + pgvector / managed vector DB behind the same `search()` |
| Low-latency operational store (OLTP) | identity map, plans, plan versions, timeline diffs, applied events, reviews, online features | SQLite | PostgreSQL with row-level security |
| Labels (restricted) | post-training scores, promotion and PoC outcomes | separate CSV behind `open_labels()` | restricted store |

## 2.3 Week-1 "unsaid" expectations and short-notice PoC briefs

Free text is parsed into skill mentions with a level cue (a cue counts only within 4 words of the skill; a negated sentence gives no level). Each mention is **reconciled against the formal reference**: the target JD for onboarding and promotion, the current JD for a PoC. A mismatch becomes a `conflict` (for example Case 1: a Week-1 note asks for Spark level 4 while the JD requires 2; the plan is built to the JD level and the conflict is shown to the manager). Every Silver row keeps provenance: `record_id`, source system, source file (hashed key in place of the employee ID), SHA-256 of the Bronze object and a locator (row range or sentence number). PoC briefs also yield a target stack and a deadline.

# 3. Data profiling, quality gates and privacy

## 3.1 Quality gates

| Gate | Result | Trigger |
|---|---|---|
| G00 | quarantine | the employee bundle is held because the profile or a required document was quarantined |
| G01 | quarantine | schema invalid (types, ranges) or an unknown `doc_type` |
| G02 | quarantine | mandatory field missing |
| G03 | quarantine | stale or non-latest JD or module/rubric version (older than 12 months, or not the latest) |
| G04 | quarantine | contradictory fields, or a prerequisite that is missing or cyclic |
| G05 | warn | feedback sources disagree by 2 or more levels on a skill: both go to human review |
| G06 | warn | no usable schedule feed: fall back to 4 h/week and mark the plan provisional |
| G07 | mask or warn | PII found and masked to `[EMAIL] [PHONE] [AADHAAR] [PAN] [DOB] [ADDR] [NAME]` |

**Pass versus quarantine on the sample data.** Cases 1 to 3 pass (with PII masked and warnings where noted). Case 4 is deliberately malformed and is quarantined, so it never reaches Silver or a plan (`04_plan_summary.csv`: `NO_PLAN_QUARANTINED`):

| Record | Rule | Reason |
|---|---|---|
| appraisal | G01_SCHEMA_INVALID | row 26 $.rating:maximum |
| appraisal | G04_CONTRADICTORY_FIELDS | row 27 STRENGTH with rating 0 |
| profile | G00_BUNDLE_HELD | required document appraisal quarantined; employee bundle held |
| profile | G02_MANDATORY_MISSING | missing field target_jd_version |
| profile | G04_CONTRADICTORY_FIELDS | joining_date is in the future for an existing employee |
| resume | G00_BUNDLE_HELD | profile record quarantined; employee bundle held |
| schedule | G00_BUNDLE_HELD | profile record quarantined; employee bundle held |

## 3.2 Privacy, RBAC and DPDP

Outside Bronze and the OLTP identity map an employee appears only as a salted SHA-256 key (`EK-xxxxxxxxxxxx`): in Silver tables **including source file paths**, quarantine file names and contents, run outputs, logs and plan IDs. Raw PII is masked before Silver. Role access is default-deny:

| field | employee | manager | ld_partner | sme_assessor | hr_admin | promo_committee |
|---|---|---|---|---|---|---|
| pii_raw | Y | N | N | N | Y | N |
| resume_text | Y | Y | N | N | Y | Y |
| interview_ratings | N | Y | Y | N | Y | N |
| interview_comments | N | Y | N | N | Y | N |
| appraisal_ratings | Y | Y | Y | N | Y | Y |
| appraisal_comments | Y | Y | N | N | Y | Y |
| project_history | Y | Y | Y | N | Y | Y |
| feedback360_comments | N | N | N | N | Y | Y |
| promo_committee_inputs | N | N | N | N | N | Y |
| week1_notes | Y | Y | Y | N | Y | N |
| adhoc_documents | N | Y | Y | N | Y | N |
| poc_brief | Y | Y | Y | Y | Y | N |
| availability_hours | Y | Y | Y | N | Y | N |
| leave_details | Y | N | N | N | Y | N |
| calendar_details | Y | N | N | N | N | N |
| shift_group | N | N | N | N | Y | N |
| gap_scores | Y | Y | Y | N | Y | Y |
| fitment_score | Y | Y | Y | N | Y | Y |
| plan | Y | Y | Y | Y | Y | Y |
| rubric | Y | Y | Y | Y | Y | Y |
| timeline | Y | Y | Y | Y | Y | Y |
| timeline_diff | Y | Y | Y | N | Y | N |
| quarantine_report | N | N | Y | N | Y | N |
| feature_registry | N | N | Y | N | N | N |
| audit_log | N | N | N | N | Y | N |
| outcomes | N | N | N | N | Y | Y |

Interview comments are visible to the manager and HR only; 360 comments and promotion-committee inputs are never visible to the manager; leave and calendar detail are visible to the employee (and HR for leave) but not to managers, L&D or SME assessors.

**DPDP Act 2023 control map.** `Enforcement` states what the code enforces and what is documented design only. Section and rule numbers were cross-checked against published summaries of the Act and the DPDP Rules 2025 and should be verified against the gazette text before submission; the Rules phase most duties in from 13 May 2027.

| Principle | Act / Rules | Control | Enforcement |
|---|---|---|---|
| Lawful basis and notice | s.4(1), s.7(i) (purposes of employment); s.5 (notice), s.6 (consent) and Rule 3 (notice contents) where consent is the basis | Employee data is processed for the stated L&D purposes under the employment legitimate use; the employee is told what is processed and why (notice), and consent is used where a purpose falls outside employment (for example optional PoC feedback). Every audit.log line carries a `purpose` (ld_development_plan, ld_schedule_recalculation, ld_evaluation_and_sign_off). | code (purpose tag); design (notice text, consent record) |
| Purpose limitation | s.4(1), s.6(1), s.7(i) | Outcome data (post-training scores, promotion and PoC results) sits in a separate labels store that feature code cannot open; leave, shift and travel data are used for timelines only. | code |
| Data minimisation | s.6(1) (consent limited to data necessary for the specified purpose); Rule 6(1)(a) (masking, tokens) | Names, contact details, date of birth, address and government IDs are replaced by tokens before Silver. Outside Bronze and the OLTP identity map an employee appears only as a salted hash; this covers Silver (including source file paths), quarantine file names and contents, run outputs and logs. | code |
| Accuracy and completeness | s.8(3) | Quality gates quarantine records with schema errors, missing mandatory fields, stale JD or rubric versions and contradictory fields before they reach features or any plan that affects the employee; conflicting feedback goes to a human, never averaged away silently. | code |
| Reasonable security safeguards | s.8(4), s.8(5), Rule 6(1) | Role-based access (default deny), masking in every log and report, salted hashing of IDs outside the OLTP store, append-only audit log with a content hash per record, pickle-free vector index. Production adds encryption at rest and in transit, access logs retained for a year and backups. | code (RBAC, masking, audit); design (encryption, backups) |
| Personal data breach intimation | s.8(6), Rule 7 (employees without delay; the Board within 72 hours, Rule 7(2)(b)) | Runbook, not code. The audit log and the Bronze manifest (SHA-256 per object) identify what was held and for whom; hr_admin informs the Data Protection Board and each affected employee within the Rules' timelines. | design |
| Storage limitation and erasure | s.8(7), s.8(8), s.12(3), Rule 6(1)(e), Rule 8(3) (Rule 8(1) and the Third Schedule do not cover employers) | Bronze raw copies 90 days, quarantined records 30 days, Silver and features 12 months, plans and audit log for the employment record. A retention report runs in every batch and `--mode retention --apply` deletes due Bronze raw and quarantine files with an audit line each. Silver Parquet is immutable, so due Silver rows are reported for a rebuild. Open issue - Rule 6(1)(e) and Rule 8(3) require personal data and processing logs to be kept for at least one year, so the 90-day Bronze and 30-day quarantine periods must be reviewed before those rules commence. | code (report, purge of Bronze and quarantine); design (Silver rebuild) |
| Rights of the data principal (access, correction, erasure, grievance, nomination) | s.11, s.12 (these attach to consent-based processing, incl. s.7(a); offered here for s.7(i) processing as good practice), s.13, s.14, s.8(9), Rules 9 and 14 (grievance response within 90 days) | The OLTP identity map is the only place that links a hashed key to an employee ID, so one employee's data can be located across Bronze, Silver, features and plans. Employees may view their own plan, gaps and appraisal comments (RBAC `employee`); correction is made at the source record and re-planned on demand; erasure needs a Silver rebuild. A named grievance contact is a design item. | code (access, locate); design (grievance contact, nomination) |
| Human oversight in decisions affecting employees | s.8(3), s.8(10) (grievance redressal), s.13 | Every plan is PENDING_HUMAN_REVIEW; the system recommends and drafts, a named reviewer role decides, and conflicting feedback is routed to human review. | code |
| Cross-border transfer and processors | s.8(2), s.16, Rule 6(1)(f) (processor contract), Rule 15 | All stores are local to the deployment region; any processor (cloud, LLM or embedding API) is engaged under a contract that binds it to the same safeguards, and no personal data is sent to an external model in this prototype (retrieval is local). | design |

# 4. Feature engineering and unified feature store

![Figure 3. Shared feature logic, safeguards, plan generation and event-driven recalculation.](diagrams/03_features_plan_schedule.png)

One `transforms.py` computes features for both the offline store (DuckDB / CSV) and the online store (SQLite); `feature_registry.yaml` is the metadata registry and is validated on every run (names must match the code, no source may be an outcome table, schedule sources force `timeline_only`, fitment-scoped features may not read schedule data).

## 4.1 Safeguards

| Risk | Safeguard | Evidence |
|---|---|---|
| Training-serving skew | one shared transform; offline = online = recompute check | `03_online_vs_offline_check.csv`: 0 mismatches in 51 values |
| Data leakage | labels store closed to feature code (`LeakageError`); point-in-time filter `event_time <= as_of`; static scan of `s3_features/` for any route to labels | `03_leakage_check.json`: pass; 1 evidence and 3 mention rows after `as_of` excluded |
| Fairness bias | capacity features are `timeline_only`; counterfactual test (changing only leave, roster or calendar leaves every fitment feature unchanged); matched-pair parity across shift groups | `03_fairness_check.json`: max change 0.0; parity gap 0.0 (limit 0.05). A failed check stops the run before any plan |

## 4.2 Feature metadata

| Feature | Group | Sources | Formula | Scope | Leakage / skew note |
|---|---|---|---|---|---|
| fitment_score | fitment_gap | employees, jd_skills, evidence, mentions, poc_targets | sum(importance * min(current, required) / required) / sum(importance), 2 d.p. | fitment | Evidence rows with event_time > as_of are excluded; no outcome table is read. |
| req_skill_count | fitment_gap | employees, jd_skills, mentions, poc_targets | count of required skills for the track (target JD, plus Week-1 unsaid skills, or PoC target stack) | fitment | Catalogue rows limited to effective_date <= as_of. |
| gap_skill_count | fitment_gap | employees, jd_skills, evidence, mentions, poc_targets | count of required skills with gap > 0 | fitment | As fitment_score. |
| gap_total_severity | fitment_gap | employees, jd_skills, evidence, mentions, poc_targets | sum(max(0, required - current) * importance) | fitment | As fitment_score. |
| interview_strength_index | fitment_gap | evidence | mean rating of latest STRENGTH rows per (source, skill) / 4 | fitment | Only interview, appraisal, 360 and mentor rows dated <= as_of. |
| improvement_severity | fitment_gap | evidence | mean of (4 - rating) / 4 over latest GAP rows per (source, skill) | fitment | As interview_strength_index. |
| unsaid_responsibility_delta | fitment_gap | mentions, evidence, jd_skills | sum of severity over skills labelled NEW_RESPONSIBILITY in Week-1 notes and KT documents (ONBOARDING only) | fitment | Notes dated <= as_of only; PoC and committee documents never contribute. |
| unsaid_conflict_count | fitment_gap | mentions, jd_skills | distinct skills labelled CONFLICTS_JD (note level differs from the JD by >= 2) | fitment | As unsaid_responsibility_delta. |
| promotion_readiness_gap | fitment_gap | employees, jd_skills, evidence | 1 - fitment_score for PROMOTION track, else 0 | fitment | Promotion outcomes live in the labels store and are never read. |
| stack_delta_count | fitment_gap | poc_targets, evidence | count of PoC target skills with gap > 0 (STACK_SHIFT only) | fitment | PoC results (labels store) are never read. |
| stack_delta_severity | fitment_gap | poc_targets, evidence | sum of severity over PoC target skills | fitment | As stack_delta_count. |
| ramp_up_urgency | fitment_gap | poc_targets, evidence | min(1, stack_delta_severity / (urgency_severity_per_week * weeks_to_PoC_deadline)); weeks floor 1 | fitment | Deadline comes from the PoC brief dated <= as_of, not from leave or calendar data. |
| weekly_hours_baseline | schedule_capacity | sched_feed | 6 h/week baseline, 4 h/week fallback when the HRMS roster has no entry | timeline_only | Static configuration plus feed presence flag. |
| schedule_feed_present | schedule_capacity | sched_feed | 1 if the employee has an HRMS roster entry, else 0 | timeline_only | Static flag. |
| avail_hours_next_4w | schedule_capacity | sched_feed, leave | sum of study minutes over the next 28 days / 60 (leave days = 0, part weeks pro-rata) | timeline_only | Leave rows recorded <= as_of only. |
| high_load_weeks_next_8w | schedule_capacity | calendar | distinct ISO weeks in the next 56 days that overlap a HIGH-load calendar window | timeline_only | Calendar rows recorded <= as_of only. |
| prereq_depth_max | schedule_capacity | module_prereqs, module_skills, modules | max prerequisite-chain depth over catalogue modules that teach a gap skill | fitment | Catalogue rows with effective_date <= as_of. |

# 5. Customised plan, evaluation criteria and dynamic schedule engine

**Plan logic.** Gap = max(0, required - current); severity = gap x importance. Resume claims count at most level 2 until observed evidence exists. Modules are retrieved from the vector index (top 5, similarity at least 0.20, closest sufficient level), prerequisites are pulled in unless existing evidence meets them, and order is a topological sort where a prerequisite inherits the severity of what depends on it. Capacity is burned down day by day in minutes: leave days count as zero, known HIGH-load windows (release, quarter close, PoC demo) are planned at 3 h/week, and the checkpoint is 2 working days after a module ends.

**Evaluation criteria.** Every module has a hands-on task or demo, 3 to 5 criteria scored 1 to 5, a pass rule (mean at least 3.5, no criterion below 3) and a named reviewer role. Only the named reviewer can score a module and exactly one score per criterion is required.

**Event-driven recalculation.** An event creates plan v(n+1) and a timeline diff. Finished modules are frozen, in-progress modules keep their start, nothing moves earlier, dependants start after the prerequisite's checkpoint, events are idempotent, and rollback creates a new version that copies an older one. Verified independently for this report: across all plan versions (v1 to v3 for the three cases) there are 16 prerequisite edges and none is violated.

## 5.1 Sample outputs: all three cases before and after a schedule disruption

Each plan is shown as generated (v1) and after the schedule events were applied. Every version is a draft with status PENDING_HUMAN_REVIEW; nothing here is a decision.

### CASE-1 - ONBOARDING (`EK-13ef44dd255c`)

Plan versions: v1 to v3. Events: EVT-001, EVT-005.
Final checkpoint: 2027-05-20 before, 2027-06-01 after (+12 calendar days).

| Module | Before (start - end) | After (start - end) | Change |
|---|---|---|---|
| MOD-009 Mainframe Batch and JCL Handoff | 2027-01-04 - 2027-01-20 | 2027-01-04 - 2027-01-27 | moved +7 days |
| MOD-010 Stakeholder Communication for Engineers | 2027-01-21 - 2027-02-01 | 2027-01-28 - 2027-02-08 | moved +7 days |
| MOD-017 Incident Management and On-call | 2027-02-02 - 2027-02-15 | 2027-02-09 - 2027-02-25 | moved +10 days |
| MOD-003 Data Pipeline Foundations | 2027-02-16 - 2027-03-04 | 2027-02-26 - 2027-03-16 | moved +12 days |
| MOD-001 SQL Performance and Window Functions | 2027-03-05 - 2027-03-18 | 2027-03-17 - 2027-03-30 | moved +12 days |
| MOD-002 Dimensional Data Modelling | 2027-03-23 - 2027-04-08 | 2027-04-02 - 2027-04-20 | moved +12 days |
| MOD-005 Apache Spark Fundamentals | 2027-04-09 - 2027-04-27 | 2027-04-21 - 2027-05-07 | moved +10 days |
| MOD-004 Advanced Pipeline Orchestration and Reliability | 2027-04-28 - 2027-05-18 | 2027-05-10 - 2027-05-28 | moved +10 days |

### CASE-3 - STACK_SHIFT (`EK-5cc6de3bb47e`)

Plan versions: v1 to v3. Events: EVT-003, EVT-004.
Final checkpoint: 2027-03-03 before, 2027-03-10 after (+7 calendar days).
PoC deadline 2027-03-12 (moved from 2027-02-26): at risk before, met after.

| Module | Before (start - end) | After (start - end) | Change |
|---|---|---|---|
| MOD-014 Azure Cloud Fundamentals for Engineers | 2027-01-04 - 2027-01-15 | 2027-01-04 - 2027-01-15 | unchanged |
| MOD-015 Infrastructure as Code with Terraform | 2027-01-20 - 2027-02-02 | 2027-01-20 - 2027-02-10 | moved +8 days |
| MOD-003 Data Pipeline Foundations | 2027-02-03 - 2027-02-15 | 2027-02-11 - 2027-02-24 | moved +9 days |
| MOD-007 Observability and Monitoring Essentials | 2027-02-16 - 2027-03-01 | 2027-02-25 - 2027-03-08 | moved +7 days |

### CASE-2 - PROMOTION (`EK-b228414a3c8f`)

Plan versions: v1 to v2. Events: EVT-002.
Final checkpoint: 2027-03-18 before, 2027-03-22 after (+4 calendar days).

| Module | Before (start - end) | After (start - end) | Change |
|---|---|---|---|
| MOD-002 Dimensional Data Modelling | 2027-01-04 - 2027-01-14 | 2027-01-04 - 2027-01-14 | unchanged |
| MOD-010 Stakeholder Communication for Engineers | 2027-01-15 - 2027-01-29 | 2027-01-15 - 2027-02-02 | moved +4 days |
| MOD-011 Engineering Leadership and Mentoring | 2027-02-03 - 2027-02-15 | 2027-02-05 - 2027-02-17 | moved +2 days |
| MOD-012 Technical Strategy and Roadmapping | 2027-02-16 - 2027-02-26 | 2027-02-18 - 2027-03-02 | moved +4 days |
| MOD-007 Observability and Monitoring Essentials | 2027-03-01 - 2027-03-09 | 2027-03-03 - 2027-03-11 | moved +2 days |
| MOD-013 Engineering Budgeting Basics | 2027-03-10 - 2027-03-16 | 2027-03-12 - 2027-03-18 | moved +2 days |



# 6. Versioning, observability, orchestration and drift

![Figure 4. Orchestration, evidence and drift triggers.](diagrams/04_orchestration_and_drift.png)

## 6.1 Versioning and reproducibility

`07_manifest.json` records the dataset, config, rules and code versions (for example `gates-v1.0+<hash>`, `plan-v1.0+<hash>`, feature set `FS-4969eecd`), the engines used and a SHA-256 for every output file. `uv.lock` pins the package set. Running the batch twice reproduces every file byte for byte except `timing.json` (wall-clock). Plan versions are append-only in OLTP, with timeline diffs and a plan lineage (`as_of`, catalogue hash, feature set, plan ruleset, run ID) on every plan.

## 6.2 Orchestration

`orchestrate/run_pipeline.py` runs Ingestion, Quality gates, Storage, Feature store, Plan and evaluation generation and the Schedule event listener in order, with stage-level logging, 3 retries with back-off for transient I/O and fail-fast otherwise (partial outputs are kept and the manifest is written with status `FAILED`). Modes: batch, on-demand, event, rollback, view, review, drift and retention. `orchestrate/airflow_dag.py` maps the same stages to an Airflow DAG with retries and an event-triggered DAG; **it was not executed here** because Airflow is not a project dependency.

## 6.3 Monitoring, drift and continual-learning triggers

| Trigger | Condition | Observed | Fired | Runs as | Action |
|---|---|---|---|---|---|
| T1_JD_DRIFT | change_fraction >= 0.20 | 0.7273 | yes | automatic | Re-gate and re-plan every employee on the changed JD (--mode drift runs --mode ondemand for each); the L&D partner reviews module coverage for the added skills; a new plan version needs a new sign-off |
| T2_NEW_STACK | target skill with current level 0 | 1 | yes | ld_partner | Check the catalogue covers the new skill; if a skill has no module, commission one |
| T3_SCHEDULE_SLIP | 2 or more work-load events moved it, with slip rate >= 0.50 or max slip >= 5 days | 0.8333 | no | manager | Recalibrate the weekly-hours baseline for that team or role and warn the manager; granted leave is excluded so the fairness rule is not touched |
| T4_DATA_QUALITY | quarantine rate >= 0.15 | 0.1429 | no | hr_admin | hr_admin reviews 02_quarantine_report.csv and fixes the source feed |
| T5_MODEL_READINESS | labelled outcomes >= 30 | 3 | no | ld_partner | Open a model review: offline backtest on point-in-time features, shadow mode beside the rules, promote only if skill lift improves and the parity gap stays <= 0.05, with human approval |

T5 status: BLOCKED: 3 of 30 labelled outcomes.

Only re-gating and re-planning run automatically (`--mode drift`); anything that changes a rule, a threshold or a learned model waits for a person. No learned model is trained today: rules and retrieval are used because only 3 labelled outcomes exist (T5 needs 30), and the labels store is kept closed to features so a model can later be backtested without leakage.

# 7. Tool choices, trade-offs and limitations


The brief leaves tools open but asks for each choice to be documented and justified. Versions are the ones pinned in `uv.lock`.

## 7.1 Choices

| Need | Tool (version) | Where | Why this tool | Production replacement |
|---|---|---|---|---|
| Language and data handling | Python 3.13, pandas 3.1, NumPy 2.5 | everywhere | the whole team can read and run it; the standard for tabular data work | unchanged; Spark for large volumes |
| Environment and reproducibility | uv + `uv.lock` + `.python-version` | project root, `.dev/` | one command rebuilds the exact package set on Windows, macOS and Linux; lockfile hashes make installs repeatable | unchanged, or a container image built from the lockfile |
| Raw zone (Bronze) | plain files + `manifest.jsonl` with SHA-256 | `s1_ingest/storage.py` | verbatim copies keep provenance; hashes prove what was ingested | object storage (S3 / ADLS) with immutability |
| Cleansed zone (Silver) | Parquet via pyarrow 26 | `common/stores.py` | typed, columnar, compressed; the standard lakehouse file format | Parquet / Delta / Iceberg on object storage |
| Analytical warehouse (OLAP) | DuckDB 2.0 | `common/stores.py` (Gold) | real SQL over columnar tables in one local file, with no server to install; fast point-in-time queries | Snowflake, BigQuery, Databricks SQL |
| Operational store (OLTP) | SQLite (Python standard library) | `common/oltp.py` | transactional, zero install; holds the identity map, plan versions, diffs, events and reviews | PostgreSQL with row-level security |
| Vector / document store | scikit-learn 1.9 TF-IDF (default) or truncated-SVD (LSA) embeddings, cosine similarity; stored as JSON + `.npz` (SciPy ships with scikit-learn) | `s1_ingest/vector.py` | deterministic and fully offline, no model download, no API cost; no pickle, so loading an index cannot run code | neural embeddings + pgvector / Azure AI Search, behind the same `search()` function |
| Schema validation | jsonschema 4.26 | `s2_quality/schemas.py` | declarative rules that reviewers can read; the same schemas validate events | Great Expectations or Soda |
| Configuration and registries | YAML (PyYAML 6.0) | `config.yaml`, `feature_registry.yaml`, `rbac_matrix.yaml`, `dpdp_controls.yaml` | human-readable, diff-friendly; policy lives in data, not code | a config service and data catalogue |
| Feature store | registry YAML + one shared `transforms.py` + DuckDB offline store + SQLite online store | `s3_features/` | shows the controls explicitly: one transform for both paths, point-in-time reads, metadata validation | Feast, or Databricks / SageMaker Feature Store |
| Orchestration | Python stage runner with retries, fail-fast and stage logs; Airflow DAG mapping (not executed) | `orchestrate/run_pipeline.py`, `orchestrate/airflow_dag.py` | every control is visible and testable; stages map one-to-one onto DAG tasks | Airflow or Prefect, with sensors for HR events |
| Event intake | JSON-lines events + idempotent listener | `s5_schedule/listener.py` | easy to replay and test; event IDs make re-delivery harmless | Kafka or Azure Event Grid topics per HR signal |
| Plan and rubric generation | rules + retrieval; no LLM in the scored path | `s4_plan/` | reproducible results and a plain explanation for every module; nothing generated is unverifiable | an LLM to draft rubric wording, with versioned prompts and human review |
| Logging and audit | JSON-lines logger + append-only audit log with content hashes | `common/logging.py` | machine-readable lineage; every line states its purpose (DPDP) | a central log platform with retention policies |
| Testing | pytest 9.2 (118 tests) | `tests/` | unit, regression and end-to-end checks, including reproducibility and marking-trap sweeps | the same suite in CI on every pull request |

## 7.2 Trade-offs we accepted

- **TF-IDF instead of embeddings.** We lose some semantic matching (synonyms the alias list does not cover), and gain determinism and zero cost. The search function is isolated, so it can be swapped without touching the planner.
- **Local files instead of services.** DuckDB, SQLite and Parquet run on a laptop with no setup. Concurrency and access control then come from the RBAC layer in code rather than the database. `storage.strict: true` refuses the CSV / SQLite fallbacks, so a run cannot silently degrade.
- **Rules instead of a learned ranking model.** No outcome data exists yet to train one fairly. Outcomes are kept in a restricted labels store so a model can be evaluated later without leaking into features.
- **A custom orchestrator instead of Airflow.** Less operational tooling (UI, scheduling), but one command runs everything and the tests cover every stage.


## Limitations that remain

- Skill lift is demonstrated on one employee (n = 1); it shows the measurement works, not a statistical result.
- The default retrieval is TF-IDF. The LSA backend is available but on this 29-document corpus it is not clearly better (for the query "learn how to run containers and cluster orchestration" TF-IDF ranked Apache Spark Performance Tuning first and LSA ranked Data Pipeline Foundations first; neither is clearly right), and its scores need their own similarity cut-off before it could become the default. A neural encoder or managed vector database is not installed or tested.
- The Airflow DAG is a reviewed mapping, not a tested one.
- DPDP citations were checked against the Gazette text of the Act and the Rules (G.S.R. 846(E)); the 90-day Bronze and 30-day quarantine retention periods are below the one-year minimum in Rules 6(1)(e) and 8(3) and need review. Notice text, consent records, a grievance contact and Silver erasure are design items, not code.
- Names that are not in `people.csv` (vendors, clients) are not masked; that needs NER.
- The frozen run in the repository and the numbers in this report were both produced with DuckDB and Parquet (no CSV/SQLite fallback).

# 8. Reproducing the results

```
uv sync
uv run python -m orchestrate.doctor
uv run python -m orchestrate.run_pipeline          # batch, writes runs/RUN-20270104-0900/
uv run python -m orchestrate.run_pipeline --mode drift
uv run python -m orchestrate.run_pipeline --mode retention --as-of 2027-06-01
uv run pytest                                       # 118 tests
```
