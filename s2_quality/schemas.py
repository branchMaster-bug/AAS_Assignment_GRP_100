# === s2_quality --- Owner: C --- contract v1 ===
"""JSON Schemas for the gates (jsonschema, Draft 7). Messages never echo raw values."""
from __future__ import annotations

from jsonschema import Draft7Validator

from common.contracts import TRACKS

DATE = r"^\d{4}-\d{2}-\d{2}$"
DATE_OR_EMPTY = r"^(\d{4}-\d{2}-\d{2})?$"
SOURCES = ["INTERVIEW", "APPRAISAL", "360", "MENTOR", "PROJECT"]
EVENT_KINDS = ["LEAVE", "RELEASE_CRUNCH", "POC_DEADLINE", "QUARTER_CLOSE", "TRAVEL", "SHIFT_DUTY"]

PROFILE = {
    "type": "object",
    "required": ["employee_id", "case_id", "track"],
    "properties": {
        "employee_id": {"type": "string", "pattern": r"^EMP-\d+$"},
        "case_id": {"type": "string", "pattern": r"^CASE-\d+$"},
        "track": {"enum": list(TRACKS)},
        "joining_date": {"type": "string", "pattern": DATE_OR_EMPTY},
        "current_jd_version": {"type": ["integer", "null"], "minimum": 1},
        "target_jd_version": {"type": ["integer", "null"], "minimum": 1},
    },
}

FEEDBACK_ROW = {
    "type": "object",
    "required": ["source", "skill_id", "rating", "polarity", "event_time"],
    "properties": {
        "source": {"enum": SOURCES},
        "skill_id": {"type": "string", "pattern": r"^SKILL-\d{3}$"},
        "rating": {"type": "number", "minimum": 0, "maximum": 4},
        "polarity": {"enum": ["STRENGTH", "GAP"]},
        "event_time": {"type": "string", "pattern": DATE},
    },
}

EVENT = {
    "type": "object",
    "required": ["event_id", "employee_id", "kind", "start", "end", "hours_per_week", "received_at"],
    "properties": {
        "event_id": {"type": "string", "pattern": r"^EVT-\d+$"},
        "employee_id": {"type": "string", "pattern": r"^EMP-\d+$"},
        "kind": {"enum": EVENT_KINDS},
        "start": {"type": "string", "pattern": DATE},
        "end": {"type": "string", "pattern": DATE},
        "hours_per_week": {"type": "number", "minimum": 0, "maximum": 40},
        "received_at": {"type": "string", "minLength": 10},
        "new_deadline": {"type": "string", "pattern": DATE},     # optional: PoC / assignment deadline shift
    },
}

JD = {
    "type": "object",
    "required": ["jd_id", "version", "effective_date", "skills"],
    "properties": {
        "jd_id": {"type": "string", "pattern": r"^JD-[A-Z]+-\d+$"},
        "version": {"type": "integer", "minimum": 1},
        "effective_date": {"type": "string", "pattern": DATE},
        "skills": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["skill_id", "required_level", "importance"],
            "properties": {"skill_id": {"type": "string", "pattern": r"^SKILL-\d{3}$"},
                           "required_level": {"type": "integer", "minimum": 0, "maximum": 4},
                           "importance": {"type": "integer", "minimum": 1, "maximum": 3}}}},
    },
}

MODULE = {
    "type": "object",
    "required": ["module_id", "title", "hours", "skills", "prereqs", "rubric_template_id", "rubric_version",
                 "reviewer_role", "effective_date"],
    "properties": {
        "module_id": {"type": "string", "pattern": r"^MOD-\d{3}$"},
        "hours": {"type": "number", "exclusiveMinimum": 0, "maximum": 100},
        "skills": {"type": "object", "minProperties": 1},
        "prereqs": {"type": "array"},
        "rubric_version": {"type": "integer", "minimum": 1},
        "effective_date": {"type": "string", "pattern": DATE},
    },
}

RUBRIC = {
    "type": "object",
    "required": ["template_id", "version", "effective_date", "criteria", "reviewer_role", "task_template"],
    "properties": {"version": {"type": "integer", "minimum": 1},
                   "effective_date": {"type": "string", "pattern": DATE},
                   "criteria": {"type": "array", "minItems": 2}},
}

DOC_HEADER_KEYS = ["source_system", "doc_type", "employee_id", "event_time"]


def errors(schema: dict, instance) -> list[str]:
    """Compact, value-free error descriptions: '<json path>:<keyword>'."""
    out = []
    for e in sorted(Draft7Validator(schema).iter_errors(instance), key=lambda e: e.json_path):
        out.append("%s:%s" % (e.json_path, e.validator))
    return out
