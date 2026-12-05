# === common --- Owner: A --- contract v1 ===
"""Configuration loader. All paths, thresholds and the simulated clock live in config.yaml."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _deep_update(base: dict, upd: dict) -> dict:
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v
    return base


def load_config(overrides: dict | None = None, path: str | Path | None = None) -> dict:
    p = Path(path) if path else ROOT / "common" / "config.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    if overrides:
        _deep_update(cfg, copy.deepcopy(overrides))
    return cfg


def path_of(cfg: dict, key: str) -> Path:
    """Resolve cfg['paths'][key]; relative paths are taken from the prototype root."""
    return ROOT / cfg["paths"][key]


def run_id_of(cfg: dict) -> str:
    rid = cfg["run"]["run_id"]
    if rid != "auto":
        return rid
    s = cfg["sim_now"]          # e.g. 2027-01-04T09:00:00+05:30
    return "RUN-" + s[0:4] + s[5:7] + s[8:10] + "-" + s[11:13] + s[14:16]
