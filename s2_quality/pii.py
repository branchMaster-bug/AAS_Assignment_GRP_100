# === s2_quality --- Owner: C --- contract v1 ===
"""PII detection and masking (DPDP data minimisation).

Tokens: [EMAIL] [PHONE] [AADHAAR] [PAN] [DOB] [ADDR] [NAME]. Detection is pattern based; names are
matched against the HR name directory (people.csv in Bronze). Raw values are never written to
any log, report or Silver table.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# UIDAI numbers never start with 0 or 1. The Verhoeff check digit is deliberately not required: a mistyped
# number is still personal data, and over-masking is the safe side.
AADHAAR_RE = re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")
PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
PHONE_RE = re.compile(r"(?<![\w])(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
DOB_RE = re.compile(r"(?i)\b(dob|d\.o\.b|date of birth|born on)(\s*[:\-]?\s*)"
                    r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-. ]\w{3,9}[/\-. ]\d{2,4}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})")
ADDR_RE = re.compile(r"(?im)\b(address|residing at|resident of|lives at)(\s*[:\-]?\s*)([^\n]+)")

TOKEN_NAMES = ("EMAIL", "PHONE", "AADHAAR", "PAN", "DOB", "ADDR", "NAME")


def load_name_lexicon(people_csv: Path) -> list[str]:
    """Full names and first names (3+ letters) from the HR directory, longest first."""
    names: set[str] = set()
    if Path(people_csv).exists():
        with open(people_csv, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                full = r["full_name"].strip()
                if full:
                    names.add(full)
                    first = full.split()[0]
                    if len(first) >= 3:
                        names.add(first)
    return sorted(names, key=lambda n: (-len(n), n))


def mask_text(text: str, names: list[str]) -> tuple[str, dict]:
    """Return (masked text, {TOKEN: count})."""
    counts: dict[str, int] = {}

    def bump(tok: str, n: int = 1) -> None:
        counts[tok] = counts.get(tok, 0) + n

    def sub_labelled(rx, tok, s):
        def f(m):
            bump(tok)
            return m.group(1) + m.group(2) + "[" + tok + "]"
        return rx.sub(f, s)

    s = text
    s = sub_labelled(DOB_RE, "DOB", s)
    s = sub_labelled(ADDR_RE, "ADDR", s)
    for rx, tok in ((AADHAAR_RE, "AADHAAR"), (PAN_RE, "PAN"), (EMAIL_RE, "EMAIL"), (PHONE_RE, "PHONE")):
        def f(m, tok=tok):
            bump(tok)
            return "[" + tok + "]"
        s = rx.sub(f, s)
    for n in names:
        # full names in any case; a lone first name only as written ("Mark" the person, not "mark" the verb)
        rx = re.compile(r"(?<![A-Za-z])" + re.escape(n) + r"(?![A-Za-z])", re.I if " " in n else 0)

        def g(m):
            bump("NAME")
            return "[NAME]"
        s = rx.sub(g, s)
    return s, counts


# Tokens that are normal for a document type (not a warning): contact header on a resume, names anywhere.
EXPECTED = {"resume": {"EMAIL", "PHONE", "ADDR", "DOB", "NAME"}}
_DEFAULT_EXPECTED = {"NAME"}

PROFILE_PII_COLUMNS = {"full_name": "NAME", "email": "EMAIL", "phone": "PHONE", "dob": "DOB",
                       "address": "ADDR"}
PROFILE_SENSITIVE_ID_COLUMNS = {"aadhaar": "AADHAAR", "pan": "PAN"}


def mask_payload(payload, doc_type: str, names: list[str]):
    """Mask every string in a payload.

    Returns (masked_payload, masked_fields, unexpected) where masked_fields is a sorted list of
    'path:TOKEN' and unexpected lists (path, TOKEN) pairs that are not normal for this doc type.
    """
    expected = EXPECTED.get(doc_type, _DEFAULT_EXPECTED)
    fields: set[str] = set()
    unexpected: set[tuple[str, str]] = set()

    def walk(node, path):
        if isinstance(node, str):
            out, counts = mask_text(node, names)
            for tok in counts:
                fields.add("%s:%s" % (path, tok))
                if tok not in expected:
                    unexpected.add((path, tok))
            return out
        if isinstance(node, dict):
            return {k: walk(v, path + "." + str(k) if path else str(k)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, path + "[]") for v in node]
        return node

    if doc_type == "profile" and isinstance(payload, dict):
        masked = dict(payload)
        for col, tok in PROFILE_PII_COLUMNS.items():
            if str(masked.get(col, "")).strip():
                masked[col] = "[" + tok + "]"
                fields.add("%s:%s" % (col, tok))
        for col, tok in PROFILE_SENSITIVE_ID_COLUMNS.items():
            if str(masked.get(col, "")).strip():
                masked[col] = "[" + tok + "]"
                fields.add("%s:%s" % (col, tok))
                unexpected.add((col, tok))
        rest = {k: walk(v, k) for k, v in masked.items() if k not in PROFILE_PII_COLUMNS
                and k not in PROFILE_SENSITIVE_ID_COLUMNS}
        rest.update({k: masked[k] for k in masked if k in PROFILE_PII_COLUMNS or k in PROFILE_SENSITIVE_ID_COLUMNS})
        return rest, sorted(fields), sorted(unexpected)
    return walk(payload, ""), sorted(fields), sorted(unexpected)
