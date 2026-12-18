"""Assemble docs/REPORT.md from report_template.md, CONOPS.md, TOOLS.md, the registries and the frozen run, then render
the PDF (pandoc -> HTML -> headless Chrome). Optional tooling: the pipeline itself never needs it.
Usage: python docs/build_report.py [run_id]      (default RUN-20270104-0900)"""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
RUN = ROOT / "runs" / (sys.argv[1] if len(sys.argv) > 1 else "RUN-20270104-0900")


def esc(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def table(header, rows) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def results() -> str:
    g = json.loads((RUN / "02_gate_summary.json").read_text())
    m = json.loads((RUN / "06_metrics.json").read_text())
    sl = m["skill_lift"]
    rows = [
        ("Records ingested / pass / pass with warning / quarantined", "%d / %d / %d / %d" % (g["records"], g["pass"], g["pass_with_warning"], g["quarantine"]), "Case 4 quarantined; no plan built"),
        ("Plan relevance (strict / prerequisite-aware)", "%s / %s" % (m["plan_relevance_strict"], m["plan_relevance_prereq_aware"]), "target >= 0.90"),
        ("Gap coverage", m["gap_coverage"], "target 1.0"),
        ("Rubric clarity", m["rubric_clarity"], "target 1.0"),
        ("Fairness parity gap / counterfactual change", "%s / %s" % (m["fairness_parity_gap"], m["fairness_counterfactual_max_change"]), "limit 0.05 / 0"),
        ("Leakage check", "pass" if m["leakage_check_pass"] else "FAIL", "labels closed to features"),
        ("Auditability", m["auditability"], "target 1.0"),
        ("Skill lift after training", "%s (n = %d)" % (sl["mean_lift"], sl["n_scored"]), "target > 0; evaluation only; one employee"),
        ("Schedule-update latency", "tens of milliseconds per event", "target < 5,000 ms (timing.json)"),
    ]
    return "## Headline results\n\n" + table(["Measure", "Result", "Note"], rows)


def gate_results() -> str:
    rows = []
    for r in csv.DictReader(open(RUN / "02_quarantine_report.csv", encoding="utf-8")):
        if r["case_id"] == "CASE-4" and r["action"] in ("QUARANTINED", "HELD"):
            rows.append((r["record_id"].split(":")[-1], r["rule"], r["detail"]))
    return ("**Pass versus quarantine on the sample data.** Cases 1 to 3 pass (with PII masked and warnings where noted). "
            "Case 4 is deliberately malformed and is quarantined, so it never reaches Silver or a plan "
            "(`04_plan_summary.csv`: `NO_PLAN_QUARANTINED`):\n\n" + table(["Record", "Rule", "Reason"], rows))


def rbac() -> str:
    rows = list(csv.reader(open(RUN / "02_rbac_matrix.csv", encoding="utf-8")))
    return table(rows[0], rows[1:])


def dpdp() -> str:
    c = yaml.safe_load((ROOT / "s2_quality" / "dpdp_controls.yaml").read_text(encoding="utf-8"))["controls"]
    return table(["Principle", "Act / Rules", "Control", "Enforcement"], [(x["principle"], x["act_reference"], x["control"], x["enforcement"]) for x in c])


def features() -> str:
    f = yaml.safe_load((ROOT / "s3_features" / "feature_registry.yaml").read_text(encoding="utf-8"))["features"]
    return table(["Feature", "Group", "Sources", "Formula", "Scope", "Leakage / skew note"],
                 [(x["name"], x["group"], ", ".join(x["sources"]), x["formula"], x["fairness_scope"], x["leakage_note"]) for x in f])


def drift() -> str:
    d = json.loads((RUN / "06_drift_report.json").read_text())
    rows = [(t["id"], t["condition"], t["observed"], "yes" if t["fired"] else "no", "automatic" if t["automatic"] else t["owner"], t["action"]) for t in d["triggers"]]
    return table(["Trigger", "Condition", "Observed", "Fired", "Runs as", "Action"], rows) + \
        "\n\nT5 status: " + [t for t in d["triggers"] if t["id"] == "T5_MODEL_READINESS"][0]["detail"]["status"] + "."


def demote(text: str, by: int) -> str:
    return re.sub(r"^(#+) ", lambda m: "#" * (len(m.group(1)) + by) + " ", text, flags=re.M)


def conops() -> str:
    t = (DOCS / "CONOPS.md").read_text(encoding="utf-8")
    t = t.split("\n", 1)[1]                                    # drop the document title
    return re.sub(r"^## (\d+)\. ", lambda m: "## 1.%s " % m.group(1), t, flags=re.M)


def tools() -> str:
    t = (DOCS / "TOOLS.md").read_text(encoding="utf-8").split("\n", 1)[1]
    return re.sub(r"^## ", "## 7.", t.replace("## Choices", "## Choices").replace("## Trade-offs we accepted", "## Trade-offs we accepted"), flags=re.M).replace("## 7.Choices", "## 7.1 Choices").replace("## 7.Trade-offs we accepted", "## 7.2 Trade-offs we accepted")


def before_after() -> str:
    t = (RUN / "06_before_after_summary.md").read_text(encoding="utf-8").split("\n", 1)[1]
    return "## 5.1 Sample outputs: all three cases before and after a schedule disruption\n" + demote(t, 1)


def main() -> None:
    t = (DOCS / "report_template.md").read_text(encoding="utf-8")
    subs = {"RESULTS": results, "CONOPS": conops, "GATE_RESULTS": gate_results, "RBAC_TABLE": rbac, "DPDP_TABLE": dpdp,
            "FEATURE_TABLE": features, "DRIFT_TABLE": drift, "TOOLS": tools, "BEFORE_AFTER": before_after}
    for k, fn in subs.items():
        t = t.replace("{{%s}}" % k, fn())
    t = re.sub(r"\{\{FIG:([^|]+)\|([^}]+)\}\}", lambda m: "![%s](diagrams/%s.png)" % (m.group(2), m.group(1)), t)
    assert "{{" not in t, re.findall(r"\{\{[^}]*\}\}", t)
    (DOCS / "REPORT.md").write_text(t, encoding="utf-8", newline="\n")
    css = DOCS / "report.css"
    html = DOCS / "_report.html"
    subprocess.run(["pandoc", str(DOCS / "REPORT.md"), "-f", "markdown+pipe_tables", "-s", "--toc", "--toc-depth=2",
                    "--embed-resources", "--resource-path", str(DOCS), "-c", str(css), "-o", str(html)], check=True)
    win = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
    chrome = (shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")
              or next((p for p in win if Path(p).exists()), None))
    assert chrome, "no headless Chrome / Chromium / Edge found"
    out = DOCS / "Architecture_and_Pipeline_Report.pdf"
    subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-pdf-header-footer",
                    "--print-to-pdf=" + str(out), html.as_uri()], check=True, capture_output=True)
    html.unlink()
    print("wrote", out.name, out.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
