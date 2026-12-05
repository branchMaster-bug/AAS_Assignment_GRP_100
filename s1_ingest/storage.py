# === s1_ingest --- Owner: B --- contract v1 ===
"""Materialise the serving layers from Silver: Gold/OLAP, Vector, OLTP (with the identity map).

Layer map (Report section 3):
  Bronze  raw copies + manifest             storage/bronze/
  Silver  cleansed, masked tables           storage/silver/            (Parquet, or CSV fallback)
  Gold    analytical warehouse              storage/gold.duckdb        (DuckDB, or SQLite fallback)
  Vector  TF-IDF index                      storage/vector/
  OLTP    active plans, timelines, features storage/oltp.sqlite
"""
from __future__ import annotations

import pandas as pd

from common import oltp
from common.contracts import StageResult
from common.logging import get_logger
from common.stores import (SILVER_SCHEMA, Gold, bronze_dir, gold_engine, read_table, silver_format)
from common.util import employee_key, read_jsonl, write_json
from s1_ingest.vector import build_index

STAGE = "s1_ingest"


def materialize(run_id: str, cfg: dict, keep_history: bool = False) -> StageResult:
    """Rebuild Gold, Vector and the OLTP identity map from Silver. keep_history=True (on-demand) keeps
    plans, versions, diffs, applied events and reviews; batch runs start them fresh."""
    lg = get_logger(run_id)
    lg.log(STAGE, "INFO", "materialize_start", "", "gold=%s silver=%s" % (gold_engine(cfg), silver_format(cfg)))
    gold = Gold(cfg, create=True)
    counts = {}
    for name in SILVER_SCHEMA:
        df = read_table(cfg, name)
        gold.load(name, df)
        counts[name] = len(df)
    manifest = pd.DataFrame(read_jsonl(bronze_dir(cfg) / "manifest.jsonl"))
    gold.load("manifest", manifest[["object_id", "object_uri", "layer", "category", "source_file", "source_system",
                                    "sha256", "size_bytes", "parser_version", "run_id"]])
    counts["manifest"] = len(manifest)
    gold.close()

    vec = build_index(cfg)

    con = oltp.connect(cfg)
    con.executescript("DROP TABLE IF EXISTS identity_map; DROP TABLE IF EXISTS online_features;"
                      "DROP TABLE IF EXISTS online_gaps;")
    if not keep_history:
        con.executescript("DROP TABLE IF EXISTS plans; DROP TABLE IF EXISTS plan_items; DROP TABLE IF EXISTS reviews;"
                          "DROP TABLE IF EXISTS timeline_diffs; DROP TABLE IF EXISTS events_applied;")
    oltp.init_schema(con)
    emp = read_table(cfg, "employees")
    key_to_raw = {}
    for r in read_jsonl(bronze_dir(cfg) / "records.jsonl"):
        if r["doc_type"] == "profile":
            key_to_raw[employee_key(r["employee_id"], cfg)] = r["employee_id"]
    rows = [{"employee_key": r.employee_key, "employee_id": key_to_raw[r.employee_key],
             "case_id": r.case_id, "track": r.track} for _, r in emp.iterrows()]
    oltp.put_identity(con, sorted(rows, key=lambda x: x["employee_id"]))
    con.close()

    summary = {"layers": {
        "bronze": {"location": "storage/bronze", "format": "verbatim files + manifest.jsonl + records.jsonl"},
        "silver": {"location": "storage/silver", "format": silver_format(cfg), "tables": counts},
        "gold_olap": {"location": "storage/gold", "engine": gold_engine(cfg), "tables": len(counts)},
        "vector": {"location": "storage/vector", "engine": "tfidf-sklearn", **vec},
        "oltp": {"location": "storage/oltp.sqlite", "engine": "sqlite", "identity_rows": len(rows)}}}
    write_json(lg.run_dir / "02_storage_summary.json", summary)
    lg.log(STAGE, "INFO", "materialize_end", "", "silver tables=%d vector docs=%d employees=%d" % (
        len(counts), vec["documents"], len(rows)))
    return StageResult("s1_materialize", run_id, True, len(counts), len(counts), 0, 0, ["02_storage_summary.json"])
