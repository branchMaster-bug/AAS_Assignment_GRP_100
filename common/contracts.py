# === common --- Owner: A --- contract v1 ===
"""Shared records, constants and stage entry-point names.

Every stage codes against this file. Field names mirror the Group Work Plan
(section d); additions are marked "(added)".
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Any

CONTRACT_VERSION = "1"

# --- vocabulary (glossary in the Group Work Plan) ---------------------------
PASS = "PASS"
PASS_WITH_WARNING = "PASS_WITH_WARNING"
QUARANTINE = "QUARANTINE"
GATE_STATES = (PASS, PASS_WITH_WARNING, QUARANTINE)

TRACKS = ("ONBOARDING", "PROMOTION", "STACK_SHIFT")
ROLES = ("employee", "manager", "ld_partner", "sme_assessor", "hr_admin", "promo_committee")

APPROVAL_PENDING = "PENDING_HUMAN_REVIEW"   # the only approval value the system ever writes

LABEL_MATCHES_JD = "MATCHES_JD"
LABEL_NEW_RESPONSIBILITY = "NEW_RESPONSIBILITY"
LABEL_CONFLICTS_JD = "CONFLICTS_JD"
LABEL_UNRECONCILED = "UNRECONCILED"      # (added) no formal JD to reconcile against

PLAN_PLANNED = "PLANNED"
PLAN_DONE = "DONE"
PLAN_SHIFTED = "SHIFTED"

PII_TOKENS = ("[EMAIL]", "[PHONE]", "[AADHAAR]", "[PAN]", "[DOB]", "[ADDR]", "[NAME]")


# --- errors -----------------------------------------------------------------
class StageError(Exception):
    """A stage cannot continue. The orchestrator logs it and stops later stages."""


class TransientIOError(StageError):
    """A retryable I/O failure (flaky feed, locked file)."""


class LeakageError(Exception):
    """Raised when feature code tries to touch outcome (label) data."""


# --- records ----------------------------------------------------------------
@dataclass(frozen=True)
class Provenance:
    source_system: str
    source_file: str
    sha256: str
    ingested_at: str
    parser_version: str
    locator: str = ""            # (added) row number or line range inside the source file


@dataclass(frozen=True)
class Record:
    record_id: str
    employee_id: str
    case_id: str
    doc_type: str
    event_time: str
    payload: dict
    prov: Provenance


@dataclass
class GateResult:
    record_id: str
    status: str                                  # PASS | PASS_WITH_WARNING | QUARANTINE
    rules_failed: list[str] = field(default_factory=list)   # rules that quarantined
    masked_fields: list[str] = field(default_factory=list)
    rules_warned: list[str] = field(default_factory=list)   # (added) rules that only warned


@dataclass
class FeatureRow:
    employee_id: str             # the hashed employee_key outside OLTP
    as_of: str
    feature_set_version: str
    values: dict[str, float]
    sources: list[str]


@dataclass
class GapRow:                    # (added) per-skill gap detail used by the planner
    employee_key: str
    skill_id: str
    origin: str                  # JD | UNSAID | POC
    required: float
    current: float
    gap: float
    importance: int
    severity: float


@dataclass
class Rubric:
    task: str
    criteria: list[str]
    pass_rule: str
    reviewer_role: str


@dataclass
class PlanItem:
    module_id: str
    seq: int
    start: date
    end: date
    checkpoint: date
    prereqs: list[str]
    gap_skills: list[str]
    rubric: Rubric
    status: str                  # PLANNED | DONE (end date passed; no LMS completion feed) | SHIFTED
    title: str = ""              # (added)
    hours: float = 0.0           # (added)
    lineage: dict = field(default_factory=dict)   # (added) run/rule/catalogue versions


@dataclass
class Plan:
    plan_id: str
    version: int
    employee_id: str
    track: str
    items: list[PlanItem]
    approval: str = APPROVAL_PENDING
    case_id: str = ""            # (added)
    provisional: bool = False    # (added) True when the schedule feed was missing
    baseline_hours: float = 6.0  # (added)
    warnings: list[str] = field(default_factory=list)       # (added)
    uncovered_gaps: list[str] = field(default_factory=list)  # (added)
    deadline: str = ""           # (added) PoC deadline, if any
    deadline_risk: bool = False  # (added)
    lineage: dict = field(default_factory=dict)             # (added)


@dataclass
class ScheduleEvent:
    event_id: str
    employee_id: str
    kind: str                    # LEAVE | RELEASE_CRUNCH | POC_DEADLINE | ...
    start: date
    end: date
    hours_per_week: float
    received_at: str = ""        # (added) simulated receipt time (ISO 8601)
    new_deadline: str = ""       # (added) PoC / assignment deadline shift (ISO date), empty if unchanged


@dataclass
class TimelineDiff:
    plan_id: str
    from_v: int
    to_v: int
    event_id: str
    rows: list[dict]             # module_id, old_start, old_end, new_start, new_end, reason


@dataclass
class StageResult:
    stage: str
    run_id: str
    ok: bool
    n_in: int
    n_out: int
    n_quarantined: int
    duration_ms: int
    artefacts: list[str]
    message: str = ""            # (added)


def to_dict(obj: Any) -> Any:
    """Dataclass -> plain dict (dates become ISO strings)."""
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_dict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    if isinstance(obj, date):
        return obj.isoformat()
    return obj
