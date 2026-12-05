# === common --- Owner: A --- contract v1 ===
"""Small deterministic helpers shared by every stage."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Callable


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def canon(obj) -> str:
    """Canonical JSON text: sorted keys, no whitespace, non-ASCII kept."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def sha256_obj(obj) -> str:
    return sha256_bytes(canon(obj).encode("utf-8"))


def employee_key(employee_id: str, cfg: dict) -> str:
    """Salted SHA-256 key used everywhere outside the OLTP store."""
    p = cfg["privacy"]
    digest = hashlib.sha256((p["salt"] + "|" + employee_id).encode("utf-8")).hexdigest()
    return "EK-" + digest[: p["hash_len"]]


_EMP_ID = re.compile(r"EMP-\d+")


def pseudonymise(text: str, cfg: dict) -> str:
    """Replace every raw employee ID in a string with its salted key (outputs outside OLTP/Bronze)."""
    return _EMP_ID.sub(lambda m: employee_key(m.group(0), cfg), text)


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n",
                    encoding="utf-8", newline="\n")


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_jsonl(path: Path, rows) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False, default=str) + "\n")


def read_jsonl(path: Path) -> list:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def r2(x: float) -> float:
    return round(float(x) + 0.0, 2)


def retry_call(fn: Callable, attempts: int, backoff_base_s: float, on_retry: Callable | None = None,
               real_sleep: bool = False, retry_on: tuple = (Exception,)):
    """Call fn(); on a retryable error wait base*2**(k-1) and try again, up to `attempts` tries."""
    last = None
    for k in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as exc:      # noqa: PERF203 - clarity over speed
            last = exc
            if k == attempts:
                break
            delay = backoff_base_s * (2 ** (k - 1))
            if on_retry:
                on_retry(k, exc, delay)
            if real_sleep:
                time.sleep(delay)
    raise last
