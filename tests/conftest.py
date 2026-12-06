"""Shared fixtures: every test runs the real pipeline into a temporary storage / runs folder."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.config import load_config            # noqa: E402
from orchestrate.run_pipeline import run_batch    # noqa: E402


def make_cfg(tmp: Path, **overrides) -> dict:
    base = {"paths": {"storage": str(tmp / "storage"), "runs": str(tmp / "runs"), "data": "data/synthetic"},
            "logging": {"echo": False}}
    for k, v in overrides.items():
        base.setdefault(k, {}).update(v) if isinstance(v, dict) else base.__setitem__(k, v)
    return load_config(base)


@pytest.fixture(scope="session")
def batch(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("batch")
    cfg = make_cfg(tmp)
    res = run_batch(cfg)
    assert res["status"] == "COMPLETED", res["error"]
    return {"cfg": cfg, "run_dir": res["run_dir"], "run_id": res["run_id"], "manifest": res["manifest"]}


@pytest.fixture(scope="session")
def batch_no_events(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("noevents")
    cfg = make_cfg(tmp)
    res = run_batch(cfg, with_events=False)
    assert res["status"] == "COMPLETED", res["error"]
    return {"cfg": cfg, "run_dir": res["run_dir"], "run_id": res["run_id"]}


@pytest.fixture(scope="session")
def _template(tmp_path_factory):
    """One batch run built once per session; `fresh` hands each test a private copy of it."""
    tmp = tmp_path_factory.mktemp("template")
    res = run_batch(make_cfg(tmp))
    assert res["status"] == "COMPLETED", res["error"]
    return {"tmp": tmp, "run_id": res["run_id"]}


@pytest.fixture(scope="session")
def _template_noevents(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("template_noevents")
    res = run_batch(make_cfg(tmp), with_events=False)
    assert res["status"] == "COMPLETED", res["error"]
    return {"tmp": tmp, "run_id": res["run_id"]}


def _clone(template: dict, tmp_path: Path) -> dict:
    """Private copy of a template run: same bytes as a new batch run (runs are deterministic and store no
    absolute paths), in a fraction of the time. Re-creates the process state run_batch leaves behind:
    the run's logger and the log redactor."""
    from common.clock import SimClock
    from common.logging import init_logger, set_redactor
    from common.util import pseudonymise
    for sub in ("storage", "runs"):
        shutil.copytree(template["tmp"] / sub, tmp_path / sub)
    cfg = make_cfg(tmp_path)
    run_dir = tmp_path / "runs" / template["run_id"]
    set_redactor(lambda s: pseudonymise(s, cfg))
    init_logger(run_dir, template["run_id"], SimClock(cfg["sim_now"]), False)
    return {"cfg": cfg, "run_dir": run_dir, "run_id": template["run_id"], "tmp": tmp_path}


@pytest.fixture()
def fresh(_template, tmp_path):
    """A private, function-scoped batch run (for tests that mutate state)."""
    return _clone(_template, tmp_path)


def copy_data(dst: Path) -> Path:
    shutil.copytree(ROOT / "data" / "synthetic", dst)
    return dst


@pytest.fixture()
def fresh_noevents(_template_noevents, tmp_path):
    """A private run with plans at v1 and no schedule events applied."""
    return _clone(_template_noevents, tmp_path)
