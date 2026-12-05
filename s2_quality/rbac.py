# === s2_quality --- Owner: C --- contract v1 ===
"""Role-based access: can_view(role, field) over the allow-list in rbac_matrix.yaml."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from common.contracts import ROLES

_MATRIX_PATH = Path(__file__).resolve().parent / "rbac_matrix.yaml"


@lru_cache(maxsize=1)
def _matrix() -> dict:
    return yaml.safe_load(_MATRIX_PATH.read_text(encoding="utf-8"))


def known_fields() -> list[str]:
    return list(_matrix()["fields"])


def scope_of(role: str) -> str:
    return _matrix()["scope"].get(role, "none")


def can_view(role: str, field: str) -> bool:
    """True only if the role is known, the field is known and the matrix allows it."""
    m = _matrix()
    if role not in ROLES or field not in m["fields"]:
        return False
    return field in m["allow"].get(role, [])


def matrix_rows() -> list[dict]:
    """One row per field with a Y/N column per role (written to 02_rbac_matrix.csv)."""
    rows = []
    for f in known_fields():
        row = {"field": f}
        for r in ROLES:
            row[r] = "Y" if can_view(r, f) else "N"
        rows.append(row)
    return rows


def redact(role: str, record: dict) -> dict:
    """Drop every key the role may not see; keys not in the matrix are dropped as well."""
    return {k: v for k, v in record.items() if can_view(role, k)}
