# === s3_features --- Owner: D --- contract v1 ===
"""Feature registry loader and validator (the guard against leakage and unfair inputs)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from common.contracts import StageError
from common.stores import SILVER_SCHEMA

REGISTRY_PATH = Path(__file__).resolve().parent / "feature_registry.yaml"
SCHEDULE_TABLES = {"leave", "shift", "calendar", "sched_feed", "events"}
FORBIDDEN_SOURCES = {"labels", "outcomes", "labels_store"}
FAIRNESS_SCOPES = {"fitment", "timeline_only"}


def load_registry(path: Path | None = None) -> dict:
    return yaml.safe_load(Path(path or REGISTRY_PATH).read_text(encoding="utf-8"))


def feature_set_version(path: Path | None = None) -> str:
    return "FS-" + hashlib.sha256(Path(path or REGISTRY_PATH).read_bytes()).hexdigest()[:8]


def validate_registry(reg: dict, computed_names: list[str]) -> list[str]:
    """Return a list of violations (empty = valid)."""
    problems = []
    names = [f["name"] for f in reg["features"]]
    if sorted(names) != sorted(computed_names):
        problems.append("registry names differ from computed features: %s" % sorted(set(names) ^ set(computed_names)))
    for f in reg["features"]:
        src = set(f["sources"])
        if src & FORBIDDEN_SOURCES:
            problems.append("%s reads an outcome source %s" % (f["name"], sorted(src & FORBIDDEN_SOURCES)))
        unknown = src - set(SILVER_SCHEMA)
        if unknown:
            problems.append("%s has unknown source tables %s" % (f["name"], sorted(unknown)))
        if f["fairness_scope"] not in FAIRNESS_SCOPES:
            problems.append("%s has invalid fairness_scope" % f["name"])
        if src & SCHEDULE_TABLES and f["fairness_scope"] != "timeline_only":
            problems.append("%s uses schedule data but is not timeline_only" % f["name"])
        if f["fairness_scope"] == "fitment" and src & SCHEDULE_TABLES:
            problems.append("%s is fitment-scoped but reads schedule data" % f["name"])
        for k in ("group", "formula", "owner", "leakage_note"):
            if not f.get(k):
                problems.append("%s lacks %s" % (f["name"], k))
    return problems


def assert_valid(reg: dict, computed_names: list[str]) -> None:
    problems = validate_registry(reg, computed_names)
    if problems:
        raise StageError("feature registry invalid: " + "; ".join(problems))
