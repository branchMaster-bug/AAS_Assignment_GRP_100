# AAS Assignment 1: L&D data and feature pipeline (prototype)

An end-to-end, reproducible pipeline for an AI-enabled Learning and Development system. It:
- ingests synthetic HR, learning and schedule data;
- applies quality and privacy gates;
- stores the data in layers;
- builds features;
- drafts a development plan with rubrics for each employee;
- recalculates the timeline when the schedule changes.

**Every plan is a draft with status `PENDING_HUMAN_REVIEW`. The system never approves, promotes or fails anyone; people record sign-off and rubric scores (`--mode review`).**

All data is synthetic. The simulated "today" is `2027-01-04T09:00+05:30`, a logical clock: the code never reads the wall clock. The seed is 42.

## Design documents

- [`docs/CONOPS.md`](docs/CONOPS.md): concept of operations (brief Task 1): journeys, personas, human-AI posture, must-not-do boundaries with the code or test that enforces each, run modes, data-source map, success metrics.
- [`docs/Architecture_and_Pipeline_Report.pdf`](docs/Architecture_and_Pipeline_Report.pdf) (source: `docs/REPORT.md`, rebuilt by `python docs/build_report.py`): the full report with CONOPS, four architecture diagrams (`docs/diagrams/`), the DPDP control map and the feature metadata.
- [`docs/TOOLS.md`](docs/TOOLS.md): every tool choice with its justification, production replacement and accepted trade-offs.

## Run it

The environment is managed with [uv](https://docs.astral.sh/uv/):
- `pyproject.toml` declares the dependencies.
- `.python-version` pins Python 3.13.
- `uv.lock` pins every package version.

```
powershell -ExecutionPolicy Bypass -File .dev\setup.ps1     # Windows: installs uv if needed, syncs, checks, tests, runs
bash .dev/setup.sh                                          # macOS / Linux / WSL
```

Later, `bash .dev/update.sh` (or `.dev\update.ps1` on Windows) upgrades uv and every package, re-locks, and re-runs the checks and tests (see `.dev/README.md`).

Or by hand:

```
uv sync                                    # create .venv from uv.lock
uv run python -m orchestrate.doctor        # environment check (Parquet and DuckDB must be ready)
uv run python -m orchestrate.run_pipeline  # batch: all stages, writes runs/RUN-20270104-0900/
uv run pytest                              # 120 tests
```

`python data/make_synthetic.py` regenerates `data/synthetic/`. Change sample data there, not in the generated files.

### Modes

| Mode | Command (prefix `uv run python -m orchestrate.run_pipeline`) | What it does |
|---|---|---|
| batch | *(no flags)* | All stages, then every schedule event in received order. A reproducible reset: storage is rebuilt from the sources. |
| batch, Before state | `--no-events` | Plans at v1 only; events wait to be applied live. |
| on-demand | `--mode ondemand --employee EMP-001` | Re-reads the sources (a new Week-1 note, PoC brief or feedback), re-gates and regenerates that one plan. Plan history and applied events are kept; a new version is saved only if the plan changed. |
| event | `--mode event --event EVT-002` | Applies one schedule event: a new plan version plus a timeline diff. Idempotent. |
| rollback | `--mode rollback --employee EMP-002 --to-version 1` | A new version that copies an older one. Events applied after it are released, so they can be re-applied. |
| view | `--mode view --employee EMP-002 --role sme_assessor` | The plan as one role may see it (`s2_quality/rbac_matrix.yaml`, default deny). |
| review | `--mode review --employee EMP-002 --role manager --decision SIGNED_OFF` | Plan sign-off by a manager or L&D partner. |
| review | `--mode review --employee EMP-002 --role sme_assessor --module MOD-002 --scores 4,3,4,4` | Module assessment: one score per rubric criterion, by the module's named reviewer. The pass rule is applied. |
| drift | `--mode drift` | Acts on the automatic triggers in the batch run's `06_drift_report.json`: re-gates and re-plans every employee on a changed JD. Other triggers are listed for their owners in `10_drift_actions.json`. |
| retention | `--mode retention [--as-of 2027-06-01] [--apply]` | DPDP storage limitation: reports what the retention periods make due; `--apply` deletes due Bronze raw copies and quarantined records with one audit line each. |

Extra modes write to their own folder (`runs/RUN-20270104-0900-ONDEMAND`, `-EVENT`, `-ROLLBACK`, `-VIEW`, `-REVIEW`) unless you pass `--run-id`, so the frozen batch run is never changed. Add `--quiet` to stop log lines being echoed to the console.

The frozen run is in `runs/RUN-20270104-0900/`. Running the batch again reproduces every file byte for byte except `timing.json`, which holds wall-clock measurements and is deliberately left out of the `07_manifest.json` hashes.

## Demo walkthrough (about 5 minutes)

After a normal batch every event is already applied, so the live demo starts from the Before state in its own run folder:

```
uv run python -m orchestrate.run_pipeline --no-events --run-id DEMO
```

1. **Gates.** Show `runs/DEMO/02_quarantine_report.csv`: Case 4 is quarantined under G01, G02, G04 and G07. Then show `04_plan_summary.csv`: `NO_PLAN_QUARANTINED`.
2. **Plans.** Open `04_plan_CASE-2.md`: modules, dates, checkpoints, rubrics, named reviewers, the warning for the known release window (planned at 3 h/week), and the feedback conflict for human review.
3. **Live schedule change.** Run `--mode event --event EVT-002 --run-id DEMO` (a release crunch at 1.5 h/week). Show the APPLIED status with v1 to v2, then `05_diff_CASE-2.csv` and `05_plan_CASE-2_v2.md`. Run the same command again to show `DUPLICATE_IGNORED`.
4. **PoC deadline shift.** Run `--mode event --event EVT-003 --run-id DEMO`, then `--event EVT-004`. In `05_plan_CASE-3_v3.md` the deadline moves to 2027-03-12 and the risk is re-assessed.
5. **Role-based views.** Run `--mode view --employee EMP-002 --role sme_assessor --run-id DEMO` and `--role manager`. Compare the two `08_view_CASE-2_*.md` files: hidden warnings are counted, never shown.
6. **Human review.** Run `--mode review --employee EMP-002 --role manager --decision SIGNED_OFF --run-id DEMO`, then a module assessment with `--role sme_assessor --module MOD-002 --scores 4,3,4,4`. Wrong reviewers and wrong score counts are refused. See `09_reviews_CASE-2.json` and `audit.log`.
7. **Rollback.** Run `--mode rollback --employee EMP-002 --to-version 1 --run-id DEMO`. This creates v3 as a copy of v1; the history is untouched.

Then run the plain batch again to restore `storage/` to the frozen state. Delete `runs/DEMO` afterwards.

## Layout (one folder per stage)

| Folder | Task | What it does |
|---|---|---|
| `common/` | all | config, simulated clock, JSON-lines logger and audit log, contracts (dataclasses), capacity scheduler, storage adapters, OLTP store |
| `data/` | 2 | `make_synthetic.py` and the generated synthetic Cases 1-4, catalogues, feeds, outcome labels |
| `s1_ingest/` | 2 | parsers, Bronze copies and manifest, retry on the flaky feed, Gold and vector layers, OLTP identity map |
| `s2_quality/` | 2 | gate rules G00-G07, PII masking, RBAC matrix, DPDP control map, Silver tables |
| `s3_features/` | 3 | one shared `transforms.py`, feature registry (metadata store), offline and online stores, leakage and fairness checks |
| `s4_plan/` | 4 | gap to module retrieval (TF-IDF), prerequisite closure, topological order, rubrics, human review |
| `s5_schedule/` | 5 | schedule listener, forward-only recalculation, versioned timeline diffs, rollback |
| `orchestrate/` | 5 | pipeline driver, versioning and manifest, drift report, metrics, before/after summary |
| `tests/` | 6 | 120 pytest tests, including marking-trap sweeps and one regression test per review finding (`test_findings.py`) |
| `storage/`, `runs/` | | layers written by the last batch run, and the frozen run outputs |

## Storage layers

| Layer | Contents | Engine used here | Production mapping |
|---|---|---|---|
| Bronze | verbatim file copies, `manifest.jsonl` (SHA-256, source, parser version), `records.jsonl` | local files | object store |
| Silver | 16 cleansed, masked tables | Parquet (CSV fallback) | Parquet on object store |
| Gold / OLAP | 16 analytical tables + manifest | DuckDB (SQLite fallback) | warehouse |
| Vector | index over modules, rubrics, JDs, PoC briefs: TF-IDF (default) or dense LSA embeddings (`vector.backend` in `config.yaml`); pickle-free `index.json` + `.npz` | scikit-learn, NumPy, SciPy | vector database |
| OLTP | identity map, plans, versions, diffs, applied events, reviews, online features | SQLite | relational database |
| Labels | post-training scores and outcomes | separate CSV behind `open_labels()` | restricted store |

Feature code cannot open the labels store (`LeakageError`). Each run also scans `s3_features/` for any route to the labels and reports it in `03_leakage_check.json`.

## Quality gates

| Gate | Result | Trigger |
|---|---|---|
| G00 | quarantine | employee bundle held, because the profile or a required document was quarantined |
| G01 | quarantine | schema invalid (types, ranges), or an unknown `doc_type` |
| G02 | quarantine | mandatory field missing |
| G03 | quarantine | stale or non-latest JD or module version (older than 12 months, or not the latest) |
| G04 | quarantine | contradictory fields, or a prerequisite that is missing or cyclic |
| G05 | warn | feedback sources disagree by 2 or more levels on a skill (both go to human review) |
| G06 | warn | no usable schedule feed (missing or quarantined): fall back to 4 h/week and mark the plan provisional |
| G07 | mask or warn | PII found; masked to `[EMAIL] [PHONE] [AADHAAR] [PAN] [DOB] [ADDR] [NAME]` |

Case 4 is deliberately malformed. It appears in `02_quarantine_report.csv`; any quarantined employee is listed with `NO_PLAN_QUARANTINED`. Ingest names a missing CSV column, and reads Excel "CSV UTF-8" files that start with a byte-order mark.

## Privacy and identifiers

Outside Bronze and the OLTP identity map, employees appear only as a salted SHA-256 key (`EK-xxxxxxxxxxxx`). That covers Silver (including source file paths), quarantine file names and contents, run outputs, logs, audit lines and plan IDs (`tests/test_hardening.py`).

Raw PII is masked before Silver. Masking covers:
- Aadhaar numbers (first digit 2-9);
- full names in any case;
- first names of 3+ letters, case-sensitive.

Every `audit.log` line records a `purpose`: `ld_development_plan`, `ld_schedule_recalculation` or `ld_evaluation_and_sign_off`.

The salt in `config.yaml` is a synthetic value; a real deployment keeps it in a secret manager.

## Features and fairness

There are 17 features in `s3_features/feature_registry.yaml`, the metadata store: formula, sources, owner, fairness scope and leakage note for each. The registry is validated on every run.

Capacity features (leave, roster, calendar) are tagged `timeline_only`; fitment and gap features may not read schedule data.

Every run writes these checks:
- offline store vs online store vs recompute agreement;
- rows excluded by the `as_of` cut-off;
- a counterfactual test: changing only leave or roster data leaves every fitment feature unchanged;
- matched-pair parity across shift groups (limit 0.05).

**A failed fairness or leakage check stops the run before any plan is drafted.**

## Plans and schedule changes

- **Gaps:** gap = max(0, required - current); severity = gap x importance. Resume claims count at most level 2 until observed evidence exists.
- **Week-1 notes:** a level cue counts only within 4 words of the skill, and a negated sentence gives no level.
- **Retrieval:** top 5, minimum similarity 0.20. The module chosen is the closest sufficient level (tie: higher score, then lower ID). Prerequisites are pulled in unless existing evidence already meets them. Order is a topological sort in which a prerequisite inherits the severity of what depends on it.
- **Capacity:** burned down day by day in minutes, so a module that spans a disruption is charged at each day's rate. Leave days count as zero; cancelled, rejected or withdrawn leave is ignored. Known HIGH-load calendar windows (release, quarter close, PoC demo) are planned at 3 h/week from the first version. Checkpoint = 2 working days after the module ends.
- **Warnings:** feedback and Week-1 expectation conflicts are flagged on the plan for the reviewer.
- **Schedule events:** an event creates plan v(n+1).
  - Finished modules are frozen and shown as "planned complete".
  - An in-progress module keeps its start.
  - Nothing moves earlier.
  - Dependents start after the prerequisite's checkpoint.
  - A PoC deadline shift (`new_deadline`) moves the deadline and re-assesses the risk.
  - A backdated event (it starts before it was received) reduces the study time already counted and is flagged for the reviewer.
  - Events are idempotent.
  - Rollback creates a new version that copies an older one; history is never edited.
- **Sample events:** leave (EVT-001), release crunch (EVT-002), PoC load (EVT-003), PoC deadline shift (EVT-004), client travel (EVT-005).
- **Drift and continual-learning triggers** (`06_drift_report.json`, `triggers`): T1 JD change (automatic re-gate and re-plan), T2 new-stack skill (catalogue coverage check), T3 *recurring* schedule slippage (2 or more work-load events, approved leave excluded), T4 quarantine rate, T5 model readiness (30 labelled outcomes needed; 3 exist, so no model is trained). Each trigger states its condition, observed value, action, owner and whether it runs automatically.
- **Skill lift:** `06_metrics.json` reports post-training rubric score (rescaled 0-1) minus pre-training fitment, read from the restricted labels store by evaluation code only. One employee has a score, so it demonstrates the measurement rather than proving an effect.

## Where this deviates from, or interprets, the brief

- **Capacity maths:** the group plan's `ceil(hours / weekly capacity)` is wrong when capacity changes mid-module. A 12 h module that meets two weeks at 1.5 h/week and then 6 h/week does not take 8 weeks. The scheduler uses the day-level burn-down above; `tests/test_plan.py` shows the case.
- **Batch is a reset:** a batch run rebuilds `storage/`, including the OLTP plan history, so that it is reproducible. On-demand, event, review and rollback runs keep history. A production deployment keeps the OLTP store across batches and archives `runs/`.
- **No LMS feed:** "planned complete" means the planned end date has passed. The reviewer confirms completion at the checkpoint.
- **Event corrections:** a changed event is entered as a new event, or as a rollback followed by re-apply. Events reduce capacity; they never raise it above the baseline.
- **PoC deadline:** the deadline is the demo date given in the PoC brief. A "skills needed by" buffer is future work.
- **JD revisions:** an employee whose HRIS record still points at an old JD version is quarantined (G03, as the brief asks), so HRIS must be updated before the next run.
- **Project delivery history** (Case 2) is a structured PMO feed, `hr/project_history.csv`, ingested as observed evidence (source `PROJECT`).
- **Not covered:** names not in `people.csv` (vendors, clients) are not masked; that would need NER. The Airflow DAG in `orchestrate/airflow_dag.py` is a mapping that was not executed.
- **Extra outputs** beyond the fixed list: `02_storage_summary.json`, `02_gate_summary.json`, `02_rbac_matrix.csv`, `02_dpdp_controls.csv`, `03_gap_detail.csv`, `03_leakage_check.json`, `03_fairness_check.json`, `04_plan_summary.csv`, `06_metrics.json`, `06_drift_report.json`, `08_view_*.md`, `09_reviews_*.json` and `timing.json`.
- **Storage engines:** Parquet (Silver) and DuckDB (Gold) are the primary engines, verified end to end on Windows with Python 3.13. CSV and SQLite remain as automatic fallbacks; `storage.strict: true` turns the fallbacks off.
- **Retrieval:** TF-IDF is the default so that results are deterministic offline and the 0.20 cut-off stays calibrated. An LSA embedding backend is available (`vector.backend: lsa`) but needs its own cut-off and is not clearly better on this 29-document corpus. A neural encoder is not installed or tested; it replaces `search()` in `s1_ingest/vector.py`.

## Marking-trap checks (tests/test_compliance.py and friends)

The tests check that:
- there are no `print()` calls, no wall-clock reads and no absolute paths;
- no output contains raw PII or decision wording;
- outputs change when the input data change (nothing is hard-coded);
- two runs give identical hashes;
- Case 4 is visibly quarantined;
- every plan item has a complete rubric and a named reviewer role.
