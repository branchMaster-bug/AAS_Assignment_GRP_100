"""Marking traps: static scans of the code and sweeps over the produced files."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {"__pycache__", "runs", "storage", "docs"}


def _ours(p: Path) -> bool:
    """Project files only: no virtual environment, no hidden folders, no generated folders."""
    rel = p.relative_to(ROOT).parts
    return not any(part.startswith(".") or part in SKIP_DIRS for part in rel[:-1])


CODE = [p for p in ROOT.rglob("*.py") if _ours(p) and p.name != "test_compliance.py"]
TEXT_SUFFIXES = {".csv", ".json", ".md", ".log", ".jsonl", ".txt", ".yaml"}


def test_no_print_calls():
    bad = [p.name for p in CODE if re.search(r"(?<![\w.])print\(", p.read_text(encoding="utf-8"))]
    assert bad == []


def test_no_wall_clock_in_logic():
    pat = re.compile(r"datetime\.now\(|date\.today\(|utcnow\(|time\.time\(|time\.strftime\(")
    bad = [p.name for p in CODE if pat.search(p.read_text(encoding="utf-8"))]
    assert bad == []


def test_no_absolute_or_machine_specific_paths():
    pat = re.compile(r"(?<![\w])(/home/|/tmp/|/Users/|[A-Z]:\\\\)")
    files = CODE + [p for p in ROOT.rglob("*") if p.suffix in (".yaml", ".md") and p.is_file() and _ours(p)]
    bad = [p.name for p in files if p.is_file() and pat.search(p.read_text(encoding="utf-8"))]
    assert bad == []


def test_forbidden_decision_words_absent_from_outputs(batch):
    pat = re.compile(r"approved|promoted|probation failed", re.I)
    bad = []
    for p in sorted(batch["run_dir"].iterdir()):
        if p.is_file() and p.suffix in TEXT_SUFFIXES and pat.search(p.read_text(encoding="utf-8")):
            bad.append(p.name)
    assert bad == []


def test_seed_and_sim_clock_come_from_config():
    import yaml
    cfg = yaml.safe_load((ROOT / "common" / "config.yaml").read_text())
    assert cfg["seed"] == 42 and cfg["sim_now"].startswith("2027-01-04T09:00")


def test_no_secrets_or_real_looking_credentials():
    pat = re.compile(r"(api[_-]?key|secret|password)\s*[:=]\s*['\"][^'\"]{6,}", re.I)
    bad = [p.name for p in CODE if pat.search(p.read_text(encoding="utf-8"))]
    assert bad == []


def test_every_python_module_declares_owner_and_contract():
    missing = [str(p.relative_to(ROOT)) for p in CODE
               if p.name != "__init__.py" and p.stat().st_size and "Owner:" not in p.read_text(encoding="utf-8")[:200]
               and p.parent.name != "tests" and p.name != "make_synthetic.py"]
    assert missing == []


def test_strict_mode_refuses_fallbacks_when_primary_engines_are_missing():
    import pytest
    from common.config import load_config
    from common.stores import have, gold_engine, silver_format
    cfg = load_config({"storage": {"strict": True}})
    if have("pyarrow") and have("duckdb"):
        assert silver_format(cfg) == "parquet" and gold_engine(cfg) == "duckdb"
    else:
        with pytest.raises(RuntimeError):
            silver_format(cfg) if not have("pyarrow") else gold_engine(cfg)


def test_outputs_and_data_use_unix_line_endings_on_every_platform(batch):
    """Windows would otherwise write CRLF and change every hash; writers force LF."""
    bad = []
    for base in (batch["run_dir"], ROOT / "data" / "synthetic"):
        for p in base.rglob("*"):
            if p.is_file() and p.suffix in TEXT_SUFFIXES | {".jsonl"} and b"\r\n" in p.read_bytes():
                bad.append(p.name)
    assert bad == []
