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


@pytest.fixture()
def fresh(tmp_path):
    """A private, function-scoped batch run (for tests that mutate state)."""
    cfg = make_cfg(tmp_path)
    res = run_batch(cfg)
    assert res["status"] == "COMPLETED", res["error"]
    from common.logging import init_logger  # noqa: F401
    return {"cfg": cfg, "run_dir": res["run_dir"], "run_id": res["run_id"], "tmp": tmp_path}


def copy_data(dst: Path) -> Path:
    shutil.copytree(ROOT / "data" / "synthetic", dst)
    return dst


@pytest.fixture()
def fresh_noevents(tmp_path):
    """A private run with plans at v1 and no schedule events applied."""
    cfg = make_cfg(tmp_path)
    res = run_batch(cfg, with_events=False)
    assert res["status"] == "COMPLETED", res["error"]
    return {"cfg": cfg, "run_dir": res["run_dir"], "run_id": res["run_id"], "tmp": tmp_path}
