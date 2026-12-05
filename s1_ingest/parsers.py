# === s1_ingest --- Owner: B --- contract v1 ===
"""Parsers for unstructured inputs: resumes, Week-1 notes, PoC briefs, ad-hoc documents.

Deterministic and dictionary based: no model download, no network. Skill mentions are found with
the shared skill taxonomy (name + aliases); a level cue ("expert", "basic", ...) or a years-of-
experience phrase near the mention gives a 0-4 level. Each mention is then reconciled against the
formal JD (or the current assignment for a PoC) and labelled MATCHES_JD, NEW_RESPONSIBILITY or
CONFLICTS_JD.
"""
from __future__ import annotations

import re

import yaml

from common.contracts import (LABEL_CONFLICTS_JD, LABEL_MATCHES_JD, LABEL_NEW_RESPONSIBILITY,
                              LABEL_UNRECONCILED)

LEVEL_CUES = {
    1: ["basic", "beginner", "aware", "awareness", "exposure", "familiar", "limited", "novice"],
    2: ["working", "hands-on", "comfortable", "intermediate"],
    3: ["proficient", "strong", "advanced", "own", "owner", "owning", "solid"],
    4: ["expert", "expertise", "deep", "architect", "lead", "led"],
}
_CUE_RE = [(lvl, re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(w) for w in words) + r")(?![A-Za-z0-9])", re.I))
           for lvl, words in LEVEL_CUES.items()]
CUE_MAX_WORDS = 4          # a cue counts only within this many words of the skill mention ("team lead wants Kubernetes")
_NEGATION_RE = re.compile(r"(?<![A-Za-z])(no|not|never|nothing|nobody|none|without)(?![A-Za-z])|n't", re.I)
_YEARS_RE = re.compile(r"(\d+)\s*\+?\s*(?:years|yrs|year)\b", re.I)
_TARGET_RE = re.compile(r"^\s*-\s*(.+?):\s*required level\s*(\d)\s*,\s*importance\s*(\d)\s*$", re.I)


def split_front_matter(text: str) -> tuple[dict, str]:
    """Split '---\\nyaml\\n---\\nbody'. Missing or broken headers return ({}, text)."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("\n---", 1)
    if len(parts) < 2:
        return {}, text
    head = parts[0][3:]
    body = parts[1].lstrip("\n")
    try:
        meta = yaml.safe_load(head) or {}
    except yaml.YAMLError:
        return {}, text
    if not isinstance(meta, dict):
        return {}, text
    return {str(k): str(v) for k, v in meta.items()}, body


class SkillLexicon:
    def __init__(self, skills: list[dict]):
        self.names = {s["skill_id"]: s["name"] for s in skills}
        self._pats: list[tuple[str, re.Pattern]] = []
        for s in sorted(skills, key=lambda r: r["skill_id"]):
            terms = [s["name"]] + [a for a in s.get("aliases", "").split("|") if a]
            terms = sorted(set(terms), key=lambda t: (-len(t), t.lower()))
            pat = r"(?<![A-Za-z0-9])(" + "|".join(re.escape(t) for t in terms) + r")(?![A-Za-z0-9])"
            self._pats.append((s["skill_id"], re.compile(pat, re.I)))

    def find(self, sentence: str) -> list[tuple[str, int]]:
        """[(skill_id, char position)] one entry per skill per sentence."""
        found = []
        for sid, pat in self._pats:
            m = pat.search(sentence)
            if m:
                found.append((sid, m.start()))
        return found

    def by_text(self, text: str) -> str | None:
        """Skill a short label names: the longest matching term wins, then the earliest one.
        'Terraform on Azure' is Infrastructure as Code, not Azure Cloud Services."""
        best = None
        for sid, pat in self._pats:
            m = pat.search(text)
            if m and (best is None or (len(m.group(0)), -m.start()) > best[0]):
                best = ((len(m.group(0)), -m.start()), sid)
        return best[1] if best else None


def sentences(body: str) -> list[tuple[int, str]]:
    out, idx = [], 0
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line.startswith("- "):
            line = line[2:]
        if not line:
            continue
        for s in re.split(r"(?<=[.!?])\s+", line):
            s = s.strip()
            if s:
                out.append((idx, s))
                idx += 1
    return out


def cue_level(sentence: str, pos: int) -> tuple[int | None, str]:
    """Nearest level cue within CUE_MAX_WORDS words of the mention; ties go to the lower level.
    A negated sentence ("I led nothing yet") gives no level, and the mention's own word is never its cue."""
    if _NEGATION_RE.search(sentence):
        return None, ""
    best = None
    for lvl, rx in _CUE_RE:
        for m in rx.finditer(sentence):
            if m.start() == pos:
                continue
            lo, hi = sorted((m.start(), pos))
            if len(sentence[lo:hi].split()) > CUE_MAX_WORDS:
                continue
            dist = abs(m.start() - pos)
            key = (dist, lvl)
            if best is None or key < best[0]:
                best = (key, lvl, m.group(1).lower())
    if best:
        return best[1], best[2]
    return None, ""


def years_level(sentence: str, pos: int) -> int | None:
    best = None
    for m in _YEARS_RE.finditer(sentence):
        dist = abs(m.start() - pos)
        if best is None or dist < best[0]:
            best = (dist, int(m.group(1)))
    if best is None:
        return None
    y = best[1]
    return 4 if y >= 6 else 3 if y >= 3 else 2 if y >= 1 else 1


def extract_mentions(body: str, lex: SkillLexicon, use_years: bool = False,
                     skip_target_lines: bool = False) -> list[dict]:
    out = []
    for idx, sent in sentences(body):
        if skip_target_lines and _TARGET_RE.match("- " + sent):
            continue
        for sid, pos in lex.find(sent):
            lvl, cue = cue_level(sent, pos)
            if lvl is None and use_years:
                lvl = years_level(sent, pos)
                cue = "years" if lvl is not None else ""
            out.append({"skill_id": sid, "level": lvl, "cue": cue, "sentence_idx": idx})
    return out


def parse_target_stack(body: str, lex: SkillLexicon) -> list[dict]:
    rows = []
    for line in body.splitlines():
        m = _TARGET_RE.match(line)
        if not m:
            continue
        sid = lex.by_text(m.group(1))
        if sid:
            rows.append({"skill_id": sid, "required_level": int(m.group(2)), "importance": int(m.group(3))})
    return rows


def unmapped_targets(body: str, lex: SkillLexicon) -> list[str]:
    """Target-stack labels that match no skill in the taxonomy. They must not be dropped silently:
    the plan would then miss a required skill (the gate quarantines the brief instead)."""
    return [m.group(1).strip() for m in (_TARGET_RE.match(line) for line in body.splitlines())
            if m and lex.by_text(m.group(1)) is None]


def reconcile(mentions: list[dict], jd_levels: dict | None, default_level: int,
              conflict_gap: int = 2) -> list[dict]:
    """Label each mention against the formal JD / current assignment (skill_id -> required level)."""
    out = []
    for m in mentions:
        lvl = m["level"] if m["level"] is not None else default_level
        if jd_levels is None:
            label = LABEL_UNRECONCILED
        elif m["skill_id"] not in jd_levels:
            label = LABEL_NEW_RESPONSIBILITY
        elif m["level"] is not None and abs(m["level"] - jd_levels[m["skill_id"]]) >= conflict_gap:
            label = LABEL_CONFLICTS_JD
        else:
            label = LABEL_MATCHES_JD
        out.append({"skill_id": m["skill_id"], "level": int(lvl), "cue": m["cue"],
                    "sentence_idx": m["sentence_idx"], "label": label,
                    "jd_required_level": None if not jd_levels or m["skill_id"] not in jd_levels
                    else int(jd_levels[m["skill_id"]])})
    return out
