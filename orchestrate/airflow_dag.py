# === orchestrate --- Owner: C --- contract v1 ===
"""Airflow DAG for the same stages as `run_pipeline.py` (production orchestration mapping).

Status: NOT executed in this prototype. Airflow is not a dependency of the project and was not installed when this file
was written, so the DAG is a reviewed mapping, not a tested one. The import is guarded so importing this module (and
the test suite) works without Airflow. Each task shells out to the same CLI the batch run uses, so retries, logging and
audit lines are identical; Airflow adds scheduling, a UI, per-task retries and sensors for HR events.

Stage order: ingest -> gates -> storage -> features -> plans -> schedule -> evidence (the batch pipeline runs them in
one process with the same order; the DAG documents where each becomes its own task once the stages persist their
hand-off through storage/, which they already do).
"""
from __future__ import annotations

STAGES = ["ingest", "gates", "storage", "features", "plans", "schedule", "evidence"]
SCHEDULE_BATCH = "30 2 * * *"            # nightly pre-joining preparation and promotion sweeps (02:30 IST)

try:                                      # pragma: no cover - Airflow is optional
    from datetime import datetime, timedelta

    from airflow import DAG
    from airflow.operators.bash import BashOperator
    from airflow.sensors.filesystem import FileSensor

    default_args = {"retries": 3, "retry_delay": timedelta(seconds=30), "retry_exponential_backoff": True,
                    "owner": "ld-platform"}
    with DAG("ld_pipeline_batch", start_date=datetime(2027, 1, 1), schedule=SCHEDULE_BATCH, catchup=False,
             default_args=default_args, tags=["ld", "dpdp"]) as dag:
        batch = BashOperator(task_id="batch_pipeline",
                             bash_command="uv run python -m orchestrate.run_pipeline --run-id {{ ds_nodash }}")
        drift = BashOperator(task_id="drift_actions",
                             bash_command="uv run python -m orchestrate.run_pipeline --mode drift --run-id {{ ds_nodash }}-DRIFT")
        retention = BashOperator(task_id="retention_report",
                                 bash_command="uv run python -m orchestrate.run_pipeline --mode retention --run-id {{ ds_nodash }}-RET")
        batch >> [drift, retention]
    with DAG("ld_schedule_event", start_date=datetime(2027, 1, 1), schedule=None, catchup=False,
             default_args=default_args, tags=["ld", "event"]) as event_dag:
        # Triggered per HR event (leave approved, release crunch, PoC deadline move) with conf={"event_id": "EVT-002"}.
        BashOperator(task_id="recalculate",
                     bash_command="uv run python -m orchestrate.run_pipeline --mode event --event {{ dag_run.conf['event_id'] }}")
except ImportError:                       # Airflow not installed: the constants above are still importable
    dag = event_dag = None
