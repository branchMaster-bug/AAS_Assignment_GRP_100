# === orchestrate --- Owner: C --- contract v1 ===
"""Environment check: python, packages, engines in use, and a real round-trip through each engine.

    python -m orchestrate.doctor
Exit code 0 only when the primary engines (Parquet, DuckDB) are installed and working.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REQUIRED = ["pandas", "numpy", "sklearn", "yaml", "jsonschema", "pytest"]
PRIMARY = ["pyarrow", "duckdb"]


def _have(mod: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(mod) is not None


def _roundtrip() -> list:
    import pandas as pd
    out = []
    df = pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})
    with tempfile.TemporaryDirectory() as d:
        if _have("pyarrow"):
            p = Path(d) / "t.parquet"
            df.to_parquet(p, index=False)
            out.append(("parquet round-trip", pd.read_parquet(p).equals(df)))
        if _have("duckdb"):
            import duckdb
            con = duckdb.connect(str(Path(d) / "t.duckdb"))
            con.register("df", df)
            con.execute("CREATE TABLE t AS SELECT * FROM df")
            n = con.execute("SELECT COUNT(*) FROM t WHERE b >= ?", [1]).fetchone()[0]
            con.close()
            out.append(("duckdb query", n == 2))
    return out


def main() -> int:
    w = sys.stdout.write
    ok = sys.version_info >= (3, 11)
    w("python      %s %s\n" % (sys.version.split()[0], "ok" if ok else "NEEDS 3.11+"))
    for m in REQUIRED + PRIMARY:
        h = _have(m)
        if m in REQUIRED:
            ok = ok and h
        w("%-11s %s\n" % (m, "installed" if h else "MISSING"))
    primary_ok = all(_have(m) for m in PRIMARY)
    for name, good in _roundtrip():
        w("%-18s %s\n" % (name, "ok" if good else "FAILED"))
        primary_ok = primary_ok and good
    from common.config import load_config
    from common.stores import gold_engine, silver_format
    cfg = load_config({"storage": {"strict": False}})
    w("silver will use %s, gold will use %s\n" % (silver_format(cfg), gold_engine(cfg)))
    w("RESULT: %s\n" % ("primary engines ready" if ok and primary_ok else "fallback engines in use or setup incomplete"))
    return 0 if ok and primary_ok else 1


if __name__ == "__main__":
    sys.exit(main())
