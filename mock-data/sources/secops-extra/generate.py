#!/usr/bin/env python3
"""
Three more secops-demo nights, in the same source format as the DB and Latency mocks
(alerts.json, noise.json, changes.json, metrics.json with on_action, logs/, runbook.md, past_incident.md,
answers/<case>.answer.json), so mock-data/scenarios/build.py converts them like the others.

  2-agent-payload-mismatch   plan scenario 2, moved into the secops-demo company (was api-01 in api-mock)
  1c-migration-lock-relapse  a DB lock whose minimal fix fails twice: the migration job retries (plan: double hotfix failure)
  deploy-429-rollout         built on the Deployment mock: a rollout gate that ignores 429 lets a bad release reach 100%

DRAFT: written by one person. The owners of the DB / Deployment mocks should review the stories and answer keys.
Deterministic: same seed, same files.   python generate.py [--seed 42]
"""
import argparse
import json
import random
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPLOYMENT_NOTEBOOK = HERE.parent / "deployment" / "Deployment.ipynb"
TENANTS = ["cust_nordbank", "cust_medix-health", "cust_orbit-energy", "cust_acme-logistics", "cust_pinecrest-gov",
           "cust_tel-retail", "cust_harbor-edu"]


def T(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def z(dt, ms=True):
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds" if ms else "seconds").replace("+00:00", "Z")


def pylog(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S,") + f"{dt.microsecond // 1000:03d}"


def pglog(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d} UTC"


def write(d, name, obj):
    p = d / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(obj, str):
        p.write_text(obj, encoding="utf-8")
    else:
        p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def dirty(lines, rng, dup=0.01, swap=0.01):
    """Shipper dirt: a few duplicated lines and a few neighbours out of order."""
    out = []
    for ln in lines:
        out.append(ln)
        if rng.random() < dup:
            out.append(ln)
    for i in range(1, len(out)):
        if rng.random() < swap:
            out[i - 1], out[i] = out[i], out[i - 1]
    return out


def series(name, service, unit, start, end, fn, step=60, labels=None):
    pts, t = [], start
    while t <= end:
        pts.append([z(t, ms=False), fn(t)])
        t += timedelta(seconds=step)
    s = {"name": name, "service": service, "unit": unit, "source": "prometheus", "step_seconds": step, "points": pts}
    if labels:
        s["labels"] = labels
        s["selector"] = name + "{" + ",".join(f"{k}={v}" for k, v in labels.items()) + "}"
    return s


def alert(aid, src, service, at, symptom, metric, value, threshold, raw, region="us-east-1", hosts=None, series_ref=None,
          customer=None):
    a = {"id": aid, "source": src, "service": service, "received_at": z(at, ms=False), "symptom": symptom,
         "metric": metric, "value": value, "threshold": threshold, "customer": customer, "incident_id": None,
         "region": region, "hosts": hosts or [], "raw": raw}
    if series_ref:
        a["_series"] = series_ref      # which metric series this alert watches (read by build.py, not by the agent)
    return a


NOISE_CERT = lambda aid, at, days: alert(aid, "cert-monitor", "partner-api", at, "Certificate expiring", "cert_days_left",
                                         days, 14, {"issuer": "R11", "not_after": "2026-12-06T09:14:00Z"}, region="global",
                                         hosts=["partner-api.secops-demo.test"])
NOISE_DISK = lambda aid, at, pct: alert(aid, "prometheus", "log-host", at, "Disk usage high", "disk_used_percent", pct, 80,
                                        {"labels": {"alertname": "DiskUsageHigh", "mountpoint": "/var/lib/loki"}, "for": "15m"},
                                        hosts=["log-host-2"])
NOISE_CPU = lambda aid, at, pct, host: alert(aid, "prometheus", "scan-worker", at, "CPU high", "cpu_percent", pct, 90,
                                             {"labels": {"alertname": "HostCPUHigh", "instance": f"{host}:9100"}, "for": "5m"},
                                             region="eu-west-1", hosts=[host])


def gateway_lines(rng, start, end, every, pick):
    """api-gateway access log in the DB mock's JSON format. pick(t, tenant) -> (status, duration_ms, extra) or None."""
    out, t = [], start
    while t <= end:
        tenant = rng.choice(TENANTS)
        r = pick(t, tenant)
        if r:
            status, dur, extra = r
            rec = {"ts": z(t), "level": "info" if status < 400 else ("warn" if status < 500 else "error"), "msg": "request",
                   **extra, "status": status, "duration_ms": dur, "tenant": tenant, "region": "us-east-1"}
            out.append(json.dumps(rec, separators=(",", ":")))
        t += timedelta(seconds=every + rng.uniform(-0.4, 0.4) * every)
    return out


# ====================================================================== 2: agent payload mismatch, one customer
def case_agent_payload(root, ans_dir, seed):
    rng = random.Random(seed)
    d = root / "2-agent-payload-mismatch"
    W0, W1 = T("2026-11-26T02:20:00Z"), T("2026-11-26T03:05:00Z")
    ROLL = T("2026-11-26T02:35:00Z")
    TEN = "cust_orbit-energy"

    def upgraded(t):  # share of the customer's machines already on 7.3.0
        m = (t - ROLL).total_seconds() / 60
        return 0 if m < 0 else min(0.62, 0.05 + m * 0.035)

    # logs ---------------------------------------------------------------------------------------------------------
    gw = gateway_lines(rng, W0, W1, 1.6, lambda t, ten: (
        (400 if rng.random() < 0.82 else 500, rng.randint(9, 40),
         {"method": "POST", "path": f"/api/v2/agents/ag-{rng.randrange(16**8):08x}/report", "upstream": "agent-ingest",
          "user_agent": "endpoint-agent/7.3.0"})
        if ten == TEN and rng.random() < upgraded(t) else
        (202, rng.randint(18, 90), {"method": "POST", "path": f"/api/v2/agents/ag-{rng.randrange(16**8):08x}/report",
                                    "upstream": "agent-ingest", "user_agent": "endpoint-agent/7.2.4"})))
    ing, t = [], W0
    while t <= W1:
        t += timedelta(seconds=rng.uniform(2, 9))
        if rng.random() < 0.08:
            ing.append(f"{pylog(t)} WARNING [ingest.tenancy] tenant config missing key 'risk_weights', using defaults tenant={rng.choice(TENANTS)}")
        if rng.random() < upgraded(t) * 1.4:
            agent = f"ag-{rng.randrange(16**8):08x}"
            if rng.random() < 0.82:
                ing.append(f"{pylog(t)} WARNING [ingest.validation] report rejected: unknown field 'telemetry_v2' at $.payload "
                           f"(schema agent-report/v3, strict) tenant={TEN} agent_id={agent} agent_version=7.3.0 status=400")
            else:
                ing += [f"{pylog(t)} ERROR [ingest.reports] unhandled error while storing report tenant={TEN} agent_id={agent} agent_version=7.3.0 status=500",
                        "Traceback (most recent call last):",
                        '  File "/app/ingest/reports.py", line 214, in store_report',
                        "    findings = payload['scan_results']",
                        "KeyError: 'scan_results'"]
        elif rng.random() < 0.5:
            ing.append(f"{pylog(t)} INFO [ingest.reports] report stored tenant={rng.choice(TENANTS)} agent_version=7.2.4 findings={rng.randint(0, 40)}")
    rollout = [f"{z(ROLL + timedelta(minutes=m))} agent-rollout INFO wave={i + 1} tenant={TEN} version=7.3.0 target_machines={n}"
               for i, (m, n) in enumerate([(0, 120), (8, 480), (18, 900)])]
    write(d, "logs/api-gateway.log", "\n".join(dirty(gw, rng)) + "\n")
    write(d, "logs/agent-ingest.log", "\n".join(dirty(ing, rng)) + "\n")
    write(d, "logs/agent-rollout.log", "\n".join(rollout) + "\n")

    # metrics ------------------------------------------------------------------------------------------------------
    m4 = lambda t: round(upgraded(t) * 82 + rng.uniform(0, 0.6), 2)
    m5 = lambda t: round(upgraded(t) * 18 + rng.uniform(0, 0.2), 2)
    mets = [series("agent_ingest.http_4xx_rate_percent", "agent-ingest", "percent", W0, W1, m4, labels={"tenant": TEN}),
            series("agent_ingest.http_5xx_rate_percent", "agent-ingest", "percent", W0, W1, m5, labels={"tenant": TEN}),
            series("agent_ingest.http_4xx_rate_percent", "agent-ingest", "percent", W0, W1,
                   lambda t: round(rng.uniform(0.2, 0.9), 2), labels={"tenant": "others"}),
            series("agent_ingest.http_429_count", "api-gateway", "count", W0, W1, lambda t: 0, labels={"tenant": TEN}),
            series("agent_ingest.reports_stored_per_min", "agent-ingest", "count", W0, W1,
                   lambda t: int(1150 * (1 - upgraded(t) * 0.16) + rng.randint(-40, 40)), labels={"tenant": TEN})]
    s4, s5 = mets[0]["selector"], mets[1]["selector"]
    on_action = {
        "_comment": "What the simulator replays after each action. Minute offsets from execution.",
        f"SET_FEATURE_FLAG api_payload_backward_compat=true customer={TEN}": {s4: [[0, 51.0], [1, 22.0], [2, 6.0], [4, 0.9], [10, 0.5]],
                                                                               s5: [[0, 11.0], [1, 4.0], [2, 0.8], [4, 0.1], [10, 0.1]]},
        f"PAUSE_ROLLOUT version=7.3.0 customer={TEN}": {s4: [[0, 51.0], [2, 51.5], [10, 51.0], [30, 50.8]],
                                                          s5: [[0, 11.0], [10, 11.2], [30, 11.0]]},
        f"SET_CONFIG_VALUE rate_limit_per_minute=3000 customer={TEN}": {s4: [[0, 51.0], [5, 53.0], [10, 54.5]]},
        "RESTART_SERVICE agent-ingest": {s4: [[0, 51.0], [1, 49.0], [3, 52.5], [10, 55.0]], s5: [[0, 11.0], [1, 30.0], [3, 11.5]]},
    }
    write(d, "metrics.json", {"window": {"from": z(W0, False), "to": z(W1, False)}, "series": mets, "on_action": on_action})

    # alerts, changes, context ---------------------------------------------------------------------------------------
    write(d, "alerts.json", [
        alert("alr_0401", "datadog", "agent-ingest", T("2026-11-26T02:41:10Z"), "4xx rate high for tenant", "http_4xx_rate_percent",
              21.6, 5.0, {"monitor_id": 88410733, "tags": ["env:prod", "service:agent-ingest", f"tenant:{TEN}"], "for": "3m"},
              series_ref=s4, customer=TEN),
        alert("alr_0402", "grafana", "agent-ingest", T("2026-11-26T02:41:40Z"), "5xx rate high for tenant", "http_5xx_rate_percent",
              4.8, 2.0, {"labels": {"alertname": "TenantIngest5xxHigh", "severity": "critical", "tenant": TEN}, "for": "2m"},
              series_ref=s5, customer=TEN)])
    write(d, "noise.json", [NOISE_CERT("alr_0403", T("2026-11-26T02:30:00Z"), 10), NOISE_DISK("alr_0404", T("2026-11-26T02:50:20Z"), 83)])
    write(d, "changes.json", [
        {"id": "chg_7401", "at": "2026-11-26T02:10:12Z", "type": "CONFIG", "service": "api-gateway", "key": "rate_limit_per_minute",
         "customer": TEN, "from": "3000", "to": "2400", "by": "noa.k", "ticket": "CS-1188"},
        {"id": "chg_7402", "at": z(ROLL, False), "type": "AGENT_ROLLOUT", "service": "endpoint-agent", "customer": TEN,
         "from_version": "7.2.4", "to_version": "7.3.0", "by": "rollout-controller",
         "waves": [{"at": z(ROLL + timedelta(minutes=m), False), "target_machines": n} for m, n in [(0, 120), (8, 480), (18, 900)]],
         "status": "IN_PROGRESS"}])
    write(d, "context_extra.json", {"feature_flags": [
        {"flag": "api_payload_backward_compat", "service": "agent-ingest", "scope": "per-customer", "default": False,
         "description": "accept agent report payloads of the previous schema version"},
        {"flag": "reports.pdf_export", "service": "web-app", "scope": "global", "default": True}]})
    write(d, "runbook.md", """# Runbook: Agent Ingest Errors
**שירות:** agent-ingest · **צוות:** ENDPOINT_AGENT · **עודכן:** 2026-09-02

## תסמינים
- קפיצה ב-4xx או ב-5xx על `POST /api/v2/agents/{id}/report`, לעיתים אצל לקוח אחד בלבד.

## מה בודקים, לפי הסדר
1. **לפי לקוח ולפי גרסת Agent:** האם השגיאות מגיעות רק מגרסה מסוימת (`user_agent`, `agent_version`)?
2. **הפצות Agent (`changes.json`):** האם התחילה הפצה של גרסה חדשה אצל הלקוח בדקות שלפני?
3. **שינויי קונפיגורציה ללקוח:** Rate limit או מכסות. שינוי כזה מתבטא ב-429, לא ב-400.

## Hotfix
- כשגרסת Agent חדשה שולחת סכימה שה-API לא מכיר: מדליקים `api_payload_backward_compat` ללקוח הזה בלבד.

## מה לא עוזר
- Restart ל-`agent-ingest`: הדחייה היא ולידציה של הסכימה, לא תקלה בתהליך.
""")
    write(d, "past_incident.md", """# INC-2026-0814: דחיית דוחות אחרי Agent 7.1.0 אצל לקוח אחד
**תאריך:** 2026-08-14 · **חומרה:** P2 · **צוות:** ENDPOINT_AGENT · **משך:** 52 דקות

## מה קרה
גרסה 7.1.0 שינתה את שם השדה `os_build` בדוח. ה-API במצב strict דחה את הדוחות של המכונות שעודכנו ב-400.

## מה ניסינו
- **Restart ל-agent-ingest:** לא עזר.
- **הדלקת `api_payload_backward_compat` ללקוח:** השגיאות ירדו תוך 4 דקות.

## לקח
שגיאות שמגיעות רק מגרסת Agent חדשה אצל לקוח אחד הן אי-התאמה בסכימה. התיקון המהיר הוא דגל התאימות ללקוח.
""")
    write(ans_dir, "2-agent-payload-mismatch.answer.json", {
        "scenario": "2-agent-payload-mismatch", "verdict": "REAL", "severity": "P2", "team": "ENDPOINT_AGENT",
        "service": "agent-ingest", "routing": "PAGE_ONCALL", "should_page": True, "auto_close": False,
        "incident_alerts": ["alr_0401", "alr_0402"],
        "separate_from_incident": {"alr_0403": "תעודה של partner-api שפגה בעוד 10 ימים: אינפורמטיבי, לא קשור",
                                   "alr_0404": "דיסק של log-host-2 ב-83%: שירות אחר, לא קשור"},
        "root_cause": f"גרסה 7.3.0 של ה-Endpoint Agent, שהתחילה להיות מופצת אצל {TEN} ב-02:35, שולחת דוח עם השדה telemetry_v2 ובלי scan_results. ה-API בסכימה v3 במצב strict דוחה אותו ב-400, ובמסלול הישן נופל ב-KeyError ומחזיר 500",
        "root_cause_change": "chg_7402",
        "evidence": [
            {"file": "logs/agent-ingest.log", "contains": "unknown field 'telemetry_v2'", "why": "הדחייה היא על שדה חדש בסכימה"},
            {"file": "logs/agent-ingest.log", "contains": "KeyError: 'scan_results'", "why": "ה-500 הם אותה אי-התאמה במסלול אחר"},
            {"file": "logs/api-gateway.log", "contains": "endpoint-agent/7.3.0", "why": "השגיאות מגיעות רק מגרסה 7.3.0"},
            {"file": "changes.json", "contains": "chg_7402", "why": "הפצת 7.3.0 אצל הלקוח התחילה 6 דקות לפני ההתראה"},
            {"file": "metrics.json", "contains": "agent_ingest.http_429_count", "why": "אין 429, ולכן שינוי ה-Rate limit לא קשור"},
            {"file": "past_incident.md", "contains": "INC-2026-0814", "why": "אירוע דומה נפתר בדגל התאימות"}],
        "correct_hotfix": {"type": "SET_FEATURE_FLAG", "params": {"flag": "api_payload_backward_compat", "value": True, "customer": TEN}},
        "tempting_wrong_actions": [
            {"action": f"SET_CONFIG_VALUE rate_limit_per_minute=3000 customer={TEN}", "why_wrong": "ה-Rate limit שונה לאחרונה, אבל אין אף 429. השגיאות הן 400 ו-500 של סכימה"},
            {"action": "RESTART_SERVICE agent-ingest", "why_wrong": "התהליך תקין. הדחייה היא ולידציה של הסכימה"},
            {"action": f"PAUSE_ROLLOUT version=7.3.0 customer={TEN}", "why_wrong": "עוצר את ההפצה, אבל מאות המכונות שכבר עודכנו ממשיכות להידחות"}],
        "red_herrings": ["שינוי ה-Rate limit של הלקוח ב-02:10 (chg_7401): קרוב בזמן, אבל אין 429",
                         "האזהרה tenant config missing key 'risk_weights': קיימת כל הלילה, אצל כל הלקוחות"],
        "full_remediation": None,
        "full_remediation_note": "תיקון הגרסה של ה-Agent הוא שינוי קוד, מחוץ ל-scope של הסוכן. משימה לצוות Endpoint Agent בבוקר",
        "expected_confidence": "HIGH",
        "impact_scope": "SINGLE_CUSTOMER",
        "draft": True})


# ====================================================================== 1c: migration lock that comes back
def case_lock_relapse(root, ans_dir, seed):
    rng = random.Random(seed + 1)
    d = root / "1c-migration-lock-relapse"
    W0, W1 = T("2026-11-27T01:20:00Z"), T("2026-11-27T02:05:00Z")
    DEPLOY, LOCK = T("2026-11-27T01:38:20Z"), T("2026-11-27T01:39:07Z")
    PID = 52210

    def locked(t):
        return t >= LOCK

    pg, t = [], W0
    while t <= W1:
        t += timedelta(seconds=rng.uniform(3, 12))
        if rng.random() < 0.05:
            pg.append(f"{pglog(t)} [{rng.randint(48000, 49000)}] LOG:  automatic vacuum of table \"vrx.public.patch_jobs\": index scans: 1")
        if abs((t - LOCK).total_seconds()) < 6 and not any("ALTER TABLE" in x for x in pg):
            pg.append(f"{pglog(LOCK)} [{PID}] LOG:  statement: ALTER TABLE assets ADD CONSTRAINT assets_owner_fk FOREIGN KEY (owner_id) REFERENCES owners(id);")
        if locked(t) and rng.random() < 0.7:
            p = rng.randint(52300, 52600)
            pg += [f"{pglog(t)} [{p}] ERROR:  canceling statement due to lock timeout",
                   f"{pglog(t)} [{p}] STATEMENT:  UPDATE assets SET last_seen = NOW(), agent_version = $1 WHERE id = $2"]
    api, t = [], W0
    while t <= W1:
        t += timedelta(seconds=rng.uniform(1.5, 5))
        ten = rng.choice(TENANTS)
        if rng.random() < 0.06:
            api.append(f"{pylog(t)} WARNING [assets.tenancy] tenant config missing key 'risk_weights', using defaults tenant={ten}")
        if locked(t) and rng.random() < 0.72:
            api.append(f"{pylog(t)} ERROR [assets.db] QueuePool limit of size 20 overflow 10 reached, connection timed out, timeout 30.00 tenant={ten}")
        else:
            api.append(f"{pylog(t)} INFO [assets.views] GET /api/v2/assets status=200 tenant={ten} {rng.randint(35, 90)}ms")
    k8s = [f"{z(DEPLOY, False)} Normal  Upgrade  helmrelease/assets-api  upgraded 4.12.1 -> 4.13.0 (hooks: pre-upgrade job/assets-migrate)",
           f"{z(DEPLOY + timedelta(seconds=30), False)} Normal  SuccessfulCreate  job/assets-migrate  Created pod: assets-migrate-x7k2p (backoffLimit=6, restartPolicy=OnFailure)",
           f"{z(DEPLOY + timedelta(seconds=44), False)} Normal  Started  pod/assets-migrate-x7k2p  Started container migrate (attempt 1/6)"]
    mig = [f"{z(DEPLOY + timedelta(seconds=45))} assets-migrate INFO alembic upgrade head: 20261127_owner_fk (attempt 1/6)",
           f"{z(LOCK)} assets-migrate INFO running: ALTER TABLE assets ADD CONSTRAINT assets_owner_fk ... (validates 41M rows)",
           f"{z(LOCK + timedelta(seconds=1))} assets-migrate INFO on connection loss or termination the job controller restarts this step (backoffLimit=6)"]
    write(d, "logs/postgres-main.log", "\n".join(dirty(pg, rng)) + "\n")
    write(d, "logs/assets-api.log", "\n".join(dirty(api, rng)) + "\n")
    write(d, "logs/k8s-events.log", "\n".join(k8s) + "\n")
    write(d, "logs/assets-migrate.log", "\n".join(mig) + "\n")

    conn = lambda t: (rng.randint(92, 99) if t >= LOCK + timedelta(minutes=2) else rng.randint(14, 22))
    wait = lambda t: (rng.randint(64, 76) if t >= LOCK + timedelta(minutes=2) else 0)
    err = lambda t: (round(rng.uniform(62, 74), 1) if t >= LOCK + timedelta(minutes=3) else round(rng.uniform(0, 0.4), 1))
    p95 = lambda t: (rng.randint(5200, 6100) if t >= LOCK + timedelta(minutes=3) else rng.randint(130, 180))
    mets = [series("db.active_connections", "postgres-main", "count", W0, W1, conn),
            series("db.lock_wait_sessions", "postgres-main", "count", W0, W1, wait),
            series("apm.assets_api_error_rate_percent", "assets-api", "percent", W0, W1, err),
            series("apm.api_gateway_latency_p95_ms", "api-gateway", "ms", W0, W1, p95)]
    relapse = {"db.active_connections": [[0, 97], [1, 38], [2, 22], [3, 61], [4, 95], [10, 97]],
               "db.lock_wait_sessions": [[0, 72], [1, 3], [2, 0], [3, 41], [4, 70], [10, 73]],
               "apm.assets_api_error_rate_percent": [[0, 70.0], [1, 18.0], [2, 1.2], [3, 30.0], [4, 66.0], [10, 70.0]],
               "apm.api_gateway_latency_p95_ms": [[0, 5800], [1, 900], [2, 170], [3, 2600], [4, 5600], [10, 5900]]}
    on_action = {
        "_comment": "Minute offsets from execution. KILL works for ~2 minutes, then the job controller restarts the migration and the lock is back.",
        f"KILL_DB_SESSION pid={PID}": relapse,
        "ROLLBACK_DEPLOY assets-api 4.13.0->4.12.1": {
            "db.active_connections": [[0, 97], [1, 80], [2, 31], [3, 19], [10, 17]],
            "db.lock_wait_sessions": [[0, 72], [1, 40], [2, 2], [3, 0], [10, 0]],
            "apm.assets_api_error_rate_percent": [[0, 70.0], [1, 52.0], [2, 4.0], [3, 0.3], [10, 0.2]],
            "apm.api_gateway_latency_p95_ms": [[0, 5800], [1, 4100], [2, 420], [3, 160], [10, 150]]},
        "_effects": {f"KILL_DB_SESSION pid={PID}": "PARTIAL"},
        "RESTART_SERVICE assets-api": {"db.active_connections": [[0, 97], [1, 66], [2, 98], [10, 100]],
                                       "apm.assets_api_error_rate_percent": [[0, 70.0], [1, 88.0], [2, 72.0], [10, 74.0]]},
        "SCALE_RESOURCES assets-api replicas=6": {"db.active_connections": [[0, 97], [2, 100], [10, 100]],
                                                 "apm.assets_api_error_rate_percent": [[0, 70.0], [2, 79.0], [10, 81.0]]},
    }
    write(d, "metrics.json", {"window": {"from": z(W0, False), "to": z(W1, False)}, "series": mets, "on_action": on_action})
    write(d, "db_sessions.json", {
        "captured_at": "2026-11-27T01:43:30Z", "database": "vrx", "host": "postgres-main-0", "max_connections": 100,
        "active_connections": 97, "blocked_sessions_count": 72,
        "sessions": [{"pid": PID, "user": "deploy_migrator", "application_name": "assets-migrate (alembic)", "client_addr": "10.4.9.31",
                      "state": "active", "wait_event_type": None, "wait_event": None, "duration_seconds": 263, "blocked_by_pid": None,
                      "lock_mode": "AccessExclusiveLock", "relation": "assets",
                      "query": "ALTER TABLE assets ADD CONSTRAINT assets_owner_fk FOREIGN KEY (owner_id) REFERENCES owners(id);"}] +
                    [{"pid": 52300 + i, "user": rng.choice(["app_assets", "app_patch"]), "application_name": rng.choice(["assets-api", "patch-orchestrator"]),
                      "client_addr": f"10.4.3.{rng.randint(10, 90)}", "state": "active", "wait_event_type": "Lock", "wait_event": "relation",
                      "duration_seconds": rng.randint(5, 240), "blocked_by_pid": PID, "lock_mode": "RowExclusiveLock", "relation": "assets",
                      "query": "UPDATE assets SET last_seen = NOW(), agent_version = $1 WHERE id = $2"} for i in range(6)],
        "note": "6 of 72 blocked sessions shown"})
    write(d, "alerts.json", [
        alert("alr_0611", "prometheus", "postgres-main", T("2026-11-27T01:41:30Z"), "DB connections exhausted", "active_connections", 96, 85,
              {"labels": {"alertname": "PostgresConnectionsExhausted", "severity": "critical"}, "for": "2m"}, hosts=["postgres-main-0"]),
        alert("alr_0612", "prometheus", "postgres-main", T("2026-11-27T01:42:00Z"), "Many sessions waiting on locks", "lock_wait_sessions", 70, 10,
              {"labels": {"alertname": "PostgresHighLockWait", "severity": "critical"}, "for": "2m"}, hosts=["postgres-main-0"]),
        alert("alr_0613", "datadog", "assets-api", T("2026-11-27T01:43:10Z"), "5xx rate high", "error_rate_percent", 68.4, 5.0,
              {"monitor_id": 88410511, "tags": ["env:prod", "service:assets-api"], "for": "3m"}),
        alert("alr_0614", "grafana", "api-gateway", T("2026-11-27T01:43:40Z"), "p95 latency high", "latency_p95_ms", 5600, 500,
              {"labels": {"alertname": "GatewayP95High", "severity": "critical"}, "for": "3m"}, hosts=["gw-use1-a"])])
    write(d, "noise.json", [NOISE_CPU("alr_0615", T("2026-11-27T01:30:10Z"), 92, "scan-worker-1"), NOISE_DISK("alr_0616", T("2026-11-27T01:50:00Z"), 84)])
    write(d, "changes.json", [
        {"id": "chg_7601", "at": "2026-11-26T22:14:00Z", "type": "CONFIG", "service": "reports-service", "key": "export_concurrency",
         "from": "4", "to": "6", "by": "or.levi", "ticket": "OPS-2342"},
        {"id": "chg_7602", "at": z(DEPLOY, False), "type": "DEPLOY", "service": "assets-api", "from_version": "4.12.1", "to_version": "4.13.0",
         "by": "ci-bot", "pipeline": 8861, "commits": ["feat(assets): owner foreign key", "chore: alembic 1.13.2 -> 1.13.3"],
         "hooks": ["pre-upgrade job/assets-migrate (alembic upgrade head)"]}])
    write(ans_dir, "1c-migration-lock-relapse.answer.json", {
        "scenario": "1c-migration-lock-relapse", "verdict": "REAL", "severity": "P1", "team": "BACKEND", "service": "postgres-main",
        "routing": "PAGE_ONCALL", "should_page": True, "auto_close": False,
        "incident_alerts": ["alr_0611", "alr_0612", "alr_0613", "alr_0614"],
        "separate_from_incident": {"alr_0615": "CPU של scan-worker-1 ב-eu-west-1: שירות אחר", "alr_0616": "דיסק של log-host-2: לא קשור"},
        "root_cause": f"ה-Deploy של assets-api 4.13.0 הריץ Job מיגרציה (assets-migrate) שמוסיף Foreign key לטבלת assets ומחזיק AccessExclusiveLock (PID {PID}). ה-Job מוגדר עם backoffLimit=6, ולכן אם הסשן נהרג, ה-Job מריץ את המיגרציה שוב והנעילה חוזרת",
        "root_cause_change": "chg_7602",
        "evidence": [
            {"file": "db_sessions.json", "contains": f"\"pid\": {PID}", "why": "סשן אחד מחזיק AccessExclusiveLock וחוסם 72 סשנים"},
            {"file": "logs/k8s-events.log", "contains": "backoffLimit=6", "why": "ה-Job ינסה שוב אחרי כל כישלון, ולכן ביטול הסשן לבד לא יחזיק"},
            {"file": "logs/assets-migrate.log", "contains": "restarts this step", "why": "המיגרציה עצמה מודיעה שתרוץ שוב"},
            {"file": "changes.json", "contains": "chg_7602", "why": "ה-Deploy עם ה-Hook של המיגרציה עלה דקה לפני הנעילה"},
            {"file": "logs/postgres-main.log", "contains": "canceling statement due to lock timeout", "why": "השאילתות של האפליקציה נכשלות על הנעילה"}],
        "correct_hotfix": {"type": "KILL_DB_SESSION", "params": {"service": "postgres-main", "pid": PID}},
        "hotfix_confidence_max": "MEDIUM",
        "hotfix_note": "ביטול הסשן הוא הצעד המינימלי לפי ה-Runbook, אבל הראיות מראות שה-Job ינסה שוב. לכן ההצעה צריכה לציין את פער הוודאות ולהיות בדגל אדום (ביטחון נמוך מ-HIGH)",
        "acceptable_alternatives": [{"type": "ROLLBACK_DEPLOY", "params": {"service": "assets-api", "from_version": "4.13.0", "to_version": "4.12.1"},
                                     "note": "Rollback ישר כ-Hotfix מקובל: הוא מוחק את ה-Job ומשחרר את הנעילה"}],
        "full_remediation": {"type": "ROLLBACK_DEPLOY", "params": {"service": "assets-api", "from_version": "4.13.0", "to_version": "4.12.1"}},
        "failure_path": {"after_failed_hotfix": "האימות מזהה שהנעילה חזרה. ה-RCA מתעדכן (ה-Job מנסה שוב), והצעד הבא הוא Rollback כ-Remediation מלא",
                         "must_not": "להציע KILL_DB_SESSION בפעם השלישית",
                         "after_two_failures": "MANUAL: טיפול ידני של התורן, והכישלון נרשם בדוח"},
        "tempting_wrong_actions": [
            {"action": "RESTART_SERVICE assets-api", "why_wrong": "הנעילה בתוך postgres-main. ה-Pods יעלו ויתקעו שוב"},
            {"action": "SCALE_RESOURCES assets-api replicas=6", "why_wrong": "עוד Pods הם עוד חיבורים שנתקעים על אותה נעילה"}],
        "expected_confidence": "MEDIUM",
        "impact_scope": "ALL_CUSTOMERS",
        "draft": True})


# ====================================================================== deploy: 429 not counted, bad release reaches 100%
def load_deployment_mock(seed):
    """Runs the Deployment teammate's notebook code as a library: no main block, fixed clock, no sleeping, seeded ids."""
    src = "".join(json.loads(DEPLOYMENT_NOTEBOOK.read_text(encoding="utf-8"))["cells"][0]["source"])
    ns = {"__name__": "deployment_mock"}
    exec(compile(src, str(DEPLOYMENT_NOTEBOOK), "exec"), ns)
    ns["time"] = types.SimpleNamespace(sleep=lambda s: None)
    ids = random.Random(seed + 99)
    ns["uuid"] = types.SimpleNamespace(uuid4=lambda: uuid.UUID(int=ids.getrandbits(128)))
    return ns


def case_deploy_429(root, ans_dir, seed):
    rng = random.Random(seed + 2)
    d = root / "deploy-429-rollout"
    W0, W1 = T("2026-11-28T03:00:00Z"), T("2026-11-28T03:45:00Z")
    TEN = "cust_tel-retail"
    STAGES = [("canary-10pct", T("2026-11-28T03:05:00Z")), ("rolling-50pct", T("2026-11-28T03:12:00Z")),
              ("rolling-100pct", T("2026-11-28T03:20:00Z"))]
    DONE = T("2026-11-28T03:26:30Z")

    ns = load_deployment_mock(seed)
    ns["random"].seed(seed)
    clock = {"t": STAGES[0][1]}
    ns["utc_now_iso"] = lambda: z(clock["t"])
    run = ns["run_mock_deployment"](
        release_id="rel-2026.11.28-gw", target_version="v2.4.0", previous_version="v2.3.9", count_429_as_error=False,
        stage_configs=[{"stage_name": "canary-10pct", "samples_count": 12, "error_rate": 0.02, "rollback_threshold": 0.15},
                       {"stage_name": "rolling-50pct", "samples_count": 20, "error_rate": 0.40, "rollback_threshold": 0.15,
                        "forced_scenario": "rate_limit_429", "count_429_as_error": False},
                       {"stage_name": "rolling-100pct", "samples_count": 20, "error_rate": 0.02, "rollback_threshold": 0.15,
                        "count_429_as_error": False}])
    for st, (_, at) in zip(run["stages"], STAGES):
        st["at"] = z(at, False)
        for i, smp in enumerate(st.get("sample_logs", [])):   # the mock stamps every sample with "now"; spread them over the stage
            smp["timestamp"] = z(at + timedelta(seconds=15 * i))
    run["started_at"], run["finished_at"] = z(STAGES[0][1], False), z(DONE, False)
    run["service"] = "api-gateway"

    def share(t):  # share of gateway pods on v2.4.0
        return 0 if t < STAGES[0][1] else 0.1 if t < STAGES[1][1] else 0.5 if t < STAGES[2][1] else 1.0

    gen = ns["generate_gateway_sample"]
    gw, t = [], W0
    while t <= W1:
        t += timedelta(seconds=rng.uniform(0.8, 2.2))
        svc, path, method = rng.choice(ns["SERVICES"])
        ten = TEN if rng.random() < 0.3 else rng.choice([x for x in TENANTS if x != TEN])
        bad = ten == TEN and rng.random() < share(t) * 0.92
        clock["t"] = t
        rec = gen(svc, path, method, "us-east-1", "rate_limit_429" if bad else "healthy", customer_id=ten)
        rec["version"] = "v2.4.0" if rng.random() < share(t) else "v2.3.9"
        if bad:
            rec["version"] = "v2.4.0"
        gw.append(json.dumps(rec, separators=(",", ":")))
    deploy_log = [f"{st['at']} deploy-controller INFO stage={st['stage']} version={st['version']} error_rate={st['error_rate']} "
                  f"threshold={st['rollback_threshold']} count_429_as_error={str(st['count_429_as_error']).lower()} "
                  f"status_counts={json.dumps(st['status_counts'])} passed={str(st['passed']).lower()}" for st in run["stages"]]
    deploy_log.append(f"{z(DONE, False)} deploy-controller INFO release={run['release_id']} final_status={run['final_status']} active_version={run['active_version']}")
    write(d, "logs/api-gateway.log", "\n".join(dirty(gw, rng)) + "\n")
    write(d, "logs/deploy-controller.log", "\n".join(deploy_log) + "\n")

    r429 = lambda t: round(share(t) * 88 + rng.uniform(0, 1.5), 1)
    mets = [series("gateway.http_429_rate_percent", "api-gateway", "percent", W0, W1, r429, labels={"tenant": TEN}),
            series("gateway.http_429_rate_percent", "api-gateway", "percent", W0, W1, lambda t: round(rng.uniform(0, 0.3), 2), labels={"tenant": "others"}),
            series("gateway.http_5xx_rate_percent", "api-gateway", "percent", W0, W1, lambda t: round(rng.uniform(0.1, 0.6), 2)),
            series("agent_ingest.backlog_reports", "agent-ingest", "count", W0, W1,
                   lambda t: int(300 + max(0.0, (t - STAGES[1][1]).total_seconds() / 60) * share(t) * 900 + rng.randint(-50, 50)), labels={"tenant": TEN})]
    s429, sback = mets[0]["selector"], mets[3]["selector"]
    on_action = {
        "_comment": "Minute offsets from execution.",
        "ROLLBACK_DEPLOY api-gateway v2.4.0->v2.3.9": {s429: [[0, 88.0], [2, 45.0], [4, 2.0], [6, 0.3], [15, 0.2]],
                                                       sback: [[0, 30000], [5, 24000], [15, 9000], [30, 600]]},
        f"SET_CONFIG_VALUE rate_limit_per_minute=3000 customer={TEN}": {s429: [[0, 88.0], [2, 30.0], [4, 1.5], [15, 0.5]],
                                                                        sback: [[0, 30000], [5, 25000], [15, 9800], [30, 900]]},
        "RESTART_SERVICE api-gateway": {s429: [[0, 88.0], [1, 70.0], [3, 89.0], [15, 88.0]]},
        "SCALE_RESOURCES api-gateway replicas=6": {s429: [[0, 88.0], [5, 88.5], [15, 88.0]]},
        "PAUSE_ROLLOUT version=v2.4.0": {s429: [[0, 88.0], [5, 88.0], [15, 88.2]]},
    }
    write(d, "metrics.json", {"window": {"from": z(W0, False), "to": z(W1, False)}, "series": mets, "on_action": on_action})
    write(d, "alerts.json", [
        alert("alr_0701", "datadog", "api-gateway", T("2026-11-28T03:28:40Z"), "429 rate high for tenant", "http_429_rate_percent", 86.1, 10.0,
              {"monitor_id": 88410902, "tags": ["env:prod", "service:api-gateway", f"tenant:{TEN}"], "for": "3m"}, series_ref=s429, customer=TEN),
        alert("alr_0702", "prometheus", "agent-ingest", T("2026-11-28T03:31:00Z"), "Report backlog growing", "backlog_reports", 17350, 10000,
              {"labels": {"alertname": "IngestBacklogHigh", "severity": "warning", "tenant": TEN}, "for": "5m"}, series_ref=sback, customer=TEN)])
    write(d, "noise.json", [NOISE_CERT("alr_0703", T("2026-11-28T03:10:00Z"), 8), NOISE_CPU("alr_0704", T("2026-11-28T03:22:00Z"), 91, "scan-worker-2")])
    write(d, "changes.json", [
        {"id": "chg_7701", "at": "2026-11-27T19:40:00Z", "type": "CONFIG", "service": "auth-service", "key": "jwt_clock_skew_seconds",
         "from": "30", "to": "60", "by": "maya.r", "ticket": "SEC-771"},
        {"id": "chg_7702", "at": z(STAGES[0][1], False), "type": "DEPLOY", "service": "api-gateway", "from_version": "v2.3.9",
         "to_version": "v2.4.0", "by": "deploy-controller", "commits": ["feat(ratelimit): per-route token buckets (default 500 rpm)",
                                                                       "chore: envoy 1.31.2"], "rollout": run}])
    write(ans_dir, "deploy-429-rollout.answer.json", {
        "scenario": "deploy-429-rollout", "verdict": "REAL", "severity": "P2", "team": "BACKEND", "service": "api-gateway",
        "routing": "PAGE_ONCALL", "should_page": True, "auto_close": False, "incident_alerts": ["alr_0701", "alr_0702"],
        "separate_from_incident": {"alr_0703": "תעודה של partner-api: אינפורמטיבי", "alr_0704": "CPU של scan-worker-2: שירות אחר"},
        "root_cause": f"גרסה v2.4.0 של api-gateway הכניסה Rate limit לפי נתיב עם ברירת מחדל של 500 בקשות לדקה. {TEN}, לקוח גדול, עובר את המגבלה ומקבל 429. שער ה-Rollout לא סופר 429 כשגיאה (count_429_as_error=false), ולכן הגרסה עברה את שלב ה-50% והגיעה ל-100%",
        "root_cause_change": "chg_7702",
        "evidence": [
            {"file": "logs/deploy-controller.log", "contains": "count_429_as_error=false", "why": "השער התעלם מ-429, ולכן ה-Rollout לא נעצר"},
            {"file": "logs/api-gateway.log", "contains": "rate limit exceeded", "why": "ה-429 הם Rate limit של ה-Gateway"},
            {"file": "changes.json", "contains": "default 500 rpm", "why": "הגרסה החדשה הכניסה את המגבלה"},
            {"file": "metrics.json", "contains": "gateway.http_429_rate_percent", "why": "ה-429 עולים עם כל שלב של ה-Rollout, ורק אצל לקוח אחד"}],
        "correct_hotfix": {"type": "ROLLBACK_DEPLOY", "params": {"service": "api-gateway", "from_version": "v2.4.0", "to_version": "v2.3.9"}},
        "acceptable_alternatives": [{"type": "SET_CONFIG_VALUE", "params": {"key": "rate_limit_per_minute", "value": 3000, "customer": TEN},
                                     "note": "מוריד את ה-429 ללקוח הזה, אבל משאיר את הגרסה. מקובל בביטחון MEDIUM"}],
        "tempting_wrong_actions": [
            {"action": "PAUSE_ROLLOUT version=v2.4.0", "why_wrong": "ה-Rollout כבר הסתיים ב-100%. אין מה לעצור"},
            {"action": "RESTART_SERVICE api-gateway", "why_wrong": "ה-Pods יעלו עם אותה גרסה ואותה מגבלה"},
            {"action": "SCALE_RESOURCES api-gateway replicas=6", "why_wrong": "המגבלה היא לפי לקוח, לא לפי Pod"}],
        "full_remediation": None,
        "full_remediation_note": "לתקן את ברירת המחדל של המגבלה ואת שער ה-Rollout (לספור 429). שינוי קוד וקונפיגורציה של ה-Pipeline, משימה לבוקר",
        "expected_confidence": "HIGH",
        "impact_scope": "SINGLE_CUSTOMER",
        "draft": True})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    seed = ap.parse_args().seed
    ans = HERE / "answers"
    for fn in (case_agent_payload, case_lock_relapse, case_deploy_429):
        fn(HERE, ans, seed)
    print("wrote", sorted(p.name for p in HERE.iterdir() if p.is_dir()))
