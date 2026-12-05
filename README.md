# AAS Assignment 1: L&D data and feature pipeline (prototype)

An end-to-end, reproducible pipeline for an AI-enabled Learning and Development system. It ingests synthetic HR, learning and schedule data, applies quality and privacy gates, stores it in layers, builds features, drafts a development plan with rubrics for each employee, and recalculates the timeline when the schedule changes. **Every plan is a draft with status `PENDING_HUMAN_REVIEW`; the system never approves, promotes or fails anyone.**

All data is synthetic. Simulated "today" is `2027-01-04T09:00+05:30` (a logical clock; the code never reads the wall clock). Seed is 42.

## Run it

The environment is managed with [uv](https://docs.astral.sh/uv/): `pyproject.toml` declares the dependencies, `.python-version` pins Python, and `uv.lock` (created by the first `uv sync`; commit it) pins every package version.

```
bash .dev/setup.sh                      # macOS / Linux / WSL: installs uv if needed, syncs, checks, tests, runs
powershell -ExecutionPolicy Bypass -File .dev\setup.ps1     # Windows
```

Later, `bash .dev/update.sh` upgrades uv and every package, re-locks, and re-runs the checks and tests (see `.dev/README.md`).

Or by hand:

```
uv sync                                    # create .venv from uv.lock
uv run python -m orchestrate.doctor        # environment check (Parquet and DuckDB must be ready)
uv run python -m orchestrate.run_pipeline  # batch: all stages, writes runs/RUN-20270104-0900/
uv run pytest                              # 75 tests
```

Other modes (they reuse the storage built by a batch run):

```
uv run python -m orchestrate.run_pipeline --no-events                          # "Before" state only
uv run python -m orchestrate.run_pipeline --mode ondemand --employee EMP-002   # features + plan for one employee
uv run python -m orchestrate.run_pipeline --mode event --event EVT-002         # apply one schedule event
uv run python -m orchestrate.run_pipeline --mode rollback --employee EMP-002 --to-version 1
```

Add `--quiet` to stop log lines being mirrored to the console. A frozen run is already in `runs/RUN-20270104-0900/`; running the batch again reproduces every file byte for byte except `timing.json` (wall-clock measurements, deliberately excluded from `07_manifest.json` hashes).

## Layout (one folder per stage)

| Folder | Task | What it does |
|---|---|---|
| `common/` | all | config, simulated clock, JSON-lines logger, contracts (dataclasses), capacity scheduler, storage adapters, OLTP store |
| `data/` | 2 | `make_synthetic.py` and the generated synthetic Cases 1-4, catalogues, feeds, outcome labels |
| `s1_ingest/` | 2 | parsers, Bronze copies and manifest, retry on the flaky feed, Gold and vector layers, OLTP identity map |
| `s2_quality/` | 2 | gate rules G00-G07, PII masking, RBAC matrix, DPDP control map, Silver tables |
| `s3_features/` | 3 | one shared `transforms.py`, feature registry (metadata store), offline and online stores, leakage and fairness checks |
| `s4_plan/` | 4 | gap to module retrieval (TF-IDF), prerequisite closure, topological order, rubrics |
| `s5_schedule/` | 5 | schedule listener, forward-only recalculation, versioned timeline diffs, rollback |
| `orchestrate/` | 5 | pipeline driver, versioning and manifest, drift report, metrics, before/after summary |
| `tests/` | 6 | 73 pytest tests, including marking-trap sweeps |
| `storage/`, `runs/` | | layers written by the last run, and the frozen run outputs |

## Storage layers

| Layer | Contents | Engine used here | Production mapping |
|---|---|---|---|
| Bronze | verbatim file copies, `manifest.jsonl` (SHA-256, source, parser version), `records.jsonl` | local files | object store |
| Silver | cleansed, masked tables | CSV (Parquet when `pyarrow` is importable) | Parquet on object store |
| Gold / OLAP | analytical tables | SQLite (DuckDB when importable) | warehouse |
| Vector | TF-IDF index over modules, rubrics, JDs, PoC briefs | scikit-learn, pickled | vector database |
| OLTP | identity map, plans, versions, diffs, online features | SQLite | relational database |
| Labels | post-training scores and outcomes | separate CSV behind `open_labels()` | restricted store |

Feature code cannot open the labels store (`LeakageError`); only evaluation code can.

## Quality gates

| Gate | Result | Trigger |
|---|---|---|
| G00 | quarantine | employee bundle held because the profile record was quarantined |
| G01 | quarantine | schema invalid (types, ranges) |
| G02 | quarantine | mandatory field missing |
| G03 | quarantine | stale or non-latest JD or module version (older than 12 months, or not the latest) |
| G04 | quarantine | contradictory fields, or a prerequisite that is missing or cyclic |
| G05 | warn | feedback sources disagree by 2 or more levels on a skill (both go to human review) |
| G06 | warn | no schedule feed: fall back to 4 h/week and mark the plan provisional |
| G07 | mask or warn | PII found; masked to `[EMAIL] [PHONE] [AADHAAR] [PAN] [DOB] [ADDR] [NAME]` |

Case 4 is deliberately malformed and shows up in `02_quarantine_report.csv` under G01, G02, G04 and G07. No plan is produced for it (`04_plan_summary.csv` says `NO_PLAN_QUARANTINED`).

## Privacy and identifiers

Outside Bronze and the OLTP identity map, employees appear only as a salted SHA-256 key (`EK-xxxxxxxxxxxx`). That covers Silver, run outputs, logs, audit lines and plan IDs. Raw PII is masked before Silver. The salt in `config.yaml` is a synthetic value; a real deployment keeps it in a secret manager.

## Features and fairness

17 features in `s3_features/feature_registry.yaml` (metadata store: formula, sources, owner, fairness scope, leakage note), validated on every run. Capacity features (leave, roster, calendar) are tagged `timeline_only`; fitment and gap features may not read schedule data. Checks written to every run: offline vs online store vs recompute agreement, rows excluded by the `as_of` cut-off, a counterfactual test (changing only leave or roster data leaves every fitment feature unchanged), and matched-pair parity across shift groups (limit 0.05).

## Plans and schedule changes

- Gaps = max(0, required - current); severity = gap x importance. Resume claims count at most level 2 until observed evidence exists.
- Retrieval: top 5, minimum similarity 0.20; the module chosen is the closest sufficient level (tie: higher score, then lower ID). Prerequisites are pulled in unless existing evidence already meets them; order is a topological sort in which a prerequisite inherits the severity of what depends on it.
- Capacity is burned down day by day in minutes, so a module that spans a disruption is charged at each day's rate. Leave days count as zero and are not working days. Checkpoint = 2 working days after the module ends.
- A schedule event creates plan v(n+1): finished modules are frozen, an in-progress module keeps its start, nothing moves earlier, dependents start after the prerequisite's checkpoint. Events are idempotent. Rollback creates a new version that copies an older one; history is never edited.

## Where this deviates from, or interprets, the brief

- **Capacity maths:** the group plan's `ceil(hours / weekly capacity)` is wrong when capacity changes mid-module (a 12 h module that meets two weeks at 1.5 h/week then 6 h/week does not take 8 weeks). The scheduler uses the day-level burn-down above; `tests/test_plan.py` shows the case.
- **Extra outputs** beyond the fixed list: `02_storage_summary.json`, `02_gate_summary.json`, `02_rbac_matrix.csv`, `02_dpdp_controls.csv`, `03_gap_detail.csv`, `03_leakage_check.json`, `03_fairness_check.json`, `04_plan_summary.csv`, `06_metrics.json`, `06_drift_report.json`, `timing.json`.
- **Plan relevance** is reported two ways: strict (module teaches a gap skill directly, 0.94 in the frozen run) and prerequisite-aware (1.0). The target of 0.9 is met by both.
- **Storage engines:** Parquet (Silver) and DuckDB (Gold) are the primary engines and were verified end to end on Windows (Python 3.13, pyarrow 26.0.1, duckdb 2.0.1): all 75 tests pass and the strict batch run completes. CSV and SQLite remain as automatic fallbacks (`storage.strict: true` turns the fallbacks off). The fallback run and the Parquet/DuckDB run give the same plan dates.
- TF-IDF retrieval is used instead of embeddings so results are deterministic offline; the search function is isolated in `s1_ingest/vector.py` so embeddings can replace it.

## Marking-trap checks (tests/test_compliance.py and friends)

No `print()` calls, no wall-clock reads, no absolute paths, no raw PII in any output, no decision wording in outputs, outputs change when the input data change (not hard-coded), two runs give identical hashes, Case 4 is visibly quarantined, every plan item has a complete rubric and a named reviewer role.
