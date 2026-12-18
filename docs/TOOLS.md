# Tool choices and justification

The brief leaves tools open but asks for each choice to be documented and justified. Versions are the ones pinned in `uv.lock`.

## Choices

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

## Trade-offs we accepted

- **TF-IDF instead of embeddings.** We lose some semantic matching (synonyms the alias list does not cover), and gain determinism and zero cost. The search function is isolated, so it can be swapped without touching the planner.
- **Local files instead of services.** DuckDB, SQLite and Parquet run on a laptop with no setup. Concurrency and access control then come from the RBAC layer in code rather than the database. `storage.strict: true` refuses the CSV / SQLite fallbacks, so a run cannot silently degrade.
- **Rules instead of a learned ranking model.** No outcome data exists yet to train one fairly. Outcomes are kept in a restricted labels store so a model can be evaluated later without leaking into features.
- **A custom orchestrator instead of Airflow.** Less operational tooling (UI, scheduling), but one command runs everything and the tests cover every stage.
