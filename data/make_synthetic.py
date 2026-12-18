# === data --- Owner: C --- contract v1 ===
"""Deterministic generator for the synthetic dataset (Cases 1-4, catalogues, feeds, events).

Every value is invented. Names, e-mail addresses (example.test), phone numbers, the Aadhaar and
PAN strings are fake and exist only so the privacy gates have something to catch.

Run:  python data/make_synthetic.py        (rewrites data/synthetic/)
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent / "synthetic"
SEED = 42


def write_csv(rel: str, header: list[str], rows: list[list]) -> None:
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def write_text(rel: str, text: str) -> None:
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.strip("\n") + "\n", encoding="utf-8", newline="\n")


def write_json(rel: str, obj) -> None:
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


# --- catalogue: skills -----------------------------------------------------------------------
SKILLS = [
    ("SKILL-001", "Python", "Programming", "python3"),
    ("SKILL-002", "SQL", "Data", "sql queries|t-sql"),
    ("SKILL-003", "Data Modelling", "Data", "dimensional modelling|schema design"),
    ("SKILL-004", "AWS Cloud", "Cloud", "aws|amazon web services"),
    ("SKILL-005", "Kubernetes", "Platform", "k8s"),
    ("SKILL-006", "CI/CD", "Engineering", "ci cd|continuous integration|jenkins"),
    ("SKILL-007", "Git Workflow", "Engineering", "git|version control"),
    ("SKILL-008", "REST API Design", "Engineering", "rest api|api design"),
    ("SKILL-009", "Test Automation", "Engineering", "automated testing|pytest|unit testing"),
    ("SKILL-010", "Code Review", "Engineering", "peer review"),
    ("SKILL-011", "Stakeholder Communication", "Leadership", "stakeholder management"),
    ("SKILL-012", "Project Planning", "Leadership", "roadmap planning|sprint planning"),
    ("SKILL-013", "Mentoring", "Leadership", "coaching"),
    ("SKILL-014", "Team Leadership", "Leadership", "people leadership|team lead"),
    ("SKILL-015", "Strategic Thinking", "Leadership", "architecture strategy"),
    ("SKILL-016", "Budgeting", "Leadership", "cost management"),
    ("SKILL-017", "Incident Management", "Operations", "on-call|incident response"),
    ("SKILL-018", "Mainframe Batch", "Legacy", "cobol batch|jcl"),
    ("SKILL-019", "Data Pipelines", "Data", "etl|elt|pipeline orchestration"),
    ("SKILL-020", "Apache Spark", "Data", "spark|pyspark"),
    ("SKILL-021", "Azure Cloud Services", "Cloud", "azure|azure data factory"),
    ("SKILL-022", "Infrastructure as Code", "Platform", "terraform|iac"),
    ("SKILL-023", "Observability", "Operations", "monitoring|logging and tracing"),
    ("SKILL-024", "Security Basics", "Engineering", "secure coding|owasp"),
    ("SKILL-025", "Agile Delivery", "Leadership", "scrum|agile"),
]

# (jd_id, version, effective_date, role_title, [(skill, required_level, importance)])
JDS = [
    ("JD-DE-01", 3, "2026-04-01", "Data Engineer",
     [(1, 3, 3), (2, 3, 3), (19, 3, 3), (3, 2, 2), (7, 2, 1), (9, 2, 2), (4, 2, 2), (23, 1, 1), (20, 2, 2)]),
    ("JD-SDE-02", 2, "2026-03-01", "Senior Data Engineer",
     [(1, 4, 3), (2, 4, 3), (19, 4, 3), (3, 3, 2), (20, 3, 2), (9, 3, 2), (10, 3, 1), (13, 2, 1),
      (11, 2, 2), (23, 2, 1), (4, 3, 2)]),
    ("JD-SDE-02", 1, "2024-09-01", "Senior Data Engineer",
     [(1, 4, 3), (2, 3, 3), (19, 3, 3), (3, 3, 2), (20, 3, 2)]),
    ("JD-LDE-03", 2, "2026-07-01", "Lead Data Engineer",
     [(1, 4, 2), (2, 4, 2), (19, 4, 3), (3, 4, 3), (15, 3, 3), (14, 3, 3), (13, 3, 2), (11, 3, 3),
      (12, 3, 2), (16, 2, 1), (23, 3, 2), (17, 3, 2)]),
    ("JD-LDE-03", 1, "2025-05-01", "Lead Data Engineer",
     [(1, 4, 2), (2, 4, 2), (19, 4, 3), (3, 3, 3), (15, 3, 3), (14, 3, 3), (13, 2, 2), (11, 3, 3),
      (12, 2, 2), (16, 2, 1)]),
    ("JD-BE-04", 4, "2026-05-15", "Backend Engineer",
     [(1, 3, 3), (8, 4, 3), (2, 3, 2), (9, 3, 2), (6, 3, 2), (7, 3, 1), (24, 2, 1), (5, 2, 1), (23, 2, 2)]),
]
JD_LATEST = {"JD-DE-01": 3, "JD-SDE-02": 2, "JD-LDE-03": 2, "JD-BE-04": 4}

# (id, title, description, hours, {skill: level_out}, prereqs, rubric template, rubric version, reviewer, effective)
MODULES = [
    ("MOD-001", "SQL Performance and Window Functions",
     "Hands-on SQL for analytics: query plans, indexing, window functions and joins at scale. SQL query tuning for data engineers.",
     8, {2: 4}, [], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-002", "Dimensional Data Modelling",
     "Design star and snowflake schemas, slowly changing dimensions, data modelling and schema design for warehouses.",
     10, {3: 4}, ["MOD-001"], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-003", "Data Pipeline Foundations",
     "Build reliable ETL and ELT data pipelines: ingestion, transformation, scheduling and pipeline orchestration basics.",
     10, {19: 3}, [], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-004", "Advanced Pipeline Orchestration and Reliability",
     "Advanced data pipelines: idempotency, backfills, retries, pipeline orchestration at scale, monitoring and logging for pipelines.",
     12, {19: 4, 23: 2}, ["MOD-003"], "RUB-DEMO", 2, "manager", "2026-07-01"),
    ("MOD-005", "Apache Spark Fundamentals",
     "Distributed data processing with Apache Spark and PySpark: dataframes, partitions and joins.",
     10, {20: 3}, ["MOD-003"], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-006", "Apache Spark Performance Tuning",
     "Tune Apache Spark jobs: shuffles, skew, caching, partition strategy and cluster sizing with PySpark.",
     12, {20: 4}, ["MOD-005"], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-007", "Observability and Monitoring Essentials",
     "Observability for data and services: monitoring, alerting, logging and tracing, dashboards and service level objectives.",
     8, {23: 3}, [], "RUB-DEMO", 2, "manager", "2026-07-01"),
    ("MOD-008", "Test Automation for Data Pipelines",
     "Automated testing with pytest: unit testing, data quality tests and test automation in CI.",
     8, {9: 3}, [], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-009", "Mainframe Batch and JCL Handoff",
     "Legacy Mainframe Batch operations: COBOL batch jobs, JCL reruns, legacy scheduler handoff and restart procedures.",
     10, {18: 3}, [], "RUB-HANDS", 2, "sme_assessor", "2026-09-01"),
    ("MOD-010", "Stakeholder Communication for Engineers",
     "Stakeholder communication and stakeholder management: status updates, expectation setting and clear written updates for business partners.",
     6, {11: 3}, [], "RUB-LEAD", 2, "ld_partner", "2026-06-01"),
    ("MOD-011", "Engineering Leadership and Mentoring",
     "Team leadership, people leadership, coaching and mentoring junior engineers, delegation and feedback.",
     10, {14: 3, 13: 3}, ["MOD-010"], "RUB-LEAD", 2, "ld_partner", "2026-06-01"),
    ("MOD-012", "Technical Strategy and Roadmapping",
     "Strategic thinking and architecture strategy, roadmap planning, sprint planning and prioritisation for engineering teams.",
     10, {15: 3, 12: 3}, ["MOD-010"], "RUB-LEAD", 2, "ld_partner", "2026-06-01"),
    ("MOD-013", "Engineering Budgeting Basics",
     "Budgeting and cost management for engineering teams: cloud cost, headcount planning and business cases.",
     6, {16: 2}, [], "RUB-LEAD", 2, "ld_partner", "2026-06-01"),
    ("MOD-014", "Azure Cloud Fundamentals for Engineers",
     "Azure cloud services for engineers: resource groups, storage, Azure Data Factory, networking and identity basics.",
     12, {21: 3}, [], "RUB-POC", 2, "manager", "2026-09-01"),
    ("MOD-015", "Infrastructure as Code with Terraform",
     "Infrastructure as Code with Terraform: modules, state, environments and automated cloud provisioning.",
     12, {22: 3}, ["MOD-014"], "RUB-POC", 2, "manager", "2026-09-01"),
    ("MOD-016", "Spark Cost Tuning (legacy edition)",
     "Apache Spark cost tuning, legacy cluster sizing and spark cost reports.",
     8, {20: 3}, ["MOD-005"], "RUB-DEMO", 1, "manager", "2025-08-01"),
    ("MOD-017", "Incident Management and On-call",
     "Incident management and incident response: on-call rotations, triage, escalation and post-incident reviews.",
     8, {17: 3}, [], "RUB-DEMO", 2, "manager", "2026-06-01"),
    ("MOD-018", "Secure Cloud Engineering Basics",
     "Security basics for cloud engineers: secure coding, OWASP top risks and secrets handling.",
     6, {24: 3}, [], "RUB-HANDS", 2, "sme_assessor", "2026-06-01"),
    ("MOD-019", "Cloud Data Pipelines on Azure",
     "Build data pipelines on Azure: Azure Data Factory pipelines, pipeline orchestration and ingestion patterns.",
     10, {19: 4, 21: 3}, ["MOD-003", "MOD-014"], "RUB-POC", 2, "manager", "2026-09-01"),
]

RUBRICS = [
    ("RUB-HANDS", 2, "2026-09-01", "HANDS_ON_TASK",
     "Complete a hands-on task for '{title}' covering {skills}; submit the working output and short notes.",
     ["Correctness of the solution", "Applies the concept to a realistic work scenario",
      "Quality and maintainability", "Explains trade-offs and decisions"], "sme_assessor"),
    ("RUB-DEMO", 2, "2026-09-01", "DEMO",
     "Give a 15-minute demo for '{title}' covering {skills} to the named reviewer.",
     ["Working demo", "Clarity of explanation", "Handles reviewer questions", "Evidence of independent work"],
     "manager"),
    ("RUB-POC", 2, "2026-09-01", "POC_DELIVERABLE",
     "Deliver a PoC component for '{title}' covering {skills} and walk the PoC manager through it.",
     ["Meets the PoC acceptance criteria", "Reproducible setup", "Quality of the deliverable",
      "Risks and next steps stated"], "manager"),
    ("RUB-LEAD", 2, "2026-09-01", "REFLECTIVE_CASE",
     "Submit a work-based case for '{title}' covering {skills} with feedback from one stakeholder.",
     ["Clarity of the case", "Evidence of behaviour change", "Stakeholder feedback",
      "Plan for continued practice"], "ld_partner"),
]
RUBRIC_LATEST = {"RUB-HANDS": 2, "RUB-DEMO": 2, "RUB-POC": 2, "RUB-LEAD": 2}


def sid(n: int) -> str:
    return "SKILL-%03d" % n


def build_catalogue() -> None:
    write_csv("catalogue/skills.csv", ["skill_id", "name", "category", "aliases"], [list(s) for s in SKILLS])
    rows = []
    for jd_id, ver, eff, title, reqs in JDS:
        for sk, lvl, imp in reqs:
            rows.append([jd_id, ver, eff, title, sid(sk), lvl, imp])
    write_csv("catalogue/jd_skills.csv",
              ["jd_id", "version", "effective_date", "role_title", "skill_id", "required_level", "importance"], rows)
    write_json("catalogue/jd_catalogue.json", {"latest_versions": JD_LATEST, "catalogue_version": "jd-2026-12"})
    mods = []
    for mid, title, desc, hours, skills, prereqs, rub, rubv, reviewer, eff in MODULES:
        mods.append({"module_id": mid, "title": title, "description": desc, "hours": hours,
                     "skills": {sid(k): v for k, v in skills.items()}, "prereqs": prereqs,
                     "rubric_template_id": rub, "rubric_version": rubv, "reviewer_role": reviewer,
                     "effective_date": eff})
    write_json("catalogue/modules.json", {"catalogue_version": "modules-2026-11", "modules": mods})
    tpls = [{"template_id": t, "version": v, "effective_date": e, "task_type": tt, "task_template": task,
             "criteria": crit, "reviewer_role": rr} for t, v, e, tt, task, crit, rr in RUBRICS]
    write_json("catalogue/rubrics.json", {"catalogue_version": "rubrics-2026-10",
                                          "latest_versions": RUBRIC_LATEST, "templates": tpls})


# --- people / HR master ---------------------------------------------------------------------
PEOPLE = [
    ("EMP-001", "Meera Nair", "employee"), ("EMP-002", "Rohan Iyer", "employee"),
    ("EMP-003", "Kabir Shah", "employee"), ("EMP-004", "Nitin Rao", "employee"),
    ("MGR-001", "Priya Menon", "manager"), ("INT-001", "Sanjay Kulkarni", "interviewer"),
    ("MEN-001", "Divya Pillai", "mentor"), ("COL-001", "Ravi Shetty", "colleague"),
    ("COL-002", "Anita Desai", "colleague"),
]


def build_hr() -> None:
    write_csv("hr/people.csv", ["person_id", "full_name", "role"], [list(p) for p in PEOPLE])
    header = ["employee_id", "case_id", "track", "full_name", "email", "phone", "dob", "address", "aadhaar",
              "pan", "role_title", "joining_date", "current_jd_id", "current_jd_version", "target_jd_id",
              "target_jd_version", "record_time"]
    rows = [
        ["EMP-001", "CASE-1", "ONBOARDING", "Meera Nair", "meera.nair@example.test", "+91 9000000001",
         "1997-08-14", "Flat 12 Sample Residency Testville 400000", "", "", "Data Engineer", "2026-12-28",
         "", "", "JD-DE-01", "3", "2027-01-01"],
        ["EMP-002", "CASE-2", "PROMOTION", "Rohan Iyer", "rohan.iyer@example.test", "+91 9000000002",
         "1990-02-03", "House 7 Demo Lane Testville 400001", "", "", "Senior Data Engineer", "2021-06-01",
         "JD-SDE-02", "2", "JD-LDE-03", "2", "2026-12-15"],
        ["EMP-003", "CASE-3", "STACK_SHIFT", "Kabir Shah", "kabir.shah@example.test", "+91 9000000003",
         "1993-11-21", "Plot 3 Mock Colony Testville 400002", "", "", "Backend Engineer", "2022-09-12",
         "JD-BE-04", "4", "", "", "2026-12-20"],
        # Case 4: missing target JD version, joining date in the future for a promotion candidate,
        # government IDs in structured fields.
        ["EMP-004", "CASE-4", "PROMOTION", "Nitin Rao", "nitin.rao@example.test", "+91 9000000004",
         "1988-05-30", "Door 9 Fake Street Testville 400003", "2345 6789 0123", "ABCDE1234F",
         "Senior Data Engineer", "2027-03-01", "JD-SDE-02", "2", "JD-LDE-03", "", "2026-12-18"],
    ]
    write_csv("hr/employees.csv", header, rows)

    fh = ["employee_id", "source", "skill_id", "rating", "polarity", "comment", "event_time"]
    interview = [
        ["EMP-001", "INTERVIEW", "SKILL-001", 3, "STRENGTH", "Clean Python and wrote tests unprompted. Sanjay noted good habits.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-002", 3, "STRENGTH", "Solid joins and window functions.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-007", 3, "STRENGTH", "Comfortable with branching and review flow.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-019", 2, "GAP", "Has built simple ETL but no orchestration experience.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-003", 1, "GAP", "Limited dimensional modelling.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-020", 1, "GAP", "Has only read about Spark.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-009", 2, "GAP", "Unit tests yes, integration tests not yet.", "2026-12-10"],
        ["EMP-001", "INTERVIEW", "SKILL-023", 0, "GAP", "No monitoring experience.", "2026-12-10"],
    ]
    write_csv("hr/interview_feedback.csv", fh, interview)
    appraisals = [
        # Case 2: current role appraisal (latest) and the previous cycle
        ["EMP-002", "APPRAISAL", "SKILL-001", 4, "STRENGTH", "Sets the standard for Python quality.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-002", 4, "STRENGTH", "Go-to person for query design.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-019", 4, "STRENGTH", "Owns the core ingestion pipelines.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-003", 3, "STRENGTH", "Good models, needs wider design influence.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-020", 3, "STRENGTH", "Reliable Spark delivery.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-009", 3, "STRENGTH", "Tests are thorough.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-011", 4, "STRENGTH", "Great partner to the business teams.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-017", 3, "STRENGTH", "Calm during incidents.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-023", 2, "GAP", "Dashboards exist but alerting is thin.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-012", 2, "GAP", "Plans for self, not yet for the team.", "2026-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-015", 2, "GAP", "Strategy input is tactical so far.", "2025-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-014", 2, "GAP", "Has not led a team yet.", "2025-11-30"],
        ["EMP-002", "APPRAISAL", "SKILL-011", 3, "STRENGTH", "Improving written updates.", "2025-11-30"],
        # Case 3: current stack evidence
        ["EMP-003", "APPRAISAL", "SKILL-001", 4, "STRENGTH", "Excellent backend Python.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-008", 4, "STRENGTH", "Designs clean REST services.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-006", 3, "STRENGTH", "Maintains the CI/CD pipeline.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-004", 3, "STRENGTH", "Comfortable on AWS.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-009", 3, "STRENGTH", "Good test discipline.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-005", 2, "GAP", "Uses Kubernetes with help.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-023", 2, "GAP", "Basic dashboards only.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-024", 2, "GAP", "Knows the basics of secure coding.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-019", 1, "GAP", "Little batch pipeline experience.", "2026-11-25"],
        ["EMP-003", "APPRAISAL", "SKILL-022", 1, "GAP", "Wrote a few CloudFormation templates.", "2026-11-25"],
        # Case 4: out-of-range rating, STRENGTH with rating 0, PII in a comment
        ["EMP-004", "APPRAISAL", "SKILL-001", 4, "STRENGTH", "Strong Python. Reach Nitin at nitin.rao@example.test or +91 9000000004 for details.", "2026-11-30"],
        ["EMP-004", "APPRAISAL", "SKILL-002", 7, "STRENGTH", "Rating typed incorrectly.", "2026-11-30"],
        ["EMP-004", "APPRAISAL", "SKILL-011", 0, "STRENGTH", "Marked as a strength but scored zero.", "2026-11-30"],
    ]
    write_csv("hr/appraisals.csv", fh, appraisals)
    f360 = [
        # Case 2: the 360 contradicts the appraisal on stakeholder communication (4 STRENGTH vs 1 GAP)
        ["EMP-002", "360", "SKILL-011", 1, "GAP", "Stakeholders say updates arrive late and are unclear.", "2026-12-05"],
        ["EMP-002", "360", "SKILL-015", 2, "GAP", "Rarely proposes direction beyond the sprint.", "2026-12-05"],
        ["EMP-002", "360", "SKILL-014", 2, "GAP", "Prefers doing to delegating.", "2026-12-05"],
        ["EMP-002", "360", "SKILL-016", 1, "GAP", "No exposure to budgets.", "2026-12-05"],
        ["EMP-002", "360", "SKILL-012", 2, "GAP", "Team plans are made by others.", "2026-12-05"],
        ["EMP-002", "MENTOR", "SKILL-013", 3, "STRENGTH", "Mentors juniors well. Divya has seen steady results.", "2026-12-05"],
        # Future-dated rows: must never reach features computed as of 2027-01-04
        ["EMP-002", "MENTOR", "SKILL-014", 4, "STRENGTH", "Led the release well after the review period.", "2027-02-10"],
    ]
    write_csv("hr/feedback_360.csv", fh, f360)
    # Project delivery history (Case 2): a structured PMO feed, one row per skill demonstrated on a delivered project.
    # Ratings agree with the appraisal and 360 on purpose, so the history adds provenance without creating a conflict.
    projects = [
        ["EMP-002", "PROJECT", "SKILL-019", 4, "STRENGTH", "Project Atlas (delivered, 9 months): redesigned and owns the ingestion layer.", "2026-10-31"],
        ["EMP-002", "PROJECT", "SKILL-001", 4, "STRENGTH", "Project Atlas: reviewer of record for Python quality on a team of 6.", "2026-10-31"],
        ["EMP-002", "PROJECT", "SKILL-017", 3, "STRENGTH", "Project Atlas: first responder on three production incidents.", "2026-10-31"],
        ["EMP-002", "PROJECT", "SKILL-012", 2, "GAP", "Project Atlas: planned own tasks; milestones were set by the lead.", "2026-10-31"],
        ["EMP-002", "PROJECT", "SKILL-014", 2, "GAP", "Project Atlas: no direct reports or sub-team led.", "2026-10-31"],
        ["EMP-002", "PROJECT", "SKILL-016", 1, "GAP", "Project Atlas: no budget ownership.", "2026-10-31"],
    ]
    write_csv("hr/project_history.csv", fh, projects)


# --- unstructured documents ------------------------------------------------------------------
def doc(header: dict, body: str) -> str:
    lines = ["---"] + ["%s: %s" % (k, v) for k, v in header.items()] + ["---"]
    return "\n".join(lines) + "\n" + body.strip("\n") + "\n"


def build_docs() -> None:
    write_text("docs/resumes/EMP-001_resume.md", doc(
        {"source_system": "ATS", "doc_type": "resume", "employee_id": "EMP-001", "event_time": "2026-12-01"},
        """
# Meera Nair
Email: meera.nair@example.test | Phone: +91 9000000001
Address: Flat 12 Sample Residency Testville 400000
DOB: 1997-08-14

## Summary
Data engineer with 3 years of experience building batch ETL pipelines for retail analytics.

## Skills and experience
- Advanced Python (4 years) for data pipelines and unit testing with pytest.
- Strong SQL (3 years) including window functions and query tuning.
- Built ETL data pipelines on a nightly schedule for two years.
- Working knowledge of AWS (S3 and Glue) for 1 year.
- Limited exposure to Apache Spark during a university project.
- Used Git for version control on every project.
"""))
    write_text("docs/resumes/EMP-002_resume.md", doc(
        {"source_system": "HRIS", "doc_type": "resume", "employee_id": "EMP-002", "event_time": "2026-06-15"},
        """
# Rohan Iyer
Email: rohan.iyer@example.test | Phone: +91 9000000002

## Summary
Senior data engineer with 9 years of experience leading data platform delivery.

## Skills and experience
- Expert Python (9 years) and SQL (9 years).
- Advanced data pipelines and Apache Spark for large batch workloads.
- Experience mentoring two junior engineers.
- Basic observability using dashboards.
"""))
    write_text("docs/resumes/EMP-003_resume.md", doc(
        {"source_system": "HRIS", "doc_type": "resume", "employee_id": "EMP-003", "event_time": "2026-06-20"},
        """
# Kabir Shah
Email: kabir.shah@example.test | Phone: +91 9000000003

## Summary
Backend engineer with 6 years of experience building Python services.

## Skills and experience
- Advanced Python (6 years) and strong REST API Design.
- Proficient CI/CD with Jenkins.
- Working AWS Cloud experience (3 years).
- Basic Kubernetes.
- Some Terraform exposure on a side project.
"""))
    write_text("docs/resumes/EMP-004_resume.md", doc(
        {"source_system": "HRIS", "doc_type": "resume", "employee_id": "EMP-004", "event_time": "2026-06-10"},
        """
# Nitin Rao
Email: nitin.rao@example.test | Phone: +91 9000000004
PAN: ABCDE1234F  Aadhaar: 2345 6789 0123
Address: Door 9 Fake Street Testville 400003
DOB: 1988-05-30

## Summary
Senior data engineer with 7 years of experience.

## Skills and experience
- Advanced Python and SQL.
- Strong data pipelines experience.
"""))
    write_text("docs/notes/EMP-001_week1_note.md", doc(
        {"source_system": "HRIS", "doc_type": "week1_note", "employee_id": "EMP-001", "event_time": "2027-01-01"},
        """
Week-1 check-in notes written by Meera.
The team expects me to own the nightly Mainframe Batch handoff and rerun JCL jobs when they fail.
Nobody documented this in the JD but the previous engineer did it every night.
I will pair on SQL and Python for the pipeline backlog.
Stakeholders informally expect same-day answers on Slack and a weekly Stakeholder Communication update to finance.
My manager said I should be an expert in Apache Spark tuning by month two.
For legacy scheduler questions ping Ravi Shetty at ravi.shetty@example.test or +91 9000000005.
Observability is weak so the team wants me to set up basic alerting.
"""))
    write_text("docs/poc/EMP-003_poc_brief.md", doc(
        {"source_system": "PMO", "doc_type": "poc_brief", "employee_id": "EMP-003", "event_time": "2026-12-22",
         "deadline": "2027-02-26"},
        """
PoC: customer events ingestion on Azure. Sponsor: Priya Menon.
Objective: deliver a working ingestion PoC with infrastructure as code and monitoring.
Delivery window: 8 weeks, demo on 2027-02-26.
Target stack:
- Azure Cloud Services: required level 3, importance 3
- Infrastructure as Code: required level 3, importance 3
- Data Pipelines: required level 3, importance 2
- Observability: required level 3, importance 2
- Security Basics: required level 2, importance 1
"""))
    write_text("docs/adhoc/KT_mainframe_batch_handoff.md", doc(
        {"source_system": "WIKI", "doc_type": "kt_document", "employee_id": "EMP-001", "event_time": "2026-12-31"},
        """
Knowledge transfer: nightly Mainframe Batch handoff.
The new engineer must own JCL reruns and escalate failures to the platform on-call within 30 minutes.
The legacy scheduler has quirks: reruns need a manual confirmation in the old console.
"""))
    write_text("docs/adhoc/meeting_notes_poc_kickoff.md", doc(
        {"source_system": "MEETINGS", "doc_type": "meeting_notes", "employee_id": "EMP-003", "event_time": "2026-12-22"},
        """
PoC kickoff meeting. Attendees: Kabir Shah, Priya Menon, Anita Desai.
The team will build the ingestion PoC on Azure with Terraform.
Kabir has strong Python and REST API Design experience.
Azure Data Factory is new to the team.
"""))
    write_text("docs/adhoc/promo_calibration_transcript.md", doc(
        {"source_system": "MEETINGS", "doc_type": "transcript", "employee_id": "EMP-002",
         "event_time": "2027-02-20", "sensitivity": "promo_committee_inputs"},
        """
Calibration discussion transcript (committee only).
The committee compared Rohan on Team Leadership and Strategic Thinking against the Lead Data Engineer bar.
The panel leans towards a positive recommendation but wants more evidence of Team Leadership.
"""))


# --- feeds, events, labels, fairness cohort ---------------------------------------------------
def build_feeds() -> None:
    write_csv("feeds/hrms_shift.csv", ["employee_id", "shift_group", "from_date"],
              [["EMP-002", "ROTATIONAL", "2026-01-01"], ["EMP-003", "DAY", "2026-01-01"],
               ["EMP-004", "DAY", "2026-01-01"]])
    write_csv("feeds/hrms_leave.csv", ["employee_id", "start_date", "end_date", "leave_type", "recorded_on"],
              [["EMP-002", "2027-01-25", "2027-01-26", "APPROVED_LEAVE", "2026-12-20"]])
    write_csv("feeds/calendar.csv",
              ["employee_id", "event_type", "start_date", "end_date", "load_level", "recorded_on"],
              [["EMP-002", "RELEASE", "2027-01-18", "2027-01-29", "HIGH", "2026-12-10"],
               ["EMP-002", "QUARTER_CLOSE", "2027-03-24", "2027-03-31", "HIGH", "2026-12-10"],
               ["EMP-003", "POC_DEMO", "2027-02-22", "2027-02-26", "HIGH", "2026-12-22"]])
    events = [
        {"event_id": "EVT-001", "employee_id": "EMP-001", "kind": "LEAVE", "start": "2027-01-18",
         "end": "2027-01-22", "hours_per_week": 0, "received_at": "2027-01-11T10:00:00+05:30"},
        {"event_id": "EVT-002", "employee_id": "EMP-002", "kind": "RELEASE_CRUNCH", "start": "2027-01-18",
         "end": "2027-01-29", "hours_per_week": 1.5, "received_at": "2027-01-11T10:05:00+05:30"},
        {"event_id": "EVT-003", "employee_id": "EMP-003", "kind": "POC_DEADLINE", "start": "2027-01-18",
         "end": "2027-01-29", "hours_per_week": 1.5, "received_at": "2027-01-11T10:10:00+05:30"},
        # PoC deadline shift: the sponsor moves the demo to 12 March. Hours stay at the 6 h baseline (no capacity
        # change); only the deadline moves, so the plan's deadline risk is re-assessed.
        {"event_id": "EVT-004", "employee_id": "EMP-003", "kind": "POC_DEADLINE", "start": "2027-01-25",
         "end": "2027-03-12", "hours_per_week": 6, "new_deadline": "2027-03-12",
         "received_at": "2027-01-25T09:30:00+05:30"},
        # Client travel: a week on a client site at 2 h/week (the brief's "client travel" example).
        {"event_id": "EVT-005", "employee_id": "EMP-001", "kind": "TRAVEL", "start": "2027-02-15",
         "end": "2027-02-19", "hours_per_week": 2, "received_at": "2027-02-08T09:00:00+05:30"},
    ]
    p = OUT / "feeds" / "schedule_events.jsonl"
    p.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in events), encoding="utf-8", newline="\n")
    # Outcome data: lives in the labels store, never in features.
    write_csv("labels/outcomes.csv", ["employee_id", "label_type", "value", "event_time"],
              [["EMP-001", "POST_TRAINING_SCORE", "4.1", "2027-04-15"],
               ["EMP-002", "PROMOTION_OUTCOME", "POSITIVE", "2027-03-31"],
               ["EMP-003", "POC_RESULT", "DELIVERED_ON_TIME", "2027-03-05"]])


def build_cohort() -> None:
    """Matched pairs: each pair shares one skill vector; twin A is rotational with leave, twin B is not."""
    rng = random.Random(SEED)
    jd = [r for r in JDS if r[0] == "JD-SDE-02" and r[1] == 2][0]
    skills = [sid(s) for s, _, _ in jd[4]]
    rows = []
    n = 0
    for pair in range(1, 11):
        levels = [rng.randint(0, 4) for _ in skills]
        for shift, leave in (("ROTATIONAL", rng.randint(3, 9)), ("DAY", 0)):
            n += 1
            rows.append(["COH-%03d" % n, "PAIR-%02d" % pair, shift, leave] + levels)
    write_csv("fairness/cohort.csv", ["employee_id", "pair_id", "shift_group", "leave_days_90d"] + skills, rows)


def main() -> None:
    build_catalogue()
    build_hr()
    build_docs()
    build_feeds()
    build_cohort()


if __name__ == "__main__":
    main()
