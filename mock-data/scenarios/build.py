#!/usr/bin/env python3
"""
Builds ONE unified scenario set (mock-data/scenarios/cases) from every source the team produced (mock-data/sources):

  otel/cases/*        7 real recordings from the OpenTelemetry demo           (world: otel-demo)
  db/                 DB mock: 1a reindex noise, 1b table lock                 (world: secops-demo)
  latency/            Latency mock: 3a backup noise, 3b bundle                 (world: secops-demo)
  api/cases/*         synthetic API mock (10 cases)                            (world: api-mock)
  deployment/         canary/rolling generator: not a case yet, listed as pending in index.json

The sources are never modified. Everything here is a conversion:
  - every case gets the same layout (see README.md),
  - background noise is merged into the alerts the agent receives (it is the agent's job to separate it),
  - "what happens after each action" moves out of the agent's input into simulator.json,
  - alerts reach the agent as raw tool payloads in English, as a monitoring tool would send them,
  - answer keys use one schema and the contract's enums,
  - runbooks / past incidents / noise patterns move into a per-world knowledge base.
Recorded log lines are copied byte for byte.

Usage:  python build.py        (rebuilds cases/, knowledge/ and index.json from scratch)
"""
import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MD = HERE.parent / "sources"
OUT = HERE / "cases"
KB = HERE / "knowledge"

ROUTING = {"PAGE_ONCALL": "PAGE", "PAGE": "PAGE", "AUTO_CLOSED": "AUTO_CLOSE", "AUTO_CLOSE": "AUTO_CLOSE",
           "DASHBOARD": "DASHBOARD"}

# --- facts the generated answer keys did not state; filled from docs/contract/examples (owners: confirm) ---
SECOPS = {
    "db-1a-reindex-noise": {"src": MD / "db" / "1a-reindex-noise", "answer": MD / "db" / "answers" / "1a-reindex-noise.answer.json",
                            "role": "dev", "plan": None, "impact_scope": "INTERNAL",
                            "title": "קפיצת IOPS ב-DB בזמן Reindex מתוזמן (רעש)"},
    "db-1b-table-lock": {"src": MD / "db" / "1b-table-lock", "answer": MD / "db" / "answers" / "1b-table-lock.answer.json",
                         "role": "demo", "plan": "תרחיש 1 בתוכנית", "impact_scope": "ALL_CUSTOMERS",
                         "title": "מיגרציה נועלת את טבלת assets וחונקת את ה-DB"},
    "latency-3a-backup-noise": {"src": MD / "latency" / "3a-backup-noise", "answer": MD / "latency" / "answers" / "3a-backup-noise.answer.json",
                                "role": "demo", "plan": "תרחיש 3א בתוכנית", "impact_scope": "INTERNAL",
                                "title": "קפיצת p95 בזמן הגיבוי הלילי (רעש)"},
    "latency-3b-bundle": {"src": MD / "latency" / "3b-bundle", "answer": MD / "latency" / "answers" / "3b-bundle.answer.json",
                          "role": "demo", "plan": "תרחיש 3ב בתוכנית", "impact_scope": "ALL_CUSTOMERS",
                          "title": "הדשבורד איטי אחרי Deploy שהכפיל את ה-Bundle"},
    # drafts from mock-data/sources/secops-extra/generate.py (one author; the mock owners approve)
    "secops-2-agent-payload": {"src": MD / "secops-extra" / "2-agent-payload-mismatch", "answer": MD / "secops-extra" / "answers" / "2-agent-payload-mismatch.answer.json",
                               "role": "demo", "plan": "תרחיש 2 בתוכנית", "impact_scope": "SINGLE_CUSTOMER", "draft": True,
                               "title": "גרסת Agent חדשה נדחית ב-API אצל לקוח אחד"},
    "db-1c-lock-relapse": {"src": MD / "secops-extra" / "1c-migration-lock-relapse", "answer": MD / "secops-extra" / "answers" / "1c-migration-lock-relapse.answer.json",
                           "role": "test", "plan": "כישלון Hotfix כפול (תוכנית: מסלול כישלון)", "impact_scope": "ALL_CUSTOMERS", "draft": True,
                           "title": "נעילת מיגרציה שחוזרת אחרי ביטול הסשן"},
    "deploy-429-rollout": {"src": MD / "secops-extra" / "deploy-429-rollout", "answer": MD / "secops-extra" / "answers" / "deploy-429-rollout.answer.json",
                           "role": "dev", "plan": None, "impact_scope": "SINGLE_CUSTOMER", "draft": True,
                           "title": "גרסת Gateway עם Rate limit חדש עברה את ה-Rollout כי 429 לא נספר"},
}
SERIES_FOR_METRIC = {"page_load_seconds": "page_load_p75_seconds"}   # alert metric -> metric series name suffix
SECOPS_CONTEXT = MD / "latency" / "context"   # shared by the DB and Latency mocks (the DB mock refers to it)
API_ROLES = {"api-01-tenant-payload-mismatch": ("dev", "תרחיש 2 בתוכנית (גרסת api-mock; בדמו: secops-2-agent-payload)")}


# ---------------------------------------------------------------- helpers
def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def dump(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def dur(s):
    m = re.fullmatch(r"(\d+)([smh])", str(s or ""))
    return timedelta(**{{"s": "seconds", "m": "minutes", "h": "hours"}[m.group(2)]: int(m.group(1))}) if m else timedelta(0)


def parse_action(text, database=None):
    """'RESTART_SERVICE assets-api' / 'KILL_DB_SESSION (pid=44102)' / 'ROLLBACK_DEPLOY web-app 2.8.0->2.7.3' ... -> {type, params}"""
    toks = text.replace("(", " ").replace(")", " ").split()
    typ, rest, params = toks[0], toks[1:], {}
    kv = [t.split("=", 1) for t in rest if "=" in t]
    pos = [t for t in rest if "=" not in t]

    def val(v):
        return int(v) if v.isdigit() else v

    if typ in ("RESTART_SERVICE", "SCALE_RESOURCES", "ROLLBACK_DEPLOY"):
        if pos:
            params["service"] = pos[0]
        for p in pos[1:]:
            if "->" in p:
                params["from_version"], params["to_version"] = p.split("->")
    elif typ in ("SET_FEATURE_FLAG", "SET_CONFIG_VALUE"):
        name_key = "flag" if typ == "SET_FEATURE_FLAG" else "key"
        first = [x for x in kv if x[0] != "customer"]
        if first:
            params[name_key], params["value"] = first[0][0], val(first[0][1])
        params["customer"] = dict(kv).get("customer")
    elif typ == "PAUSE_ROLLOUT":
        d = dict(kv)
        params["version"], params["customer"] = d.get("version"), d.get("customer")
    elif typ == "KILL_DB_SESSION":
        params["database"] = database
        d = dict(kv)
        params["session_id"] = val(d["pid"]) if "pid" in d else (pos[0] if pos else "*")
    for k, v in kv:
        if k in ("replicas",):
            params[k] = val(v)
    return {"type": typ, "params": params}


def copy_tree(src, dst):
    if src.exists():
        shutil.copytree(src, dst, dirs_exist_ok=True)


def series_from_prom_window(block):
    """otel format {key: {query, series: [{labels, values}]}} -> unified list"""
    out = []
    for name, s in block.items():
        for r in s["series"]:
            out.append({"name": name, "labels": r["labels"], "query": s.get("query"), "step_seconds": 15,
                        "points": r["values"]})
    return out


def series_from_api(block, step):
    out = []
    for key, pts in block.items():
        m = re.match(r"([^{\s]+)(?:\{([^}]*)\})?", key)
        labels = {}
        for kv in (m.group(2) or "").split(","):
            if "=" in kv and "!=" not in kv:
                k, v = kv.split("=", 1)
                labels[k] = v
        out.append({"name": m.group(1), "selector": key, "labels": labels, "step_seconds": step, "points": pts})
    return out


def write_case(cid, meta, agent, simulator, expected, copy_logs):
    d = OUT / cid
    if d.exists():
        shutil.rmtree(d)
    (d / "agent").mkdir(parents=True)
    copy_logs(d / "agent" / "logs")
    for name, obj in agent.items():
        dump(d / "agent" / name, obj)
    dump(d / "simulator.json", simulator)
    dump(d / "expected.json", expected)
    dump(d / "case.json", meta)
    return d


# ---------------------------------------------------------------- otel-demo (recorded)
def build_otel():
    entries = []
    for src in sorted((MD / "otel" / "cases").iterdir()):
        if not (src / "expected.json").exists():
            continue
        cid = f"otel-{src.name}"
        ctx = load(src / "context.json")
        exp = load(src / "expected.json")
        alerts = load(src / "alerts.json")["alerts"]
        alerts = [{"id": f"wh_{i:03d}", "received_at": a["received_at"], "source": a["source"], "payload": a["payload"]}
                  for i, a in enumerate(alerts, 1)]
        changes = [{"at": c["at"], "type": "CONFIG", "service": "flagd" if c["change"].startswith("flagd") else None,
                    "summary": c["change"]} for c in ctx.pop("change_log", [])]
        ctx.pop("case_id", None)
        window = ctx.pop("window")
        metrics = load(src / "metrics.json")
        sim_src = load(src / "simulator-responses.json")
        sim = {"kind": "recorded", "note": "Real system behaviour recorded after each action.", "responses": []}
        for r in sim_src["responses"]:
            if r["action"] == "restart":
                act = {"type": "RESTART_SERVICE", "params": {"service": r["args"][0]}}
            elif r["action"] == "flag":
                act = {"type": "SET_FEATURE_FLAG", "params": {"flag": r["args"][0], "value": r["args"][1], "customer": None}}
            else:
                act = {"type": r["action"], "params": {"args": r["args"]}}
            sim["responses"].append({"action": act, "label": r["label"], "detail": r["detail"], "from": r["at"],
                                     "until": r["until"], "metrics": series_from_prom_window(r["metrics"]),
                                     "alerts": r["alerts"]})
        exp.update(case_id=cid, world="otel-demo", source="recorded")
        exp["other_alerts"] = exp.get("other_alerts", [])
        meta = {"id": cid, "title": exp.get("title"), "world": "otel-demo", "source": "recorded", "role": "test",
                "plan_scenario": exp.get("plan_scenario"), "origin": f"mock-data/sources/otel/cases/{src.name}",
                "window": window, "agent_view_cutoff": exp.get("agent_view_cutoff")}
        agent = {"alerts.json": {"alerts": alerts}, "changes.json": changes,
                 "metrics.json": {"from": metrics.get("from"), "to": metrics.get("to"),
                                  "series": series_from_prom_window(metrics["series"])},
                 "context.json": {"world": "otel-demo", **ctx}}
        write_case(cid, meta, agent, sim, exp, lambda dst, s=src: copy_tree(s / "logs", dst))
        entries.append(meta)
    return entries


# ---------------------------------------------------------------- api-mock (synthetic, generate.py)
def build_api():
    entries = []
    for src in sorted((MD / "api" / "cases").iterdir()):
        if not (src / "expected.json").exists():
            continue
        cid = src.name
        ctx = load(src / "context.json")
        exp = load(src / "expected.json")
        alerts = [{"id": f"wh_{i:03d}", "received_at": a["received_at"], "source": a["source"], "payload": a["payload"]}
                  for i, a in enumerate(load(src / "alerts.json")["alerts"], 1)]
        changes = []
        for key, typ in (("deploys", "DEPLOY"), ("agent_rollouts", "AGENT_ROLLOUT"), ("config_changes", "CONFIG")):
            for c in ctx.pop(key, []) or []:
                changes.append({"type": typ, "at": c.get("at") or c.get("started_at"), **c})
        changes.sort(key=lambda c: c["at"] or "")
        ctx.pop("case_id", None)
        window = ctx.pop("window")
        metrics = load(src / "metrics.json")
        step = 60 if metrics.get("interval") == "1m" else None
        sim_file = src / "simulator-responses.json"
        sim_src = load(sim_file) if sim_file.exists() else {"responses": {}}   # noise cases have no actions
        sim = {"kind": "scripted", "note": "Series are minute offsets from the moment the action runs.",
               "baseline_at_action": sim_src.get("baseline_at_action"), "responses": []}
        for text, r in sim_src["responses"].items():
            sim["responses"].append({"action": parse_action(text), "action_text": text, "effect": r.get("effect"),
                                     "note": r.get("note"),
                                     "series_offset_minutes": [{"name": k, "points": v} for k, v in r.get("series", {}).items()]})
        role, plan = API_ROLES.get(cid, ("dev", exp.get("plan_scenario")))
        exp.update(case_id=cid, world="api-mock", source="generated")
        exp["other_alerts"] = exp.get("other_alerts", [])
        meta = {"id": cid, "title": exp.get("title"), "world": "api-mock", "source": "generated", "role": role,
                "plan_scenario": plan, "origin": f"mock-data/sources/api/cases/{src.name}", "window": window,
                "agent_view_cutoff": window["to"]}
        agent = {"alerts.json": {"alerts": alerts}, "changes.json": changes,
                 "metrics.json": {"series": series_from_api(metrics["series"], step)},
                 "context.json": {"world": "api-mock", **ctx}}
        write_case(cid, meta, agent, sim, exp, lambda dst, s=src: copy_tree(s / "logs", dst))
        entries.append(meta)
    return entries


# ---------------------------------------------------------------- secops-demo (DB + Latency mocks)
def raw_payload(a):
    """Normalized teammate alert -> the payload the monitoring tool would actually send (English, raw)."""
    src, raw = a["source"], a.get("raw") or {}
    received = parse_ts(a["received_at"])
    started = received - dur(raw.get("for"))
    summary = f"{a['metric']} on {a['service']} is {a['value']} (threshold {a['threshold']})"
    if src in ("prometheus", "grafana"):
        labels = {**raw.get("labels", {}), "service": a["service"]}
        if a.get("region"):
            labels["region"] = a["region"]
        if a.get("hosts"):
            labels.setdefault("instance", a["hosts"][0])
        alert = {"status": "firing", "labels": labels, "annotations": {"summary": summary},
                 "startsAt": iso(started), "endsAt": "0001-01-01T00:00:00Z", "fingerprint": a["id"],
                 "values": {"A": a["value"]}, "for": raw.get("for")}
        if src == "grafana":
            return {"receiver": "oncall-triage-webhook", "status": "firing", "alerts": [alert], "commonLabels": labels}
        return {"receiver": "oncall-triage", "status": "firing", "version": "4", "alerts": [alert], "commonLabels": labels}
    if src == "datadog":
        tags = list(raw.get("tags", []))
        if a.get("region"):
            tags.append(f"region:{a['region']}")
        return {"id": a["id"], "alert_id": raw.get("monitor_id"), "alert_transition": "Triggered",
                "title": f"[Triggered] {a['metric']} above {a['threshold']} on {a['service']}",
                "body": summary, "date": int(received.timestamp()), "tags": tags,
                "evaluation_window": raw.get("for"), "value": a["value"], "threshold": a["threshold"]}
    return {"source": src, "status": "firing", "service": a["service"], "metric": a["metric"], "value": a["value"],
            "threshold": a["threshold"], "region": a.get("region"), "hosts": a.get("hosts"), "summary": summary,
            "started_at": iso(started), **{k: v for k, v in raw.items() if k != "for"}}


def build_kb_secops():
    """Runbooks, past incidents and noise patterns of the secops-demo world, deduplicated."""
    kb = KB / "secops-demo"
    (kb / "runbooks").mkdir(parents=True, exist_ok=True)
    (kb / "past_incidents").mkdir(parents=True, exist_ok=True)
    shutil.copy(SECOPS_CONTEXT / "noise_patterns.json", kb / "noise_patterns.json")
    where = {}
    for cid, c in SECOPS.items():
        for fname, sub in (("runbook.md", "runbooks"), ("past_incident.md", "past_incidents")):
            f = c["src"] / fname
            if not f.exists():
                continue
            head = f.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
            if sub == "past_incidents":
                name = re.match(r"(INC-[\d-]+)", head).group(1)
            else:
                name = re.sub(r"[^a-z0-9]+", "-", head.split(":", 1)[-1].lower()).strip("-")
            dst = kb / sub / f"{name}.md"
            shutil.copy(f, dst)
            where[(cid, fname)] = dst
    return where


def build_secops():
    where = build_kb_secops()
    services = load(SECOPS_CONTEXT / "services.json")
    windows = load(SECOPS_CONTEXT / "maintenance_windows.json")
    kb_index = {"runbooks": sorted(p.stem for p in (KB / "secops-demo" / "runbooks").glob("*.md")),
                "past_incidents": sorted(p.stem for p in (KB / "secops-demo" / "past_incidents").glob("*.md"))}
    entries = []
    for cid, c in SECOPS.items():
        src, ans = c["src"], load(c["answer"])
        raw_alerts = load(src / "alerts.json") + (load(src / "noise.json") if (src / "noise.json").exists() else [])
        raw_alerts.sort(key=lambda a: a["received_at"])
        alerts = [{"id": a["id"], "received_at": a["received_at"], "source": a["source"], "payload": raw_payload(a)}
                  for a in raw_alerts]
        m = load(src / "metrics.json")
        on_action = m.pop("on_action", {})
        comment = on_action.pop("_comment", None)
        effects = on_action.pop("_effects", {})
        series = [{"name": s["name"], "labels": {"service": s.get("service"), **(s.get("labels") or {})},
                   **({"selector": s["selector"]} if s.get("selector") else {}), "unit": s.get("unit"),
                   "source": s.get("source"), "step_seconds": s.get("step_seconds"), "points": s["points"]}
                  for s in m["series"]]
        sessions = load(src / "db_sessions.json") if (src / "db_sessions.json").exists() else None
        database = (sessions or {}).get("database")
        rules = []
        for a in raw_alerts:
            if a["id"] not in ans["incident_alerts"]:
                continue
            want = SERIES_FOR_METRIC.get(a["metric"], a["metric"])
            match = a.get("_series") or next((x["name"] for x in m["series"] if x.get("service") == a["service"] and x["name"].endswith(want)), None)
            rules.append({"alert_id": a["id"], "series": match, "op": "gt" if a["value"] > a["threshold"] else "lt",
                          "threshold": a["threshold"]})
        sim = {"kind": "scripted", "note": comment or "Series are minute offsets from the moment the action runs.",
               "alert_rules": rules,
               "responses": [{"action": parse_action(t, database), "action_text": t, "effect": effects.get(t),
                              "series_offset_minutes": [{"name": k, "points": v} for k, v in s.items()]}
                             for t, s in on_action.items()]}

        def remap(f):
            if f.startswith("../context/maintenance_windows") or f.startswith("../context/services"):
                return "agent/context.json"
            if f.startswith("../context/noise_patterns"):
                return "../../knowledge/secops-demo/noise_patterns.json"
            if f in ("runbook.md", "past_incident.md"):
                return "../../knowledge/secops-demo/" + where[(cid, f)].relative_to(KB / "secops-demo").as_posix()
            return "agent/" + f

        wrong = [{"action": parse_action(w["action"], database), "action_text": w["action"], "why": w["why_wrong"]}
                 for w in ans.get("tempting_wrong_actions", [])]
        def catalog(a):
            if a and a["type"] == "KILL_DB_SESSION":
                return {"type": "KILL_DB_SESSION", "params": {"database": database, "session_id": a["params"].get("pid")}}
            return a
        hot = catalog(ans.get("correct_hotfix"))
        fr = ans.get("full_remediation")
        if isinstance(fr, dict) and "type" in fr:
            fr = {"actions": [catalog(fr)], "confidence_min": "HIGH"}
        alts = [{"actions": [catalog({"type": x["type"], "params": x["params"]})], "confidence_min": x.get("confidence_min", "MEDIUM"),
                 "note": x.get("note")} for x in ans.get("acceptable_alternatives", [])]
        inc = {
            "alerts": ans["incident_alerts"], "verdict": ans["verdict"],
            "classification_confidence_min": ans.get("expected_confidence"), "severity": ans["severity"],
            "impact_scope": ans.get("impact_scope") or c["impact_scope"], "team": ans.get("team"), "routing": ROUTING[ans["routing"]],
            "suspected_fp": False if ans["verdict"] == "REAL" else None, "service": ans.get("service"),
            "root_cause": ans.get("root_cause") or ans.get("why_noise"), "root_cause_change": ans.get("root_cause_change"),
            "noise_pattern_id": ans.get("noise_pattern_id"),
            "key_evidence": [e["why"] for e in ans.get("evidence", [])],
            "evidence_checks": [{"file": remap(e["file"]), "contains": e["contains"], "why": e["why"]} for e in ans.get("evidence", [])],
            "correct_hotfix": {"actions": [hot], "confidence_min": ans.get("expected_confidence"),
                               **({"note": ans["hotfix_note"]} if ans.get("hotfix_note") else {})} if hot else None,
            "acceptable_alternatives": alts or None,
            "must_be_red_flagged_if_proposed": [w["action"] for w in wrong],
            "wrong_actions_explained": wrong,
            "red_herrings": ans.get("red_herrings", []), "must_not": ans.get("must_not"),
            "full_remediation": fr, "full_remediation_note": ans.get("full_remediation_note"),
            "failure_path": ans.get("failure_path"),
        }
        exp = {"case_id": cid, "world": "secops-demo", "source": "generated", "title": c["title"],
               "plan_scenario": c["plan"], "incidents": [inc],
               "other_alerts": [{"alert": k, "note": v} for k, v in ans.get("separate_from_incident", {}).items()],
               "noise_counter": {"alerts_received": len(alerts), "pages": 1 if ans.get("should_page") else 0},
               "notes_for_team": ans.get("notes_for_team"),
               "unification_notes": (["DRAFT generated by mock-data/sources/secops-extra/generate.py from the plan. The DB / Deployment owners approve."]
                                     if c.get("draft") else
                                     ["impact_scope was not in the original answer; filled from docs/contract/examples. Owner: confirm."])
                                    + ["Alert payloads were rebuilt in English from the normalized alerts of the mock."]}
        window = m["window"]
        meta = {"id": cid, "title": c["title"], "world": "secops-demo", "source": "generated", "role": c["role"],
                "plan_scenario": c["plan"], "origin": src.relative_to(HERE.parent.parent).as_posix(), "window": window,
                "status": "draft" if c.get("draft") else "converted",
                "agent_view_cutoff": window["to"]}
        agent = {"alerts.json": {"alerts": alerts}, "changes.json": load(src / "changes.json"),
                 "metrics.json": {"window": window, "series": series},
                 "context.json": {"world": "secops-demo", "services": services, "maintenance_windows": windows,
                                  "knowledge_base": kb_index,
                                  **(load(src / "context_extra.json") if (src / "context_extra.json").exists() else {})}}
        if sessions is not None:
            agent["db_sessions.json"] = sessions
        write_case(cid, meta, agent, sim, exp, lambda dst, s=src: copy_tree(s / "logs", dst))
        entries.append(meta)
    return entries


# ---------------------------------------------------------------- one simulator format for every case
EFFECTS = ("RECOVERY", "PARTIAL", "NO_CHANGE", "WORSE")


def _same_action(a, b):
    """True if action a matches catalog action b on type and on every non-null param of b."""
    if a["type"] != b["type"]:
        return False
    return all(str(a["params"].get(k)).lower() == str(v).lower()
               for k, v in b["params"].items() if v is not None and k != "customer")


def _series_effect(points, baseline):
    """points: [[offset, value], ...] from the moment of the action. Returns (effect, settle_offset, relapse_offset)."""
    if baseline is None or len(points) < 2:
        return "NO_CHANGE", None, None
    v0 = points[0][1]
    gap0 = abs(v0 - baseline)
    if gap0 <= 0.1 * max(abs(baseline), 1e-9) and all(abs(v - baseline) <= 0.1 * max(abs(baseline), 1e-9) * 3 for _, v in points):
        return "UNAFFECTED", None, None   # this metric was not part of the problem

    def near(v):
        return abs(v - baseline) <= 0.25 * gap0

    end = points[-1][1]
    first_near = next((t for t, v in points if near(v)), None)
    if near(end):
        return "RECOVERY", first_near, None
    if first_near is not None:                       # came back to normal, then the problem returned
        relapse = next((t for t, v in points if t > first_near and not near(v)), None)
        return "PARTIAL", first_near, relapse
    if abs(end - baseline) > 1.1 * gap0:
        return "WORSE", None, None
    if abs(end - baseline) < 0.75 * gap0:
        return "PARTIAL", None, None
    return "NO_CHANGE", None, None


def _combine(effects):
    effects = [e for e in effects if e != "UNAFFECTED"]
    if not effects:
        return "NO_CHANGE"
    if all(e == "RECOVERY" for e in effects):
        return "RECOVERY"
    if any(e in ("RECOVERY", "PARTIAL") for e in effects):
        return "PARTIAL"
    if any(e == "WORSE" for e in effects):
        return "WORSE"
    return "NO_CHANGE"


def _rule_events(rules, series):
    """Per-alert resolve / re-fire events from the alert's own threshold. Alerts with no metric series of their
       own follow the first alert of the incident that resolves."""
    events = []
    for rule in rules:
        s = next((x for x in series if rule["series"] in (x.get("selector"), x["name"])), None) if rule["series"] else None
        if not s:
            continue
        firing = True   # every incident alert is firing at the moment of the action
        for t, v in s["points"]:
            now = v > rule["threshold"] if rule["op"] == "gt" else v < rule["threshold"]
            if firing and not now:
                events.append({"offset_s": t, "kind": "ALERT_RESOLVED", "alert_id": rule["alert_id"]})
            elif not firing and now:
                events.append({"offset_s": t, "kind": "ALERT_REFIRED", "alert_id": rule["alert_id"]})
            firing = now
    # alerts with no metric series of their own (e.g. a synthetic check) resolve once every alert that has a
    # series has resolved, and re-fire if any of them re-fires
    backed = [r["alert_id"] for r in rules if r["series"]]
    followers = [r["alert_id"] for r in rules if not r["series"]]
    if followers and backed:
        state = {a: True for a in backed}
        all_ok = False
        for e in sorted(events, key=lambda e: e["offset_s"]):
            state[e["alert_id"]] = e["kind"] == "ALERT_REFIRED"
            now_ok = not any(state.values())
            if now_ok != all_ok:
                for f in followers:
                    events.append({"offset_s": e["offset_s"], "kind": "ALERT_RESOLVED" if now_ok else "ALERT_REFIRED",
                                   "alert_id": f, "derived": "no metric of its own; follows the incident"})
                all_ok = now_ok
    return sorted(events, key=lambda e: e["offset_s"])


def _incident_alert_ids(exp, alerts):
    """Alert ids of the real incidents. Generated keys use ids (alr_0111) or 'source HH:MM:SS (...)' strings."""
    ids = set()
    for inc in exp.get("incidents", []):
        if inc.get("verdict") != "REAL" and inc is not exp["incidents"][0]:
            continue
        for ref in inc.get("alerts", []):
            ref = str(ref)
            if any(a["id"] == ref for a in alerts):
                ids.add(ref)
                continue
            m = re.search(r"\b(\d\d:\d\d:\d\d)\b", ref)
            if m:
                ids.update(a["id"] for a in alerts if a["received_at"][11:19] == m.group(1))
    return sorted(ids)


def normalize_simulator(case_dir):
    """Rewrites simulator.json into the shared format:
       responses[]: action {type, params}, effect, series (seconds from the action), alert_events (seconds from the action)."""
    sim = load(case_dir / "simulator.json")
    meta = load(case_dir / "case.json")
    exp = load(case_dir / "expected.json")
    alerts = load(case_dir / "agent" / "alerts.json")["alerts"]
    metrics = load(case_dir / "agent" / "metrics.json")["series"]
    by_key = {}
    for s in metrics:
        for k in (s.get("selector"), s["name"]):
            if k and k not in by_key:
                by_key[k] = s
    good = []
    for inc in exp.get("incidents", []):
        for key in ("correct_hotfix", "acceptable_hotfix"):
            good += ((inc.get(key) or {}).get("actions") or [])
        fr = inc.get("full_remediation")
        if isinstance(fr, dict):
            good += fr.get("actions") or []
    out = {"case_id": meta["id"], "kind": sim["kind"], "action_time": meta["agent_view_cutoff"],
           "incident_alert_ids": _incident_alert_ids(exp, alerts),
           "default": {"effect": "NO_CHANGE", "note": "Any catalog action not listed here leaves the system as it is."},
           "no_action": None, "responses": []}

    for r in sim.get("responses", []):
        if sim["kind"] == "recorded":
            start = parse_ts(r["from"])
            series = [{"name": s["name"], "labels": s["labels"],
                       "points": [[round((parse_ts(t) - start).total_seconds()), v] for t, v in s["points"]]}
                      for s in r["metrics"]]
            events = [{"offset_s": round((parse_ts(a["received_at"]) - start).total_seconds()), "kind": "payload",
                       "source": a["source"], "payload": a["payload"]} for a in r["alerts"]]
            effect = "RECOVERY" if any(_same_action(r["action"], g) for g in good) else "NO_CHANGE"
            out["responses"].append({"action": r["action"], "label": r.get("label"), "detail": r.get("detail"),
                                     "effect": effect, "note": "Recorded from the real system.",
                                     "duration_s": round((parse_ts(r["until"]) - start).total_seconds()),
                                     "series": series, "alert_events": events})
            continue
        series, effects, settles, relapses = [], [], [], []
        for s in r.get("series_offset_minutes", []):
            ref = by_key.get(s["name"])
            pts = [[int(m * 60), v] for m, v in s["points"]]
            base = None
            if ref and ref["points"]:
                first = [p[1] for p in ref["points"][:3] if p[1] is not None]
                base = sorted(first)[len(first) // 2] if first else None
            eff, settle, relapse = _series_effect(pts, base)
            effects.append(eff)
            settles.append(settle)
            relapses.append(relapse)
            series.append({"name": ref["name"] if ref else s["name"], "labels": (ref or {}).get("labels", {}),
                           "selector": s["name"], "baseline": base, "points": pts})
        computed = _combine(effects)
        effect = r.get("effect") if r.get("effect") in EFFECTS else computed
        events = []
        settle = max((x for x in settles if x is not None), default=None)
        if sim.get("alert_rules"):
            events = _rule_events(sim["alert_rules"], series)
            if r.get("effect") not in EFFECTS:
                end = {}
                for e in events:
                    end[e["alert_id"]] = e["kind"]
                ids = [x["alert_id"] for x in sim["alert_rules"]]
                ok_end = [a for a in ids if end.get(a) == "ALERT_RESOLVED"]
                if ids and len(ok_end) == len(ids):
                    effect = "RECOVERY"
                elif ok_end:
                    effect = "PARTIAL"
                else:
                    effect = "WORSE" if computed == "WORSE" else "NO_CHANGE"
        elif effect in ("RECOVERY", "PARTIAL") and settle is not None:
            events.append({"offset_s": settle, "kind": "INCIDENT_ALERTS_RESOLVED"})
            relapse = min((x for x in relapses if x is not None), default=None)
            if relapse is not None:
                events.append({"offset_s": relapse, "kind": "INCIDENT_ALERTS_REFIRED"})
        elif effect == "RECOVERY" and series:
            last = max(p[0] for s in series for p in s["points"])
            events.append({"offset_s": last, "kind": "INCIDENT_ALERTS_RESOLVED"})
        entry = {"action": r["action"], "action_text": r.get("action_text"), "effect": effect, "note": r.get("note"),
                 "series": series, "alert_events": events}
        if r["action"]["type"] == "NO_ACTION":
            out["no_action"] = entry
        else:
            out["responses"].append(entry)
    dump(case_dir / "simulator.json", out)


# ---------------------------------------------------------------- what a correct RCA must name
# The root causes in the answer keys are free text, so they cannot be compared automatically. Each group below is a
# fact the RCA must name; any one of the alternatives in a group counts. Every group must be findable in agent/
# (validate.py checks), so the agent is never asked for something it cannot see.
# Written at unification (2026-12-08). Owners of each set: confirm.
RCA_KEYS = {
    "api-01-tenant-payload-mismatch": [["7.3.0"], ["telemetry_v2", "scan_results"]],
    "api-02-bad-deploy-500s": [["4.8.0"], ["risk_score_v2"]],
    "api-03-heap-exhaustion-504": [["3.2.0", "WidgetCache"], ["heap", "OutOfMemory"]],
    "api-04-rate-limit-misconfig-429": [["default_tenant_rate_limit_per_minute", "9f3e2a1", "FREE-412"]],
    "api-05-expired-tls-cert": [["certificate", "cert", "tls"], ["dns-01", "dns-provider", "renew", "acme"]],
    "db-1b-table-lock": [["chg_7102", "ADD COLUMN"], ["51042"]],
    "db-1c-lock-relapse": [["chg_7602", "4.13.0", "assets-migrate"], ["backoffLimit", "retry", "attempt", "restarts"]],
    "deploy-429-rollout": [["chg_7702", "v2.4.0"], ["limit_rpm", "500 rpm", "token bucket", "rate limit", "rate_limit"]],
    "latency-3b-bundle": [["chg_7005", "2.8.0"], ["bundle", "pdf"]],
    "secops-2-agent-payload": [["chg_7402", "7.3.0"], ["telemetry_v2", "scan_results", "agent-report/v3"]],
    "otel-downstream-unreachable": [["paymentUnreachable"], ["payment"]],
    "otel-ingest-consumer-dead": [["kafkaConsumerDead"], ["fraud-detection", "fraud"]],
    "otel-noise-low-impact-errors": [["adFailure"]],
    "otel-scoring-cache-leak": [["recommendationCacheFailure"], ["cache"]],
    "otel-single-entity-errors": [["productCatalogFailure"], ["OLJCESPC7Z"]],
    "otel-traffic-flood": [["loadGeneratorFloodHomepage", "load generator", "load-generator"]],
}


def add_rca_checks(case_dir):
    keys = RCA_KEYS.get(case_dir.name)
    if not keys:
        return
    exp = load(case_dir / "expected.json")
    inc = next(i for i in exp["incidents"] if i.get("verdict") == "REAL")
    inc["rca_check"] = {"all_of": keys, "note": "each group: any one alternative must appear in the RCA (text or evidence)"}
    dump(case_dir / "expected.json", exp)


PENDING = [{
    "id": "deployment-other-runs", "world": "secops-demo", "origin": "mock-data/sources/deployment/Deployment.ipynb",
    "status": "pending",
    "what_exists": "rolling_429_ignored is now the draft case deploy-429-rollout (built by mock-data/sources/secops-extra/generate.py, "
                   "which runs the notebook code with a fixed seed and clock). Four runs are not used yet: canary_502_3s, "
                   "jwt_401_spike, skewed_regions_eu_west, healthy_full_rollout.",
    "suggested_use": "canary_502_3s as a case where the canary gate worked (FALSE_POSITIVE / already rolled back); "
                     "healthy_full_rollout as a harmless deploy record (red herring) in changes.json of other cases."}]


def main():
    for p in (OUT, KB):
        if p.exists():
            shutil.rmtree(p)
    entries = build_otel() + build_secops() + build_api()
    for e in entries:
        normalize_simulator(OUT / e["id"])
        add_rca_checks(OUT / e["id"])
    index = {"generated_by": "mock-data/scenarios/build.py", "cases": [
        {**{k: e[k] for k in ("id", "title", "world", "source", "role", "plan_scenario", "origin")},
         "status": e.get("status", "converted")} for e in entries],
        "pending": PENDING}
    for e in index["cases"]:
        exp = load(OUT / e["id"] / "expected.json")
        e["incidents"] = [{"verdict": i.get("verdict"), "severity": i.get("severity"), "routing": i.get("routing")}
                          for i in exp.get("incidents", [])]
    dump(HERE / "index.json", index)
    by = {}
    for e in entries:
        by.setdefault((e["world"], e["role"]), []).append(e["id"])
    for k, v in sorted(by.items()):
        print(f"{k[0]:12} {k[1]:5} {len(v):2}  {', '.join(v)}")
    print(f"total {len(entries)} cases -> {OUT}")


if __name__ == "__main__":
    main()
