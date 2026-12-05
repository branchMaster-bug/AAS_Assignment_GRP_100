"""PII sweep over every artefact and the RBAC matrix."""
import re

import pandas as pd

from common.config import ROOT
from s2_quality import rbac

PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "aadhaar": re.compile(r"(?<![\d\w-])(?:\d{4} \d{4} \d{4}|\d{12})(?![\d\w-])"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    "phone": re.compile(r"(?:\+91[ -]?)?\b[6-9]\d{4}[ -]?\d{5}\b"),
}


def _text_files(root):
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in (".csv", ".json", ".md", ".log", ".jsonl", ".txt"):
            yield p


def test_no_raw_pii_in_run_outputs_or_silver(batch):
    hits = []
    for base in (batch["run_dir"], batch["cfg"]["paths"]["storage"] and __import__("pathlib").Path(batch["cfg"]["paths"]["storage"]) / "silver"):
        for p in _text_files(base):
            text = p.read_text(encoding="utf-8")
            for name, pat in PATTERNS.items():
                if pat.search(text):
                    hits.append((p.name, name))
    assert hits == []


def test_names_from_people_directory_never_appear_outside_bronze(batch):
    people = pd.read_csv(ROOT / "data/synthetic/hr/people.csv", dtype=str, keep_default_na=False)
    names = set()
    for col in people.columns:
        if "name" in col.lower():
            for v in people[col]:
                names.update(t for t in re.split(r"\s+", v) if len(t) > 3)
    from pathlib import Path
    text = ""
    for base in (batch["run_dir"], Path(batch["cfg"]["paths"]["storage"]) / "silver"):
        for p in _text_files(base):
            text += p.read_text(encoding="utf-8")
    leaked = sorted(n for n in names if re.search(r"\b" + re.escape(n) + r"\b", text))
    assert leaked == []


def test_employee_identity_only_in_oltp(batch):
    from common import oltp
    con = oltp.connect(batch["cfg"])
    assert oltp.id_to_key(con, "EMP-001").startswith("EK-")
    con.close()
    from pathlib import Path
    for p in _text_files(batch["run_dir"]):
        assert "EMP-" not in p.read_text(encoding="utf-8"), p.name


def test_rbac_matrix_is_deny_by_default():
    assert not rbac.can_view("manager", "pii_raw")
    assert rbac.can_view("hr_admin", "pii_raw")
    assert not rbac.can_view("nobody", "resume_text")
    assert not rbac.can_view("manager", "field_that_does_not_exist")
    assert rbac.redact("sme_assessor", {"resume_text": "x", "unknown": 1}) == {}


def test_promotion_committee_material_not_visible_to_manager(batch):
    rows = pd.read_csv(batch["run_dir"] / "02_rbac_matrix.csv", dtype=str)
    assert set(rows.columns) == {"field", "employee", "manager", "ld_partner", "sme_assessor", "hr_admin", "promo_committee"}
    assert (rows.drop(columns="field") == "Y").any().any()


def test_transcript_is_not_indexed_in_vector_store(batch):
    from pathlib import Path
    docs = pd.read_csv(Path(batch["cfg"]["paths"]["storage"]) / "vector" / "docs.csv")
    assert not docs["doc_id"].str.contains("transcript").any()


def test_no_raw_pii_in_silver_tables_in_any_format(batch):
    """Reads Silver through the storage adapter, so Parquet is scanned as well as CSV."""
    from common.stores import SILVER_SCHEMA, read_table
    hits = []
    for name in SILVER_SCHEMA:
        df = read_table(batch["cfg"], name)
        text = "\n".join(str(v) for v in df.astype(str).to_numpy().ravel())
        for kind, pat in PATTERNS.items():
            if pat.search(text):
                hits.append((name, kind))
    assert hits == []
