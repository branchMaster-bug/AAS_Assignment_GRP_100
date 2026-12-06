# === orchestrate --- Owner: C --- contract v1 ===
"""Dataset / config / rule hashes and the run manifest (07_manifest.json)."""
from __future__ import annotations

import platform
from pathlib import Path

import pandas as pd
import sklearn
import yaml

from common import oltp
from common.config import ROOT
from common.stores import gold_engine, silver_format
from common.util import sha256_file, sha256_obj, write_json
from s3_features.registry import feature_set_version

NON_HASHED = {"timing.json", "07_manifest.json"}


def _tree_hash(paths: list, base: Path = ROOT) -> str:
    return sha256_obj([[p.relative_to(base).as_posix(), sha256_file(p)] for p in sorted(paths)])[:16]


def dataset_version(cfg: dict) -> str:
    base = ROOT / cfg["paths"]["data"]
    return "DS-" + _tree_hash([p for p in base.rglob("*") if p.is_file()], base)


def config_version(cfg: dict) -> str:
    keep = {k: v for k, v in cfg.items() if k not in ("paths", "logging", "chaos")}
    return "CFG-" + sha256_obj(keep)[:12]


def rule_versions(cfg: dict) -> dict:
    def h(*rel: str) -> str:
        return _tree_hash([ROOT / r for r in rel])
    return {
        "gates": "%s+%s" % (cfg["gates"]["ruleset_version"], h("s2_quality/gates.py", "s2_quality/schemas.py", "s2_quality/pii.py",
                                                              "s2_quality/rbac_matrix.yaml", "s2_quality/dpdp_controls.yaml")),
        "features": "%s+%s" % (feature_set_version(), h("s3_features/transforms.py", "s3_features/feature_registry.yaml")),
        "plan": "%s+%s" % (cfg["plan"]["ruleset_version"], h("s4_plan/planner.py", "s4_plan/rubric.py", "common/capacity.py")),
        "schedule": h("s5_schedule/recalc.py", "s5_schedule/listener.py"),
    }


_SKIP_DIRS = ("__pycache__", "runs", "storage", "docs")


def _skipped(name: str) -> bool:
    return name.startswith(".") or name in _SKIP_DIRS


def code_version() -> str:
    """Hash of the project's own Python files (never the virtual environment or generated folders).
    Excluded folders are pruned before they are walked: a full rglob would visit every file in .venv."""
    files = [p for p in ROOT.glob("*.py") if p.is_file()]
    for top in ROOT.iterdir():
        if top.is_dir() and not _skipped(top.name):
            files += [p for p in top.rglob("*.py")
                      if not any(_skipped(x) for x in p.relative_to(ROOT).parts[:-1])]
    return "CODE-" + _tree_hash(files)


def build_manifest(run_id: str, cfg: dict, run_dir: Path, mode: str, status: str, stages: list,
                   failed_stage: str = "", error: str = "") -> dict:
    arts = []
    for p in sorted(run_dir.iterdir()):
        if p.is_file() and p.name not in NON_HASHED:
            arts.append({"file": p.name, "sha256": sha256_file(p), "bytes": p.stat().st_size})
    plans = []
    op = ROOT / cfg["paths"]["storage"] / "oltp.sqlite"
    try:
        con = oltp.connect(cfg)
        for pid in oltp.plan_ids(con):
            for r in con.execute("SELECT version, approval, event_id FROM plans WHERE plan_id=? ORDER BY version", (pid,)):
                plans.append({"plan_id": pid, "version": r["version"], "approval": r["approval"], "event": r["event_id"]})
        con.close()
    except Exception:       # manifest must still be written for a failed run
        plans = []
    man = {"run_id": run_id, "mode": mode, "status": status, "failed_stage": failed_stage, "error": error,
           "sim_now": cfg["sim_now"], "seed": cfg["seed"],
           "versions": {"dataset": dataset_version(cfg), "config": config_version(cfg), "rules": rule_versions(cfg),
                        "code": code_version(), "parser": cfg["ingest"]["parser_version"]},
           "engines": {"silver": silver_format(cfg), "gold": gold_engine(cfg)},
           "environment": {"python": platform.python_version(), "pandas": pd.__version__, "sklearn": sklearn.__version__,
                           "pyyaml": yaml.__version__},
           "stages": stages, "plans": plans, "artefacts": arts,
           "note": "timing.json is excluded from hashes (wall-clock measurements)."}
    write_json(run_dir / "07_manifest.json", man)
    return man
