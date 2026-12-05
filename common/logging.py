# === common --- Owner: A --- contract v1 ===
"""The only logger. JSON lines {ts, run_id, stage, level, event, record_id, msg}.

pipeline.log  : one line per stage event.
audit.log     : one line per record per stage (who / what / when / hash).
Nothing else writes to stdout.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_LOGGERS: dict[str, "RunLogger"] = {}
_REDACT = [lambda s: s]


def set_redactor(fn) -> None:
    """Install the function applied to every log line before it is written (employee-ID pseudonymisation)."""
    _REDACT[0] = fn


def _dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class RunLogger:
    def __init__(self, run_dir: Path, run_id: str, clock, echo: bool = True):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.clock = clock
        self.echo = echo
        self.log_path = self.run_dir / "pipeline.log"
        self.audit_path = self.run_dir / "audit.log"

    def _append(self, path: Path, line: str) -> None:
        line = _REDACT[0](line)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line + "\n")

    def log(self, stage: str, level: str, event: str, record_id: str = "", msg: str = "") -> None:
        line = _dump({"ts": self.clock.stamp(), "run_id": self.run_id, "stage": stage,
                      "level": level, "event": event, "record_id": record_id, "msg": msg})
        self._append(self.log_path, line)
        if self.echo:
            sys.stdout.write(_REDACT[0](line) + "\n")

    def audit(self, stage: str, action: str, record_id: str, content_hash: str,
              outcome: str, actor: str = "") -> None:
        line = _dump({"ts": self.clock.stamp(), "run_id": self.run_id, "stage": stage,
                      "actor": actor or "system:" + stage, "action": action,
                      "record_id": record_id, "sha256": content_hash, "outcome": outcome})
        self._append(self.audit_path, line)


def init_logger(run_dir: Path, run_id: str, clock, echo: bool = True) -> RunLogger:
    lg = RunLogger(run_dir, run_id, clock, echo)
    _LOGGERS[run_id] = lg
    return lg


def get_logger(run_id: str) -> RunLogger:
    if run_id not in _LOGGERS:
        raise RuntimeError("logger for " + run_id + " not initialised; call init_logger first")
    return _LOGGERS[run_id]
