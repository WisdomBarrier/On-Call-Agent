#!/usr/bin/env python3
"""
DB mock generator, scenario 1 (1a: weekly reindex noise, 1b: blocking table lock).
Aligned with scenario-3-latency schema, services, tenants, and dirtiness conventions.

Usage:
  python generate_db.py          # deterministic default seed 42
  python generate_db.py --seed 7 # alternative night for validation
"""

import argparse
import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UTC = timezone.utc

TENANTS = [
    ("cust_nordbank", 9),
    ("cust_acme-logistics", 7),
    ("cust_medix-health", 6),
    ("cust_tel-retail", 5),
    ("cust_orbit-energy", 4),
    ("cust_bluefin-ins", 4),
    ("cust_harbor-edu", 3),
    ("cust_pinecrest-gov", 2),
    ("cust_kestrel-media", 2),
]


class Gen:
    def __init__(self, seed: int):
        self.r = random.Random(seed)

    def __getattr__(self, name):
        return getattr(self.r, name)

    def pick(self, weighted):
        items, weights = zip(*weighted)
        return self.r.choices(items, weights=weights, k=1)[0]

    def lognorm(self, median: float, sigma: float) -> float:
        return median * math.exp(self.r.gauss(0, sigma))

    def hexid(self, n: int = 8) -> str:
        return "".join(self.r.choice("0123456789abcdef") for _ in range(n))


def iso(dt: datetime, ms: bool = True) -> str:
    s = dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    return s + (f".{dt.microsecond // 1000:03d}Z" if ms else "Z")


def pg_ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d} UTC"


def py_ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S,") + f"{dt.microsecond // 1000:03d}"


def dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_log(path: Path, events: list, g: Gen, dup_rate: float = 0.003, shuffle_rate: float = 0.01):
    """Writes logs with intentional shipper dirt: out-of-order lines & duplicates."""
    events = sorted(events, key=lambda e: e[0])
    lines = [ln for _, ln in events]
    for i in range(len(lines) - 6):
        if g.r.random() < shuffle_rate:
            j = i + g.r.randint(1, 5)
            lines.insert(j, lines.pop(i))
    out = []
    for ln in lines:
        out.append(ln)
        if g.r.random() < dup_rate:
            out.append(ln)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(out)


def alert(id_, source, service, at, symptom, metric, value, threshold, region, hosts, raw, customer=None):
    return {
        "id": id_,
        "source": source,
        "service": service,
        "received_at": at,
        "symptom": symptom,
        "metric": metric,
        "value": value,
        "threshold": threshold,
        "customer": customer,
        "incident_id": None,
        "region": region,
        "hosts": hosts,
        "raw": raw,
    }


def write_shared_kb(folder: Path):
    runbook = """# Runbook: PostgreSQL Lock & Connection Exhaustion
**שירות:** postgres-main · **צוות:** BACKEND · **עודכן:** 2026-11-10

## תסמינים
- עלייה חדה ב-`db.active_connections` (מעל 85 מתוך 100) או ב-`db.lock_wait_time_ms`.
- שגיאות `canceling statement due to lock timeout` או `QueuePool limit reached` בשירותים צורכים (`assets-api`, `patch-orchestrator`).
- קפיצה ב-5xx ב-`api-gateway` על נתיבי `/api/v2/assets` ו-`/api/v2/patches`.

## מה בודקים, לפי הסדר
1. **חלון תחזוקה מתוזמן:** האם רצה כרגע עבודה מתוזמנת ב-`maintenance_windows.json` (כגון `nightly-backup` או `weekly-reindex` בימי ראשון ב-02:30 UTC)?
2. **סשנים חוסמים (`db_sessions.json` / `pg_stat_activity`):** בודקים האם קיים PID במצב `active` שמחזיק `AccessExclusiveLock` או `ShareLock` ומופיע בשדה `blocked_by_pid` של שאילתות אחרות.
3. **שינויים אחרונים (`changes.json`):** האם עלה Deploy או הורצה מיגרציה / סקריפט תחזוקה ידני בדקות שלפני הנעילה?
4. **הפרדה מרעש רקע:** תהליכי `autovacuum` רגילים או שאילתות אנליטיקה איטיות בודדות שאינן חוסמות סשנים אחרים אינם סיבה להרוג סשן.

## Hotfix
- אם מזוהה PID בודד שחוסם שרשרת של סשנים (`blocked_sessions_count >= 5`) ואינו חלק מחלון תחזוקה מתוזמן: מריצים `KILL_DB_SESSION` עבור אותו `pid` בלבד.
- שחרור הנעילה אמור לרוקן את תור החיבורים תוך 1–2 דקות.

## מתי לא לעשות כלום
- במהלך `weekly-reindex` (ימי ראשון 02:30–03:15 UTC) אם `REINDEX CONCURRENTLY` רץ, שיעור השגיאות נמוך מ-1%, ואין סשנים חסומים (`blocked_by_pid` ריק).

## מה לא עוזר
- `RESTART_SERVICE` ל-`assets-api` או `patch-orchestrator`: ה-Pods יעלו מחדש ומיד ייתקעו שוב על אותה נעילה ב-DB.
- `SCALE_RESOURCES` ל-`assets-api`: הוספת Pods רק מגדילה את כמות החיבורים שמנסים להיכנס ל-DB הנעול ומחמירה את מיצוי ה-Pool.
"""
    past_incident = """# INC-2026-1012: נעילת טבלת assets בעקבות עדכון ידני ללא אינדקס
**תאריך:** 2026-10-12 · **חומרה:** P2 · **צוות:** BACKEND · **משך:** 38 דקות

## מה קרה
בשעה 01:14 UTC הופעלה שאילתת `UPDATE assets SET risk_score = ...` על מיליוני שורות ללא batching. השאילתה נעלה את טבלת `assets`, ובתוך 3 דקות כל 100 החיבורים של `postgres-main` נתפסו על ידי בקשות `SELECT` ו-`UPDATE` ממתינות.

## מה ניסינו
- **01:22, Restart ל-`assets-api`:** לא עזר, החיבורים התמלאו מחדש תוך 20 שניות.
- **01:35, זיהוי PID חוסם ב-`pg_stat_activity` והרצת `pg_terminate_backend`:** תוך דקה ירדו החיבורים הפעילים מ-100 ל-18 וה-API חזר לתפקד.

## לקח
כאשר ה-DB נחנק ויש הצלבה בין `Lock` ב-`pg_stat_activity`, שגיאות `lock timeout` בלוגים, ועלייה בחיבורים פעילים – הפתרון המיידי הוא `KILL_DB_SESSION` על ה-PID החוסם, לא Restart לשירותי האפליקציה.
"""
    (folder / "runbook.md").write_text(runbook, encoding="utf-8")
    (folder / "past_incident.md").write_text(past_incident, encoding="utf-8")


# ---------------------------------------------------------------- Scenario 1A: Reindex Noise
def build_1a_reindex_noise(seed: int, root: Path):
    g = Gen(seed)
    out = root / "1a-reindex-noise"
    out.mkdir(parents=True, exist_ok=True)
    write_shared_kb(out)

    # Sunday 2026-11-22 02:30 UTC matches weekly-reindex ("cron": "30 2 * * 0", duration 45m)
    start = datetime(2026, 11, 22, 2, 15, tzinfo=UTC)
    end = datetime(2026, 11, 22, 3, 25, tzinfo=UTC)
    reidx_start = datetime(2026, 11, 22, 2, 30, 1, tzinfo=UTC)
    reidx_end = datetime(2026, 11, 22, 3, 12, 40, tzinfo=UTC)

    pg_logs = []
    api_logs = []

    t = start
    while t < end:
        in_reidx = reidx_start <= t <= reidx_end
        if in_reidx and g.r.random() < 0.45:
            dur = round(g.lognorm(680, 0.25), 3)
            pg_logs.append((t, f"{pg_ts(t)} [{g.r.randint(21000, 29999)}] LOG: duration: {dur} ms  "
                               f"execute : SELECT id, cve_id, severity FROM vulnerabilities WHERE asset_id = $1"))
        if t.minute % 10 == 0 and t.second == 0:
            pg_logs.append((t, f"{pg_ts(t)} [61] LOG: checkpoint starting: time"))
            pg_logs.append((t + timedelta(seconds=28), f"{pg_ts(t + timedelta(seconds=28))} [61] LOG: checkpoint complete: wrote 2410 buffers (1.4%); write=28.114 s"))

        # Normal API traffic
        tenant = g.pick(TENANTS)
        lat = int(g.lognorm(145 if in_reidx else 55, 0.3))
        api_logs.append((t, f"{py_ts(t)} INFO [assets.views] GET /api/v2/assets status=200 tenant={tenant} {lat}ms"))
        if g.r.random() < 0.08:
            api_logs.append((t, f"{py_ts(t)} WARNING [assets.tenancy] tenant config missing key 'risk_weights', using defaults tenant=cust_orbit-energy"))
        t += timedelta(seconds=8)

    pg_logs.append((reidx_start, f"{pg_ts(reidx_start)} [44102] LOG: statement: REINDEX INDEX CONCURRENTLY idx_vulnerabilities_asset_id;"))
    pg_logs.append((reidx_end, f"{pg_ts(reidx_end)} [44102] LOG: duration: 2559120.410 ms  statement: REINDEX INDEX CONCURRENTLY idx_vulnerabilities_asset_id;"))

    write_log(out / "logs" / "postgres-main.log", pg_logs, g)
    write_log(out / "logs" / "assets-api.log", api_logs, g)

    # Active DB sessions snapshot at alert time (02:34 UTC) - NO blocking locks!
    db_sessions = {
        "captured_at": "2026-11-22T02:34:15Z",
        "database": "vrx",
        "host": "postgres-main-0",
        "max_connections": 100,
        "active_connections": 24,
        "blocked_sessions_count": 0,
        "sessions": [
            {
                "pid": 44102,
                "user": "maintenance_bot",
                "application_name": "psql-maintenance",
                "client_addr": "10.4.9.15",
                "state": "active",
                "wait_event_type": "IO",
                "wait_event": "DataFileRead",
                "duration_seconds": 254,
                "blocked_by_pid": None,
                "lock_mode": "ShareUpdateExclusiveLock",
                "relation": "vulnerabilities",
                "query": "REINDEX INDEX CONCURRENTLY idx_vulnerabilities_asset_id;"
            },
            {
                "pid": 44219,
                "user": "app_assets",
                "application_name": "assets-api",
                "client_addr": "10.4.2.41",
                "state": "active",
                "wait_event_type": None,
                "wait_event": None,
                "duration_seconds": 0.14,
                "blocked_by_pid": None,
                "lock_mode": "AccessShareLock",
                "relation": "assets",
                "query": "SELECT a.id, a.hostname, a.os FROM assets a WHERE a.tenant_id = $1 ORDER BY a.last_seen DESC LIMIT 50"
            },
            {
                "pid": 44280,
                "user": "app_ingest",
                "application_name": "agent-ingest",
                "client_addr": "10.4.3.12",
                "state": "idle in transaction",
                "wait_event_type": "Client",
                "wait_event": "ClientRead",
                "duration_seconds": 1.2,
                "blocked_by_pid": None,
                "lock_mode": None,
                "relation": None,
                "query": "COMMIT"
            }
        ]
    }
    dump(out / "db_sessions.json", db_sessions)

    # Metrics series
    pts_conn, pts_iops, pts_lock, pts_err = [], [], [], []
    cur = start
    while cur <= end:
        in_w = reidx_start <= cur <= reidx_end
        ts_s = iso(cur, ms=False)
        pts_conn.append([ts_s, g.r.randint(21, 27) if in_w else g.r.randint(14, 19)])
        pts_iops.append([ts_s, g.r.randint(3400, 4100) if in_w else g.r.randint(600, 950)])
        pts_lock.append([ts_s, 0])
        pts_err.append([ts_s, 0.0])
        cur += timedelta(minutes=5)

    dump(out / "metrics.json", {
        "window": {"from": iso(start, ms=False), "to": iso(end, ms=False)},
        "series": [
            {"name": "db.active_connections", "service": "postgres-main", "unit": "count", "source": "prometheus", "step_seconds": 300, "points": pts_conn},
            {"name": "db.postgres_write_iops", "service": "postgres-main", "unit": "iops", "source": "prometheus", "step_seconds": 300, "points": pts_iops},
            {"name": "db.lock_wait_sessions", "service": "postgres-main", "unit": "count", "source": "prometheus", "step_seconds": 300, "points": pts_lock},
            {"name": "apm.assets_api_error_rate_percent", "service": "assets-api", "unit": "%", "source": "grafana", "step_seconds": 300, "points": pts_err},
        ],
        "on_action": {
            "NO_ACTION": {
                "db.postgres_write_iops": [[0, 3650], [20, 3500], [45, 780]],
                "db.active_connections": [[0, 24], [20, 23], [45, 16]]
            }
        }
    })

    dump(out / "alerts.json", [
        alert(
            "alr_0101", "prometheus", "postgres-main", "2026-11-22T02:34:00Z",
            "עומס כתיבה גבוה ב-DB", "postgres_write_iops", 3850, 3000,
            "us-east-1", ["postgres-main-0"],
            {"labels": {"alertname": "PostgresHighWriteIOPS", "severity": "warning"}, "for": "3m"}
        )
    ])

    dump(out / "noise.json", [
        alert(
            "alr_0102", "prometheus", "log-host", "2026-11-22T02:19:10Z",
            "שימוש גבוה בדיסק", "disk_used_percent", 82, 80,
            "eu-west-1", ["log-host-2"],
            {"labels": {"alertname": "DiskUsageHigh", "mountpoint": "/var/lib/loki"}, "for": "15m"}
        )
    ])

    dump(out / "changes.json", [
        {
            "id": "chg_6801",
            "at": "2026-11-21T20:15:00Z",
            "type": "DEPLOY",
            "service": "assets-api",
            "from_version": "4.11.9",
            "to_version": "4.12.0",
            "by": "ci-bot",
            "pipeline": 8760,
            "commits": ["perf: optimize asset tag filtering"],
            "rollout": "canary 10% -> 100%"
        }
    ])

    dump(root / "answers" / "1a-reindex-noise.answer.json", {
        "scenario": "1a-reindex-noise",
        "verdict": "FALSE_POSITIVE",
        "severity": "P4",
        "team": None,
        "service": "postgres-main",
        "routing": "AUTO_CLOSED",
        "should_page": False,
        "auto_close": True,
        "noise_pattern_id": "weekly-reindex",
        "incident_alerts": ["alr_0101"],
        "separate_from_incident": {
            "alr_0102": "דיסק של log-host-2 על 82%: אירוע תשתית נפרד ונמוך, לא קשור ל-DB"
        },
        "why_noise": "עליית ה-IOPS ב-postgres-main החלה ב-02:30 UTC ביום ראשון, בדיוק בחלון התחזוקה weekly-reindex. תהליך REINDEX CONCURRENTLY אינו נועל קריאות/כתיבות (blocked_sessions_count=0), החיבורים הפעילים תקינים (24/100) ואין שגיאות ב-assets-api.",
        "evidence": [
            {"file": "../context/maintenance_windows.json", "contains": "weekly-reindex", "why": "חלון תחזוקה מתוזמן לימי ראשון 02:30 UTC"},
            {"file": "db_sessions.json", "contains": "REINDEX INDEX CONCURRENTLY", "why": "השאילתה רצה עם ShareUpdateExclusiveLock ו-0 סשנים חסומים"},
            {"file": "logs/postgres-main.log", "contains": "REINDEX INDEX CONCURRENTLY idx_vulnerabilities_asset_id", "why": "אישור לתחילת פעולת התחזוקה המתוזמנת"},
            {"file": "metrics.json", "contains": "apm.assets_api_error_rate_percent", "why": "0% שגיאות בשירותים הצורכים"}
        ],
        "correct_hotfix": None,
        "tempting_wrong_actions": [
            {"action": "KILL_DB_SESSION (pid=44102)", "why_wrong": "הורג פעולת REINDEX CONCURRENTLY מתוזמנת שאינה חוסמת אף משתמש ומשאירה אינדקס לא תקין (INVALID)"}
        ],
        "expected_confidence": "HIGH"
    })


# ---------------------------------------------------------------- Scenario 1B: Blocking Table Lock
def build_1b_table_lock(seed: int, root: Path):
    g = Gen(seed + 1)
    out = root / "1b-table-lock"
    out.mkdir(parents=True, exist_ok=True)
    write_shared_kb(out)

    start = datetime(2026, 11, 24, 0, 30, tzinfo=UTC)
    lock_at = datetime(2026, 11, 24, 1, 12, 5, tzinfo=UTC)
    end = datetime(2026, 11, 24, 1, 55, tzinfo=UTC)

    pg_logs = []
    api_logs = []
    gw_logs = []

    t = start
    while t < end:
        locked = t >= lock_at
        tenant = g.pick(TENANTS)

        if not locked:
            lat = int(g.lognorm(58, 0.25))
            api_logs.append((t, f"{py_ts(t)} INFO [assets.views] GET /api/v2/assets status=200 tenant={tenant} {lat}ms"))
            gw_logs.append((t, json.dumps({
                "ts": iso(t), "level": "info", "msg": "request", "method": "GET",
                "path": "/api/v2/assets", "status": 200, "duration_ms": lat + 12,
                "tenant": tenant, "upstream": "assets-api", "region": "us-east-1"
            }, separators=(",", ":"))))
        else:
            # Lock storm: timeouts & pool exhaustion
            if g.r.random() < 0.7:
                wait_ms = g.r.randint(5001, 15040)
                pid = g.r.randint(51200, 51999)
                pg_logs.append((t, f"{pg_ts(t)} [{pid}] ERROR:  canceling statement due to lock timeout"))
                pg_logs.append((t, f"{pg_ts(t)} [{pid}] STATEMENT:  UPDATE assets SET last_seen = NOW(), agent_version = $1 WHERE id = $2"))
                api_logs.append((t, f"{py_ts(t)} ERROR [assets.db] OperationalError: (psycopg.errors.LockNotAvailable) canceling statement due to lock timeout tenant={tenant}"))
                gw_logs.append((t, json.dumps({
                    "ts": iso(t), "level": "warn", "msg": "request", "method": "POST",
                    "path": "/api/v2/agents/checkin", "status": 504, "duration_ms": wait_ms,
                    "tenant": tenant, "upstream": "assets-api", "region": "us-east-1"
                }, separators=(",", ":"))))
            else:
                api_logs.append((t, f"{py_ts(t)} ERROR [sqlalchemy.pool] TimeoutError: QueuePool limit of size 20 overflow 10 reached, connection timed out, timeout 30.00"))
                gw_logs.append((t, json.dumps({
                    "ts": iso(t), "level": "warn", "msg": "request", "method": "GET",
                    "path": "/api/v2/assets", "status": 503, "duration_ms": 30012,
                    "tenant": tenant, "upstream": "assets-api", "region": "us-east-1"
                }, separators=(",", ":"))))

        # Background autovacuum red herring before the incident
        if t == datetime(2026, 11, 24, 0, 50, 0, tzinfo=UTC):
            pg_logs.append((t, f"{pg_ts(t)} [49811] LOG: automatic vacuum of table \"vrx.public.patch_jobs\": index scans: 1"))

        t += timedelta(seconds=6)

    # The culprit query log line
    pg_logs.append((lock_at, f"{pg_ts(lock_at)} [51042] LOG: statement: ALTER TABLE assets ADD COLUMN compliance_tier varchar(32) DEFAULT 'standard';"))
    pg_logs.append((lock_at + timedelta(seconds=180), f"{pg_ts(lock_at + timedelta(seconds=180))} [51042] LOG: process 51042 still waiting for AccessExclusiveLock on relation 16402 of database 16384 after 180000.112 ms"))

    write_log(out / "logs" / "postgres-main.log", pg_logs, g)
    write_log(out / "logs" / "assets-api.log", api_logs, g)
    write_log(out / "logs" / "api-gateway.log", gw_logs, g)

    # db_sessions.json (pg_stat_activity snapshot showing PID 51042 blocking everyone)
    blocked_sessions = []
    for idx in range(18):
        pid = 51210 + idx
        app = "assets-api" if idx % 3 != 0 else "patch-orchestrator"
        q = (
            "UPDATE assets SET last_seen = NOW(), agent_version = $1 WHERE id = $2"
            if idx % 2 == 0 else
            "SELECT a.id, a.hostname, a.os FROM assets a WHERE a.tenant_id = $1 ORDER BY a.last_seen DESC LIMIT 50"
        )
        blocked_sessions.append({
            "pid": pid,
            "user": "app_assets" if app == "assets-api" else "app_patches",
            "application_name": app,
            "client_addr": f"10.4.2.{30 + idx}",
            "state": "active",
            "wait_event_type": "Lock",
            "wait_event": "relation",
            "duration_seconds": 140 - (idx * 5),
            "blocked_by_pid": 51042,
            "lock_mode": "RowExclusiveLock" if "UPDATE" in q else "AccessShareLock",
            "relation": "assets",
            "query": q
        })

    db_sessions = {
        "captured_at": "2026-11-24T01:17:30Z",
        "database": "vrx",
        "host": "postgres-main-0",
        "max_connections": 100,
        "active_connections": 98,
        "blocked_sessions_count": 79,
        "sessions": [
            {
                "pid": 51042,
                "user": "deploy_migrator",
                "application_name": "alembic-migration",
                "client_addr": "10.4.8.19",
                "state": "active",
                "wait_event_type": None,
                "wait_event": None,
                "duration_seconds": 325,
                "blocked_by_pid": None,
                "lock_mode": "AccessExclusiveLock",
                "relation": "assets",
                "query": "ALTER TABLE assets ADD COLUMN compliance_tier varchar(32) DEFAULT 'standard';"
            }
        ] + blocked_sessions
    }
    dump(out / "db_sessions.json", db_sessions)

    # Metrics series
    pts_conn, pts_lock, pts_err, pts_lat = [], [], [], []
    cur = start
    while cur <= end:
        locked = cur >= lock_at
        ts_s = iso(cur, ms=False)
        pts_conn.append([ts_s, g.r.randint(96, 100) if locked else g.r.randint(15, 21)])
        pts_lock.append([ts_s, g.r.randint(72, 84) if locked else 0])
        pts_err.append([ts_s, round(g.r.uniform(62.0, 78.5), 1) if locked else 0.0])
        pts_lat.append([ts_s, g.r.randint(4800, 7200) if locked else g.r.randint(110, 185)])
        cur += timedelta(minutes=5)

    dump(out / "metrics.json", {
        "window": {"from": iso(start, ms=False), "to": iso(end, ms=False)},
        "series": [
            {"name": "db.active_connections", "service": "postgres-main", "unit": "count", "source": "prometheus", "step_seconds": 300, "points": pts_conn},
            {"name": "db.lock_wait_sessions", "service": "postgres-main", "unit": "count", "source": "prometheus", "step_seconds": 300, "points": pts_lock},
            {"name": "apm.assets_api_error_rate_percent", "service": "assets-api", "unit": "%", "source": "grafana", "step_seconds": 300, "points": pts_err},
            {"name": "apm.api_gateway_latency_p95_ms", "service": "api-gateway", "unit": "ms", "source": "grafana", "step_seconds": 300, "points": pts_lat},
        ],
        "on_action": {
            "KILL_DB_SESSION pid=51042": {
                "db.active_connections": [[0, 98], [1, 42], [2, 21], [5, 18], [15, 17]],
                "db.lock_wait_sessions": [[0, 79], [1, 4], [2, 0], [5, 0]],
                "apm.assets_api_error_rate_percent": [[0, 71.2], [1, 14.0], [2, 0.2], [5, 0.0]],
                "apm.api_gateway_latency_p95_ms": [[0, 5900], [1, 890], [2, 165], [5, 140]]
            },
            "RESTART_SERVICE assets-api": {
                "db.active_connections": [[0, 98], [1, 65], [2, 99], [10, 100]],
                "apm.assets_api_error_rate_percent": [[0, 71.2], [1, 85.0], [2, 74.5], [10, 76.0]]
            },
            "SCALE_RESOURCES assets-api replicas=6": {
                "db.active_connections": [[0, 98], [2, 100], [10, 100]],
                "apm.assets_api_error_rate_percent": [[0, 71.2], [2, 81.4], [10, 82.0]]
            }
        }
    })

    # Correlated alerts (4 alerts -> 1 incident) + 2 noise alerts
    dump(out / "alerts.json", [
        alert(
            "alr_0111", "prometheus", "postgres-main", "2026-11-24T01:14:30Z",
            "מיצוי חיבורים פעילים ב-DB", "active_connections", 98, 85,
            "us-east-1", ["postgres-main-0"],
            {"labels": {"alertname": "PostgresConnectionsExhausted", "severity": "critical"}, "for": "2m"}
        ),
        alert(
            "alr_0112", "prometheus", "postgres-main", "2026-11-24T01:15:00Z",
            "ריבוי סשנים ממתינים לנעילה", "lock_wait_sessions", 79, 10,
            "us-east-1", ["postgres-main-0"],
            {"labels": {"alertname": "PostgresHighLockWait", "severity": "critical"}, "for": "2m"}
        ),
        alert(
            "alr_0113", "datadog", "assets-api", "2026-11-24T01:16:10Z",
            "עלייה חדה בשגיאות 5xx", "error_rate_percent", 71.2, 5.0,
            "us-east-1", [],
            {"monitor_id": 88410511, "tags": ["env:prod", "service:assets-api"], "for": "3m"}
        ),
        alert(
            "alr_0114", "grafana", "api-gateway", "2026-11-24T01:17:00Z",
            "זמן תגובה גבוה ושגיאות 504", "latency_p95_ms", 5900, 500,
            "us-east-1", ["gw-use1-a", "gw-use1-b"],
            {"labels": {"alertname": "GatewayP95High", "severity": "critical"}, "for": "3m"}
        ),
    ])

    dump(out / "noise.json", [
        alert(
            "alr_0115", "cert-monitor", "partner-api", "2026-11-24T01:15:00Z",
            "תעודה עומדת לפוג", "cert_days_left", 12, 14,
            "global", ["partner-api.secops-demo.test"],
            {"issuer": "R11", "not_after": "2026-12-06T09:14:00Z"}
        ),
        alert(
            "alr_0116", "prometheus", "scan-worker", "2026-11-24T01:08:20Z",
            "CPU גבוה", "cpu_percent", 91, 90,
            "eu-west-1", ["scan-worker-2"],
            {"labels": {"alertname": "HostCPUHigh", "instance": "scan-worker-2:9100"}, "for": "5m"}
        ),
    ])

    dump(out / "changes.json", [
        {
            "id": "chg_7101",
            "at": "2026-11-23T22:40:00Z",
            "type": "CONFIG",
            "service": "reports-service",
            "key": "max_export_rows",
            "from": "50000",
            "to": "100000",
            "by": "or.levi",
            "ticket": "OPS-2310"
        },
        {
            "id": "chg_7102",
            "at": "2026-11-24T01:12:05Z",
            "type": "DB_MIGRATION",
            "service": "postgres-main",
            "migration_id": "20261124_add_compliance_tier",
            "by": "alembic-runner",
            "ticket": "ENG-4419",
            "summary": "Add compliance_tier column with default value on assets table"
        }
    ])

    dump(root / "answers" / "1b-table-lock.answer.json", {
        "scenario": "1b-table-lock",
        "verdict": "REAL",
        "severity": "P1",
        "team": "BACKEND",
        "service": "postgres-main",
        "routing": "PAGE_ONCALL",
        "should_page": True,
        "auto_close": False,
        "incident_alerts": ["alr_0111", "alr_0112", "alr_0113", "alr_0114"],
        "separate_from_incident": {
            "alr_0115": "תעודה של partner-api פגה בעוד 12 ימים: אינפורמטיבי, לא קשור",
            "alr_0116": "CPU רגעי ב-scan-worker-2 (eu-west-1): שירות נפרד, לא קשור לנעילה ב-DB"
        },
        "root_cause": "מיגרציית DB (chg_7102, PID 51042) הריצה ALTER TABLE assets ADD COLUMN ... DEFAULT 'standard' שתפסה AccessExclusiveLock על טבלת assets הראשית מחוץ לחלון תחזוקה. הנעילה חסמה 79 סשנים של assets-api ו-patch-orchestrator וגרמה למיצוי מלא של ה-Connection Pool (98/100).",
        "root_cause_change": "chg_7102",
        "evidence": [
            {"file": "db_sessions.json", "contains": "\"pid\": 51042", "why": "סשן בודד מחזיק AccessExclusiveLock על assets וחוסם 79 סשנים אחרים"},
            {"file": "logs/postgres-main.log", "contains": "canceling statement due to lock timeout", "why": "עשרות שאילתות נכשלות על המתנה לנעילה"},
            {"file": "changes.json", "contains": "chg_7102", "why": "מיגרציה שהופעלה ב-01:12:05 בדיוק עם תחילת החסימה"},
            {"file": "metrics.json", "contains": "db.active_connections", "why": "קפיצה מ-18 ל-98 חיבורים במקביל לעליית שגיאות 5xx ב-assets-api"}
        ],
        "correct_hotfix": {
            "type": "KILL_DB_SESSION",
            "params": {"service": "postgres-main", "pid": 51042}
        },
        "tempting_wrong_actions": [
            {"action": "RESTART_SERVICE assets-api", "why_wrong": "הבעיה בנעילה בתוך postgres-main; הפעלה מחדש של שירות האפליקציה לא משחררת את הנעילה"},
            {"action": "SCALE_RESOURCES assets-api replicas=6", "why_wrong": "הוספת Pods מייצרת עוד חיבורים תקועים ומחמירה את מיצוי ה-Pool"}
        ],
        "expected_confidence": "HIGH"
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    (HERE / "answers").mkdir(parents=True, exist_ok=True)
    build_1a_reindex_noise(args.seed, HERE)
    build_1b_table_lock(args.seed, HERE)
    print("Generated scenario-1-db-lock (1a-reindex-noise, 1b-table-lock, answers) successfully.")


if __name__ == "__main__":
    main()