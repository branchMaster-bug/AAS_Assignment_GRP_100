# Development plan - CASE-1 (ONBOARDING)

Status: **PENDING_HUMAN_REVIEW**. This plan is a draft for a named human reviewer; the system makes no decision.

- Employee key: `EK-13ef44dd255c`
- Plan: `PLAN-EK-13ef44dd255c` version 3
- Study capacity: 4.0 h/week (provisional: no usable HRMS schedule data)
- Lineage: as_of=2027-01-04, catalogue_sha=11ac4ef120cf, feature_set=FS-4969eecd, last_event=EVT-005, plan_ruleset=plan-v1.0, recalculated_for=2027-02-08, run_id=RUN-20270104-0900

| # | Module | Hours | Start | End | Checkpoint | Prerequisites | Gap skills | Reviewer | Status |
|---|--------|-------|-------|-----|------------|---------------|------------|----------|--------|
| 1 | MOD-009 Mainframe Batch and JCL Handoff | 10 | 2027-01-04 | 2027-01-27 | 2027-01-29 | - | SKILL-018 | sme_assessor | planned complete |
| 2 | MOD-010 Stakeholder Communication for Engineers | 6 | 2027-01-28 | 2027-02-08 | 2027-02-10 | - | SKILL-011 | ld_partner | shifted |
| 3 | MOD-017 Incident Management and On-call | 8 | 2027-02-09 | 2027-02-25 | 2027-03-01 | - | SKILL-017 | manager | shifted |
| 4 | MOD-003 Data Pipeline Foundations | 10 | 2027-02-26 | 2027-03-16 | 2027-03-18 | - | SKILL-019 | sme_assessor | shifted |
| 5 | MOD-001 SQL Performance and Window Functions | 8 | 2027-03-17 | 2027-03-30 | 2027-04-01 | - | (prerequisite) | sme_assessor | shifted |
| 6 | MOD-002 Dimensional Data Modelling | 10 | 2027-04-02 | 2027-04-20 | 2027-04-22 | MOD-001 | SKILL-003 | sme_assessor | shifted |
| 7 | MOD-005 Apache Spark Fundamentals | 10 | 2027-04-21 | 2027-05-07 | 2027-05-11 | MOD-003 | SKILL-020 | sme_assessor | shifted |
| 8 | MOD-004 Advanced Pipeline Orchestration and Reliability | 12 | 2027-05-10 | 2027-05-28 | 2027-06-01 | MOD-003 | SKILL-023 | manager | shifted |

*Planned complete*: the planned end date has passed. There is no LMS completion feed, so the reviewer confirms it at the module checkpoint.

## Rubrics

### MOD-009 Mainframe Batch and JCL Handoff

Task: Complete a hands-on task for 'Mainframe Batch and JCL Handoff' covering Mainframe Batch; submit the working output and short notes.

Criteria:
1. Correctness of the solution
2. Applies the concept to a realistic work scenario
3. Quality and maintainability
4. Explains trade-offs and decisions

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: sme_assessor

### MOD-010 Stakeholder Communication for Engineers

Task: Submit a work-based case for 'Stakeholder Communication for Engineers' covering Stakeholder Communication with feedback from one stakeholder.

Criteria:
1. Clarity of the case
2. Evidence of behaviour change
3. Stakeholder feedback
4. Plan for continued practice

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: ld_partner

### MOD-017 Incident Management and On-call

Task: Give a 15-minute demo for 'Incident Management and On-call' covering Incident Management to the named reviewer.

Criteria:
1. Working demo
2. Clarity of explanation
3. Handles reviewer questions
4. Evidence of independent work

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: manager

### MOD-003 Data Pipeline Foundations

Task: Complete a hands-on task for 'Data Pipeline Foundations' covering Data Pipelines; submit the working output and short notes.

Criteria:
1. Correctness of the solution
2. Applies the concept to a realistic work scenario
3. Quality and maintainability
4. Explains trade-offs and decisions

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: sme_assessor

### MOD-001 SQL Performance and Window Functions

Task: Complete a hands-on task for 'SQL Performance and Window Functions' covering SQL; submit the working output and short notes.

Criteria:
1. Correctness of the solution
2. Applies the concept to a realistic work scenario
3. Quality and maintainability
4. Explains trade-offs and decisions

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: sme_assessor

### MOD-002 Dimensional Data Modelling

Task: Complete a hands-on task for 'Dimensional Data Modelling' covering Data Modelling; submit the working output and short notes.

Criteria:
1. Correctness of the solution
2. Applies the concept to a realistic work scenario
3. Quality and maintainability
4. Explains trade-offs and decisions

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: sme_assessor

### MOD-005 Apache Spark Fundamentals

Task: Complete a hands-on task for 'Apache Spark Fundamentals' covering Apache Spark; submit the working output and short notes.

Criteria:
1. Correctness of the solution
2. Applies the concept to a realistic work scenario
3. Quality and maintainability
4. Explains trade-offs and decisions

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: sme_assessor

### MOD-004 Advanced Pipeline Orchestration and Reliability

Task: Give a 15-minute demo for 'Advanced Pipeline Orchestration and Reliability' covering Observability to the named reviewer.

Criteria:
1. Working demo
2. Clarity of explanation
3. Handles reviewer questions
4. Evidence of independent work

Score each criterion 1-5. Pass when the mean is at least 3.5 and no criterion is below 3.
Reviewer: manager

## Warnings

- Expectation conflict on SKILL-020 (Apache Spark): a week1 note asks for level 4, the JD requires 2; planned to the JD level until the manager confirms.
- No usable HRMS schedule data (roster missing or schedule record quarantined): provisional plan at 4 h/week; refresh when valid roster data arrives.

