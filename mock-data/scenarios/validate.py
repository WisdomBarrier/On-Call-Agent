#!/usr/bin/env python3
"""
Checks every unified case (cases/<id>) against the shared rules. Run after build.py.

ERROR  = the case breaks a rule (missing file, answer leaked to the agent, invalid enum, evidence not found).
WARN   = works, but should be fixed at the source (named in the message).

Usage:  python validate.py            exit code 1 if any ERROR
"""
import gzip
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"

ENUMS = {
    "verdict": {"REAL", "FALSE_POSITIVE"},
    "severity": {"P1", "P2", "P3", "P4"},
    "routing": {"PAGE", "DASHBOARD", "AUTO_CLOSE"},
    "impact_scope": {"ALL_CUSTOMERS", "SINGLE_CUSTOMER", "INTERNAL", None},
    "team": {"BACKEND", "FRONTEND", "ENDPOINT_AGENT", None},
}
ACTIONS = {"RESTART_SERVICE", "KILL_DB_SESSION", "ROLLBACK_DEPLOY", "SET_FEATURE_FLAG", "SET_CONFIG_VALUE",
           "PAUSE_ROLLOUT", "SCALE_RESOURCES"}
REQUIRED = ["case.json", "expected.json", "simulator.json", "agent/alerts.json", "agent/metrics.json",
            "agent/context.json", "agent/changes.json"]
# files the agent sees must not carry answer-key vocabulary
LEAK_WORDS = ["root_cause", "root cause", "on_action", "red_herring", "why_wrong", "tempting_wrong", "should_page",
              "expected_confidence", "שורש הבעיה"]
LEAK_FILES = {"expected.json", "answer.json", "noise.json", "simulator.json", "simulator-responses.json"}
HEBREW = re.compile(r"[֐-׿]")


def read_any(p):
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8", errors="replace") as f:
            return f.read()
    return p.read_text(encoding="utf-8", errors="replace")


def agent_text(case):
    return " ".join(read_any(p) for p in (case / "agent").rglob("*") if p.is_file()).lower()


def check(case):
    errs, warns = [], []
    for f in REQUIRED:
        if not (case / f).exists():
            errs.append(f"missing {f}")
    if errs:
        return errs, warns
    if not any((case / "agent" / "logs").rglob("*")):
        errs.append("agent/logs is empty")

    # 1. nothing in agent/ gives the answer away
    for p in (case / "agent").rglob("*"):
        if not p.is_file():
            continue
        if p.name in LEAK_FILES:
            errs.append(f"answer file inside agent/: {p.relative_to(case)}")
        if p.suffix == ".gz":
            continue  # recorded OTel logs: real lines, never edited
        text = read_any(p).lower()
        for w in LEAK_WORDS:
            if w in text:
                errs.append(f"leak word '{w}' in {p.relative_to(case)}")
    alerts = json.loads((case / "agent/alerts.json").read_text(encoding="utf-8"))["alerts"]
    if HEBREW.search(json.dumps([a["payload"] for a in alerts], ensure_ascii=False)):
        warns.append("alert payloads contain Hebrew; a monitoring tool sends English (fix in the source generator)")
    ids = {a["id"] for a in alerts}

    # 2. answer key: enums, catalog actions, alert ids, evidence
    exp = json.loads((case / "expected.json").read_text(encoding="utf-8"))
    for i, inc in enumerate(exp.get("incidents", [])):
        for field, allowed in ENUMS.items():
            if inc.get(field) not in allowed:
                errs.append(f"incident {i}: {field}={inc.get(field)!r} not in contract enums")
        acts = ((inc.get("correct_hotfix") or {}).get("actions") or []) + \
               ((inc.get("acceptable_hotfix") or {}).get("actions") or []) + \
               (inc.get("must_be_red_flagged_if_proposed") or [])
        for a in acts:
            if a.get("type") not in ACTIONS:
                errs.append(f"incident {i}: action {a.get('type')!r} not in the action catalog")
        for al in inc.get("alerts", []):
            if re.fullmatch(r"alr_\d+", str(al)) and al not in ids:
                errs.append(f"incident {i}: alert {al} not in agent/alerts.json")
        for ev in inc.get("evidence_checks", []):
            f = (case / ev["file"]).resolve()
            if not f.exists():
                errs.append(f"evidence file missing: {ev['file']}")
            elif ev["contains"] not in read_any(f):
                errs.append(f"evidence not found: '{ev['contains']}' in {ev['file']}")
        if inc.get("rca_check"):
            seen = agent_text(case)
            for g in inc["rca_check"]["all_of"]:
                if not any(alt.lower() in seen for alt in g):
                    errs.append(f"incident {i}: rca_check group {g} not findable anywhere in agent/")
        elif inc.get("verdict") == "REAL" and inc.get("root_cause"):
            warns.append(f"incident {i}: REAL incident without rca_check (RCA cannot be scored)")
        if inc.get("verdict") == "REAL" and inc.get("routing") == "AUTO_CLOSE":
            errs.append(f"incident {i}: a REAL incident is auto-closed")
        if inc.get("severity") in ("P1", "P2") and inc.get("routing") != "PAGE" and inc.get("verdict") == "REAL":
            errs.append(f"incident {i}: P1/P2 must PAGE")
    for oa in exp.get("other_alerts", []):
        if re.fullmatch(r"alr_\d+", str(oa["alert"])) and oa["alert"] not in ids:
            errs.append(f"other_alerts: {oa['alert']} not in agent/alerts.json")
    if not exp.get("incidents") and exp.get("case_id", "").endswith("baseline-quiet") is False:
        warns.append("no incidents in expected.json")

    # 3. simulator actions come from the catalog
    sim = json.loads((case / "simulator.json").read_text(encoding="utf-8"))
    for r in sim.get("responses", []):
        # NO_ACTION (nobody acts) and MANUAL (on-call takes over) are simulator states, not proposals
        if r["action"]["type"] not in ACTIONS | {"NO_ACTION", "MANUAL"}:
            errs.append(f"simulator action {r['action']['type']!r} not in the action catalog")
    return errs, warns


def main():
    index = json.loads((HERE / "index.json").read_text(encoding="utf-8"))
    listed = {c["id"] for c in index["cases"]}
    on_disk = {p.name for p in CASES.iterdir() if p.is_dir()}
    n_err = 0
    if listed != on_disk:
        print("ERROR index.json and cases/ differ:", sorted(listed ^ on_disk))
        n_err += 1
    for cid in sorted(on_disk):
        errs, warns = check(CASES / cid)
        status = "ERROR" if errs else ("WARN " if warns else "OK   ")
        print(f"{status} {cid}")
        for e in errs:
            print(f"        ERROR {e}")
        for w in warns:
            print(f"        WARN  {w}")
        n_err += len(errs)
    print(f"\n{len(on_disk)} cases, {n_err} errors")
    sys.exit(1 if n_err else 0)


if __name__ == "__main__":
    main()
