# === s2_quality --- Owner: C --- contract v1 ===
"""DPDP storage limitation: retention report and purge (Act s.8(7) and Rule 8, applied to design values in config).

Layers and periods (config `retention`): Bronze raw copies 90 days, quarantined records 30 days, Silver rows 12 months.
`retention_report` is read-only and runs in every batch (02_retention_report.csv). `apply_retention` deletes what is
due from Bronze raw and the quarantine folder and writes one audit line per object; it never edits plans or the audit
log. Silver Parquet is immutable by design, so due Silver rows are reported for a rebuild rather than edited in place.
Ages use the logical clock, so the result is reproducible.
"""
from __future__ import annotations

import json
from datetime import date

import pandas as pd

from common.clock import add_months, parse_date
from common.stores import bronze_dir, quarantine_dir, read_table
from common.util import pseudonymise, read_jsonl

SILVER_TIMED = ("evidence", "mentions", "leave", "calendar", "events", "documents")


def _age_days(since: date, as_of: date) -> int:
    return (as_of - since).days


def retention_report(cfg: dict, as_of: date) -> list:
    r = cfg["retention"]
    rows = []
    for m in read_jsonl(bronze_dir(cfg) / "manifest.jsonl"):
        since = parse_date(m["ingested_at"][:10])
        age = _age_days(since, as_of)
        rows.append({"layer": "bronze", "object": pseudonymise(m["object_uri"], cfg), "since": since.isoformat(),
                     "age_days": age, "limit": "%d days" % int(r["bronze_days"]),
                     "action": "PURGE_DUE" if age > int(r["bronze_days"]) else "RETAIN"})
    qd = quarantine_dir(cfg)
    for f in sorted(qd.glob("*.json")) if qd.exists() else []:
        since = parse_date(json.loads(f.read_text(encoding="utf-8")).get("quarantined_on", as_of.isoformat()))
        age = _age_days(since, as_of)
        rows.append({"layer": "quarantine", "object": f.name, "since": since.isoformat(), "age_days": age,
                     "limit": "%d days" % int(r["quarantine_days"]),
                     "action": "PURGE_DUE" if age > int(r["quarantine_days"]) else "RETAIN"})
    cutoff = add_months(as_of, -int(r["silver_months"]))
    for t in SILVER_TIMED:
        df = read_table(cfg, t)
        if df.empty:
            continue
        due = int((pd.to_datetime(df["event_time"], errors="coerce").dt.date < cutoff).sum())
        rows.append({"layer": "silver", "object": t, "since": str(df["event_time"].min()),
                     "age_days": _age_days(parse_date(str(df["event_time"].min())), as_of),
                     "limit": "%d months" % int(r["silver_months"]),
                     "action": ("REBUILD_DUE (%d row(s) older than the limit)" % due) if due else "RETAIN"})
    return rows


def apply_retention(cfg: dict, as_of: date, lg=None) -> dict:
    """Delete due Bronze raw copies and quarantined records. Returns what was removed."""
    removed = {"bronze": [], "quarantine": []}
    due = [x for x in retention_report(cfg, as_of) if x["action"] == "PURGE_DUE"]
    for x in due:
        if x["layer"] == "quarantine":
            path = quarantine_dir(cfg) / x["object"]
        elif x["layer"] == "bronze":
            path = None
            for m in read_jsonl(bronze_dir(cfg) / "manifest.jsonl"):
                if pseudonymise(m["object_uri"], cfg) == x["object"]:
                    path = bronze_dir(cfg) / m["object_uri"]
        else:
            continue
        if path is not None and path.exists():
            path.unlink()
            removed[x["layer"]].append(x["object"])
            if lg:
                lg.audit("retention", "RETENTION_PURGE", x["object"], "", "layer=%s age_days=%d" % (x["layer"], x["age_days"]))
    return removed
