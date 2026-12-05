# === common --- Owner: B --- contract v1 ===
"""Storage adapters: Silver tables, the Gold/OLAP engine, the labels guard, OLTP path helpers.

Silver is Parquet when pyarrow is importable, CSV otherwise.
Gold is DuckDB when importable, SQLite otherwise. Both take the same SQL and ISO-date strings.
The labels store (post-training scores, promotion / PoC outcomes) is opened only through
open_labels(), which refuses callers that are feature code.
"""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pandas as pd

from common.config import ROOT
from common.contracts import LeakageError

# --- table schemas (column -> type); every Silver table is declared here --------------------
SILVER_SCHEMA: dict[str, dict[str, str]] = {
    "employees": {"employee_key": "str", "case_id": "str", "track": "str", "role_title": "str",
                  "joining_date": "str", "current_jd_id": "str", "current_jd_version": "int",
                  "target_jd_id": "str", "target_jd_version": "int", "event_time": "str"},
    "skills": {"skill_id": "str", "name": "str", "category": "str", "aliases": "str"},
    "jd_skills": {"jd_id": "str", "version": "int", "effective_date": "str", "role_title": "str",
                  "skill_id": "str", "required_level": "int", "importance": "int", "is_latest": "int"},
    "modules": {"module_id": "str", "title": "str", "description": "str", "hours": "float",
                "rubric_template_id": "str", "rubric_version": "int", "reviewer_role": "str",
                "effective_date": "str"},
    "module_skills": {"module_id": "str", "skill_id": "str", "level_out": "int"},
    "module_prereqs": {"module_id": "str", "prereq_id": "str"},
    "rubrics": {"template_id": "str", "version": "int", "effective_date": "str", "task_type": "str",
                "task_template": "str", "criteria": "str", "reviewer_role": "str"},
    "evidence": {"employee_key": "str", "source": "str", "skill_id": "str", "rating": "float",
                 "polarity": "str", "event_time": "str", "record_id": "str"},
    "mentions": {"employee_key": "str", "doc_type": "str", "skill_id": "str", "label": "str",
                 "level": "int", "event_time": "str", "record_id": "str", "locator": "str"},
    "poc_targets": {"employee_key": "str", "skill_id": "str", "required_level": "int",
                    "importance": "int", "deadline": "str", "event_time": "str", "record_id": "str"},
    "documents": {"record_id": "str", "employee_key": "str", "doc_type": "str", "event_time": "str",
                  "sensitivity": "str", "source_system": "str", "source_file": "str",
                  "sha256": "str", "text": "str"},
    "leave": {"employee_key": "str", "start_date": "str", "end_date": "str", "leave_type": "str",
              "event_time": "str"},
    "shift": {"employee_key": "str", "shift_group": "str", "event_time": "str"},
    "calendar": {"employee_key": "str", "event_type": "str", "start_date": "str", "end_date": "str",
                 "load_level": "str", "event_time": "str"},
    "sched_feed": {"employee_key": "str", "feed_present": "int"},
    "events": {"event_id": "str", "employee_key": "str", "kind": "str", "start_date": "str",
               "end_date": "str", "hours_per_week": "float", "received_at": "str", "event_time": "str",
               "new_deadline": "str"},
}

_CAST = {"str": str, "int": int, "float": float}


def have(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def silver_format(cfg: dict) -> str:
    """Parquet is primary; CSV is the fallback. With storage.strict the fallback is an error."""
    f = cfg["storage"]["silver_format"]
    if f == "auto":
        if have("pyarrow"):
            return "parquet"
        if cfg["storage"].get("strict"):
            raise RuntimeError("storage.strict is on but pyarrow is not installed")
        return "csv"
    return f


def gold_engine(cfg: dict) -> str:
    """DuckDB is primary; SQLite is the fallback. With storage.strict the fallback is an error."""
    e = cfg["storage"]["gold_engine"]
    if e == "auto":
        if have("duckdb"):
            return "duckdb"
        if cfg["storage"].get("strict"):
            raise RuntimeError("storage.strict is on but duckdb is not installed")
        return "sqlite"
    return e


def storage_dir(cfg: dict) -> Path:
    return ROOT / cfg["paths"]["storage"]


def silver_dir(cfg: dict) -> Path:
    return storage_dir(cfg) / "silver"


def _normalise(df: pd.DataFrame, schema: dict[str, str]) -> pd.DataFrame:
    df = df.copy()
    for col, typ in schema.items():
        if col not in df.columns:
            df[col] = "" if typ == "str" else 0
        if typ == "str":
            df[col] = df[col].fillna("").astype(str)
        elif typ == "int":
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
        else:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0).astype(float)
    return df[list(schema)]


def write_table(cfg: dict, name: str, df: pd.DataFrame) -> Path:
    schema = SILVER_SCHEMA[name]
    df = _normalise(df, schema)
    df = df.sort_values(list(schema), kind="mergesort").reset_index(drop=True)
    d = silver_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    if silver_format(cfg) == "parquet":
        p = d / (name + ".parquet")
        df.to_parquet(p, index=False, engine="pyarrow")
    else:
        p = d / (name + ".csv")
        df.to_csv(p, index=False, lineterminator="\n")
    return p


def read_table(cfg: dict, name: str) -> pd.DataFrame:
    schema = SILVER_SCHEMA[name]
    d = silver_dir(cfg)
    pq, cs = d / (name + ".parquet"), d / (name + ".csv")
    if pq.exists():
        df = pd.read_parquet(pq)
    elif cs.exists():
        df = pd.read_csv(cs, dtype=str, keep_default_na=False)
    else:
        return _normalise(pd.DataFrame(columns=list(schema)), schema)
    return _normalise(df, schema)


# --- Gold / OLAP --------------------------------------------------------------------------
class Gold:
    """Thin adapter over DuckDB (preferred) or SQLite with one query interface."""

    def __init__(self, cfg: dict, create: bool = False):
        self.engine = gold_engine(cfg)
        self.shared = False
        d = storage_dir(cfg)
        d.mkdir(parents=True, exist_ok=True)
        self.path = d / ("gold.duckdb" if self.engine == "duckdb" else "gold.sqlite")
        if create:
            _close_shared_at(self.path)               # a rebuild must not leave a reader on the old file
        if create and self.path.exists():
            self.path.unlink()
        if self.engine == "duckdb":
            import duckdb  # imported lazily: optional dependency
            self.con = duckdb.connect(str(self.path))
        else:
            self.con = sqlite3.connect(str(self.path))

    def load(self, name: str, df: pd.DataFrame) -> None:
        if self.engine == "duckdb":
            self.con.register("_tmp_df", df)
            self.con.execute("CREATE OR REPLACE TABLE " + name + " AS SELECT * FROM _tmp_df")
            self.con.unregister("_tmp_df")
        else:
            df.to_sql(name, self.con, if_exists="replace", index=False)

    def query(self, sql: str, params: tuple = ()) -> pd.DataFrame:
        if self.engine == "duckdb":
            return self.con.execute(sql, list(params)).fetchdf()
        return pd.read_sql_query(sql, self.con, params=params)

    def close(self) -> None:
        if self.shared:                                  # owned by the run; released by close_shared_gold()
            return
        self._close()

    def _close(self) -> None:
        if self.engine == "sqlite":
            self.con.commit()
        self.con.close()


# One read connection per Gold file, shared by the readers of a run (feature loader, event listener).
# Opening DuckDB costs ~50 ms and a batch used to open it 19 times. The orchestrator releases it at the
# end of every run (releases_shared_gold), and Gold(create=True) releases it before rebuilding the file.
_SHARED_GOLD: dict[str, Gold] = {}


def shared_gold(cfg: dict) -> Gold:
    probe = storage_dir(cfg) / ("gold.duckdb" if gold_engine(cfg) == "duckdb" else "gold.sqlite")
    key = str(probe.resolve())
    g = _SHARED_GOLD.get(key)
    if g is None:
        g = Gold(cfg)
        g.shared = True
        _SHARED_GOLD[key] = g
    return g


def _close_shared_at(path: Path) -> None:
    g = _SHARED_GOLD.pop(str(Path(path).resolve()), None)
    if g is not None:
        g._close()


def close_shared_gold() -> None:
    for key in list(_SHARED_GOLD):
        _SHARED_GOLD.pop(key)._close()


def releases_shared_gold(fn):
    """Decorator for run entry points: the shared Gold connection never outlives the run."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        finally:
            close_shared_gold()
    return wrapper


# --- Labels store (outcomes) --------------------------------------------------------------
ALLOWED_LABEL_READERS = ("evaluation", "ingest_writer")


def labels_path(cfg: dict) -> Path:
    return storage_dir(cfg) / "labels" / "labels.csv"


def open_labels(caller: str, cfg: dict) -> Path:
    """Return the labels file path, but only for evaluation code. Features must never call this."""
    if caller not in ALLOWED_LABEL_READERS:
        raise LeakageError("caller '" + caller + "' may not read the labels store")
    return labels_path(cfg)


# --- OLTP ---------------------------------------------------------------------------------
def oltp_path(cfg: dict) -> Path:
    return storage_dir(cfg) / "oltp.sqlite"


def vector_dir(cfg: dict) -> Path:
    return storage_dir(cfg) / "vector"


def bronze_dir(cfg: dict) -> Path:
    return storage_dir(cfg) / "bronze"


def quarantine_dir(cfg: dict) -> Path:
    return storage_dir(cfg) / "quarantine"
