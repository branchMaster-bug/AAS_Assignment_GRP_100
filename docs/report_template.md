---
title: "Architecture & Pipeline Report"
subtitle: "AI-Enabled L&D Competency, Onboarding & Career Progression System: Architecting AI Systems, Assignment I (Group 100)"
---

# Summary

This report describes and evidences an end-to-end, governed data and feature pipeline that drafts personalised learning plans for three employee transitions (new-hire onboarding, internal promotion, work-stack or PoC shift), attaches objective evaluation criteria to every module, and recalculates timelines when a work-schedule event arrives. **The system recommends and drafts; people decide.** Every plan is `PENDING_HUMAN_REVIEW`.

All numbers below come from the frozen batch run `RUN-20270104-0900` (logical date 2027-01-04, seed 42) and the repository tests. All data is synthetic. The prototype is Python (pandas, scikit-learn, DuckDB, Parquet, SQLite); every tool choice is justified in section 7.

{{RESULTS}}

# 1. Concept of Operations (CONOPS) and problem framing

{{FIG:01_context_and_flows|Figure 1. System context: sources, pipeline, people. Solid arrows are data; dashed amber arrows are human decisions.}}

{{CONOPS}}

# 2. Data ingestion and multi-layer storage

{{FIG:02_storage_and_ingestion|Figure 2. Ingestion flow and storage layout.}}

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

{{GATE_RESULTS}}

## 3.2 Privacy, RBAC and DPDP

Outside Bronze and the OLTP identity map an employee appears only as a salted SHA-256 key (`EK-xxxxxxxxxxxx`): in Silver tables **including source file paths**, quarantine file names and contents, run outputs, logs and plan IDs. Raw PII is masked before Silver. Role access is default-deny:

{{RBAC_TABLE}}

Interview comments are visible to the manager and HR only; 360 comments and promotion-committee inputs are never visible to the manager; leave and calendar detail are visible to the employee (and HR for leave) but not to managers, L&D or SME assessors.

**DPDP Act 2023 control map.** `Enforcement` states what the code enforces and what is documented design only. Section and rule numbers were cross-checked against published summaries of the Act and the DPDP Rules 2025 and should be verified against the gazette text before submission; the Rules phase most duties in from 13 May 2027.

{{DPDP_TABLE}}

# 4. Feature engineering and unified feature store

{{FIG:03_features_plan_schedule|Figure 3. Shared feature logic, safeguards, plan generation and event-driven recalculation.}}

One `transforms.py` computes features for both the offline store (DuckDB / CSV) and the online store (SQLite); `feature_registry.yaml` is the metadata registry and is validated on every run (names must match the code, no source may be an outcome table, schedule sources force `timeline_only`, fitment-scoped features may not read schedule data).

## 4.1 Safeguards

| Risk | Safeguard | Evidence |
|---|---|---|
| Training-serving skew | one shared transform; offline = online = recompute check | `03_online_vs_offline_check.csv`: 0 mismatches in 51 values |
| Data leakage | labels store closed to feature code (`LeakageError`); point-in-time filter `event_time <= as_of`; static scan of `s3_features/` for any route to labels | `03_leakage_check.json`: pass; 1 evidence and 3 mention rows after `as_of` excluded |
| Fairness bias | capacity features are `timeline_only`; counterfactual test (changing only leave, roster or calendar leaves every fitment feature unchanged); matched-pair parity across shift groups | `03_fairness_check.json`: max change 0.0; parity gap 0.0 (limit 0.05). A failed check stops the run before any plan |

## 4.2 Feature metadata

{{FEATURE_TABLE}}

# 5. Customised plan, evaluation criteria and dynamic schedule engine

**Plan logic.** Gap = max(0, required - current); severity = gap x importance. Resume claims count at most level 2 until observed evidence exists. Modules are retrieved from the vector index (top 5, similarity at least 0.20, closest sufficient level), prerequisites are pulled in unless existing evidence meets them, and order is a topological sort where a prerequisite inherits the severity of what depends on it. Capacity is burned down day by day in minutes: leave days count as zero, known HIGH-load windows (release, quarter close, PoC demo) are planned at 3 h/week, and the checkpoint is 2 working days after a module ends.

**Evaluation criteria.** Every module has a hands-on task or demo, 3 to 5 criteria scored 1 to 5, a pass rule (mean at least 3.5, no criterion below 3) and a named reviewer role. Only the named reviewer can score a module and exactly one score per criterion is required.

**Event-driven recalculation.** An event creates plan v(n+1) and a timeline diff. Finished modules are frozen, in-progress modules keep their start, nothing moves earlier, dependants start after the prerequisite's checkpoint, events are idempotent, and rollback creates a new version that copies an older one. Verified independently for this report: across all plan versions (v1 to v3 for the three cases) there are 16 prerequisite edges and none is violated.

{{BEFORE_AFTER}}

# 6. Versioning, observability, orchestration and drift

{{FIG:04_orchestration_and_drift|Figure 4. Orchestration, evidence and drift triggers.}}

## 6.1 Versioning and reproducibility

`07_manifest.json` records the dataset, config, rules and code versions (for example `gates-v1.0+<hash>`, `plan-v1.0+<hash>`, feature set `FS-4969eecd`), the engines used and a SHA-256 for every output file. `uv.lock` pins the package set. Running the batch twice reproduces every file byte for byte except `timing.json` (wall-clock). Plan versions are append-only in OLTP, with timeline diffs and a plan lineage (`as_of`, catalogue hash, feature set, plan ruleset, run ID) on every plan.

## 6.2 Orchestration

`orchestrate/run_pipeline.py` runs Ingestion, Quality gates, Storage, Feature store, Plan and evaluation generation and the Schedule event listener in order, with stage-level logging, 3 retries with back-off for transient I/O and fail-fast otherwise (partial outputs are kept and the manifest is written with status `FAILED`). Modes: batch, on-demand, event, rollback, view, review, drift and retention. `orchestrate/airflow_dag.py` maps the same stages to an Airflow DAG with retries and an event-triggered DAG; **it was not executed here** because Airflow is not a project dependency.

## 6.3 Monitoring, drift and continual-learning triggers

{{DRIFT_TABLE}}

Only re-gating and re-planning run automatically (`--mode drift`); anything that changes a rule, a threshold or a learned model waits for a person. No learned model is trained today: rules and retrieval are used because only 3 labelled outcomes exist (T5 needs 30), and the labels store is kept closed to features so a model can later be backtested without leakage.

# 7. Tool choices, trade-offs and limitations

{{TOOLS}}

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
