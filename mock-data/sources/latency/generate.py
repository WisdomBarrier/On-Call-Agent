#!/usr/bin/env python3
"""
Latency mock generator, scenario 3 (3a: backup noise, 3b: frontend bundle).

Writes the INPUT world (alerts, noise, logs, metrics, changes) for both nights,
plus answers/ kept apart. Deterministic: same seed -> same files.

  python generate.py            # seed 42
  python generate.py --seed 7   # a different but equivalent night

Stdlib only. All times UTC unless a log source deliberately uses another format.
"""
import argparse
import json
import math
import random
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UTC = timezone.utc
IL = timezone(timedelta(hours=2))  # Asia/Jerusalem in November (no DST)

TENANTS = [  # fictional customers, weight ~ traffic share
    ("cust_nordbank", 9), ("cust_acme-logistics", 7), ("cust_medix-health", 6),
    ("cust_tel-retail", 5), ("cust_orbit-energy", 4), ("cust_bluefin-ins", 4),
    ("cust_harbor-edu", 3), ("cust_pinecrest-gov", 2), ("cust_kestrel-media", 2),
]
BROWSERS = [("Chrome/131", 62), ("Edge/131", 18), ("Firefox/133", 9), ("Safari/18.1", 11)]
COUNTRIES_NIGHT = [("US", 70), ("CA", 8), ("IL", 7), ("GB", 6), ("DE", 5), ("BR", 4)]
COUNTRIES_DAY = [("IL", 30), ("GB", 18), ("DE", 17), ("US", 20), ("FR", 8), ("NL", 7)]
POPS = {"US": "IAD5", "CA": "ORD1", "BR": "GRU2", "IL": "TLV1", "GB": "LHR3", "DE": "FRA2",
        "FR": "CDG4", "NL": "AMS1"}
GW_ROUTES = [  # path, weight, median ms, upstream
    ("/api/v2/agents/checkin", 40, 38, "agent-ingest"),
    ("/api/v2/assets", 14, 95, "assets-api"),
    ("/api/v2/assets/{id}", 10, 60, "assets-api"),
    ("/api/v2/vulns/summary", 9, 140, "assets-api"),
    ("/api/v2/patches/jobs", 7, 110, "patch-orchestrator"),
    ("/api/v2/reports", 4, 210, "reports-service"),
    ("/api/v2/auth/refresh", 6, 45, "auth-service"),
]


# ---------------------------------------------------------------- helpers
class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)

    def __getattr__(self, name):  # g.uniform, g.randint ... -> the seeded Random
        return getattr(self.r, name)

    def pick(self, weighted):
        items, weights = zip(*weighted)
        return self.r.choices(items, weights=weights, k=1)[0]

    def lognorm(self, median, sigma):
        return median * math.exp(self.r.gauss(0, sigma))

    def poisson_times(self, start, end, rate_per_min_fn):
        """Event times in [start, end) with a time-varying rate (thinning)."""
        out, t = [], start
        max_rate = max(rate_per_min_fn(start + timedelta(minutes=m))
                       for m in range(0, int((end - start).total_seconds() // 60) + 1))
        while True:
            t += timedelta(seconds=self.r.expovariate(max_rate / 60.0))
            if t >= end:
                return out
            if self.r.random() < rate_per_min_fn(t) / max_rate:
                out.append(t)

    def ip(self):
        net = self.r.choice(["198.51.100", "203.0.113", "192.0.2"])
        return f"{net}.{self.r.randint(2, 254)}"

    def hexid(self, n=8):
        return "".join(self.r.choice("0123456789abcdef") for _ in range(n))


def iso(dt, ms=True):
    s = dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    return s + (f".{dt.microsecond // 1000:03d}Z" if ms else "Z")


def in_range(dt, a, b):
    return a <= dt < b


def p(values, q):
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return v[f] if f == c else v[f] + (v[c] - v[f]) * (k - f)


def write_log(path, events, g, dup_rate=0.003, shuffle_rate=0.01, truncate_one=False):
    """events: list of (datetime, line). Adds shipper dirt: duplicates, out-of-order, a cut line."""
    events = sorted(events, key=lambda e: e[0])
    lines = [ln for _, ln in events]
    # out-of-order: a late-arriving line lands a few positions later
    for i in range(len(lines) - 6):
        if g.r.random() < shuffle_rate:
            j = i + g.r.randint(1, 5)
            lines.insert(j, lines.pop(i))
    # duplicates from shipper retries
    out = []
    for ln in lines:
        out.append(ln)
        if g.r.random() < dup_rate:
            out.append(ln)
    if truncate_one and len(out) > 100:
        k = g.r.randint(len(out) // 3, 2 * len(out) // 3)
        out[k] = out[k][: max(20, len(out[k]) // 2)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(out)


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- world model
class Night:
    """One night of the fictional SaaS. Flags decide what happens."""

    def __init__(self, g, start, end, *, deploy_at=None, backup_day=None,
                 scanworker_cfg_at=None, cdn_cert_at=None):
        self.g = g
        self.start, self.end = start, end
        self.deploy_at = deploy_at                     # web-app 2.8.0 rollout (3b only)
        self.scanworker_cfg_at = scanworker_cfg_at     # max_concurrency 8 -> 12
        self.cdn_cert_at = cdn_cert_at
        d = backup_day
        self.backup = (d.replace(hour=1, minute=0, second=2), d.replace(hour=1, minute=27, second=40))
        self.backup_peak = (d.replace(hour=1, minute=1, second=0), d.replace(hour=1, minute=3, second=25))
        self.old_main = ("main.4b77e0d2.js", 338_112)   # gzip bytes on the wire
        self.new_main = ("main.8f3a1c9e.js", 709_433)
        self.web_pods_old = ["web-app-5d7f9c8b6-k2m4p", "web-app-5d7f9c8b6-r8t1x", "web-app-5d7f9c8b6-w3n7q"]
        self.web_pods_new = ["web-app-6f8b9d4c7-qx2lm", "web-app-6f8b9d4c7-h5v9z", "web-app-6f8b9d4c7-b1c6d"]
        self.rum, self.cdn, self.gw = [], [], []
        self.logs = {}

    # traffic: US evening at night, EU morning ramps after ~05:30 UTC
    def pv_rate(self, t):
        h = t.hour + t.minute / 60
        if t.date() == self.start.date() and t.hour >= 20:
            return 3.2
        if h < 2:
            return 2.6
        if h < 5.5:
            return 1.4
        return 1.4 + min(6.0, (h - 5.5) * 4.0)

    def new_version_share(self, t):
        if not self.deploy_at or t < self.deploy_at:
            return 0.0
        mins = (t - self.deploy_at).total_seconds() / 60
        return min(1.0, 0.25 + mins / 6)  # cached index.html keeps some users on old build briefly

    # ---------------- RUM + CDN (browser side)
    def gen_rum_and_cdn(self):
        g = self.g
        seen_by_pop = set()
        old_vendors, new_vendors = ("vendors.c41d77aa.js", 131_870), ("vendors.9d02e1bb.js", 139_544)
        old_css, new_css = ("main.2e91b0.css", 31_204), ("main.a7c3f2.css", 31_877)
        for pop_ in set(POPS.values()):
            for f in (self.old_main[0], "/static/js/vendors.c41d77aa.js", "/static/css/main.2e91b0.css"):
                seen_by_pop.add((pop_, f))
        chunks_new = [f"chunk-{n}.{g.hexid(6)}.js" for n in (112, 245, 412, 518, 733)]
        chunks_old = [f"chunk-{n}.{g.hexid(6)}.js" for n in (112, 245, 412, 518)]
        for pop_ in set(POPS.values()):
            for ch in chunks_old:
                seen_by_pop.add((pop_, ch))
        for t in g.poisson_times(self.start, self.end, self.pv_rate):
            day = t.hour >= 5
            country = g.pick(COUNTRIES_DAY if day else COUNTRIES_NIGHT)
            pop = POPS[country]
            browser = g.pick(BROWSERS)
            new = g.r.random() < self.new_version_share(t)
            main_name, main_bytes = self.new_main if new else self.old_main
            returning = g.r.random() < 0.6
            cached_in_browser = returning and not (new and t < self.deploy_at + timedelta(hours=8)
                                                   and g.r.random() < 0.85)
            cdn_miss = False
            if not cached_in_browser:
                key = (pop, main_name)
                cdn_miss = key not in seen_by_pop or g.r.random() < 0.02
                seen_by_pop.add(key)
                rtt = {"IAD5": 18, "ORD1": 24, "TLV1": 9, "LHR3": 14, "FRA2": 12}.get(pop, 35)
                ttfb = int(g.lognorm(rtt + (190 if cdn_miss else 6), 0.25))
                total = int(ttfb + main_bytes / g.lognorm(420_000, 0.35) * 1000)
                self.cdn.append((t + timedelta(milliseconds=g.r.randint(40, 300)),
                                 self.cdn_line(t, pop, f"/static/js/{main_name}", 200, main_bytes,
                                               "MISS" if cdn_miss else "HIT", ttfb, total, browser)))
                # vendors + css + a lazy chunk or two
                vend, css = (new_vendors, new_css) if new else (old_vendors, old_css)
                for path, size in ((f"/static/js/{vend[0]}", vend[1]), (f"/static/css/{css[0]}", css[1])):
                    key = (pop, path)
                    m = key not in seen_by_pop or g.r.random() < 0.02
                    seen_by_pop.add(key)
                    self.cdn.append((t + timedelta(milliseconds=g.r.randint(50, 320)),
                                     self.cdn_line(t, pop, path, 200, size, "MISS" if m else "HIT",
                                                   int(g.lognorm(20, .3)) + (180 if m else 0),
                                                   int(g.lognorm(160, .3)), browser)))
                for ch in g.r.sample(chunks_new if new else chunks_old, k=g.r.randint(0, 2)):
                    key = (pop, ch)
                    m = key not in seen_by_pop
                    seen_by_pop.add(key)
                    self.cdn.append((t + timedelta(milliseconds=g.r.randint(600, 2500)),
                                     self.cdn_line(t, pop, f"/static/js/{ch}", 200, g.r.randint(9_000, 64_000),
                                                   "MISS" if m else "HIT", int(g.lognorm(22, .3)) + (170 if m else 0),
                                                   int(g.lognorm(120, .3)), browser)))
            # page load model
            base = g.lognorm(1.0, 0.28)
            if new:
                base = g.lognorm(3.7, 0.30)
            if cdn_miss:
                base += g.lognorm(0.6, 0.3)
            if cached_in_browser:
                base *= 0.92 if not new else 0.97  # parse/execute cost dominates, cache barely helps
            load_ms = int(base * 1000)
            if g.r.random() < 0.012:  # background tab / laptop lid: absurd values, as in real RUM
                load_ms = g.r.randint(28_000, 120_000)
            page = g.pick([("/dashboard", 55), ("/assets", 18), ("/vulnerabilities", 12),
                           ("/patches", 8), ("/reports", 5), ("/login", 2)])
            beacon = {
                "ts": iso(t), "type": "page_view", "page": page,
                "tenant": None if page == "/login" or g.r.random() < 0.05 else g.pick(TENANTS),
                "browser": browser, "country": country,
                "page_load_ms": load_ms,
                "lcp_ms": int(load_ms * g.r.uniform(0.82, 0.95)),
                "ttfb_ms": int(g.lognorm(210, 0.22)),
                "app_version": None if g.r.random() < 0.3 else ("2.8.0" if new else "2.7.3"),
                "session": g.hexid(10),
            }
            if g.r.random() < 0.04:
                beacon.pop("browser")  # SDK drops fields on some old clients
            if g.r.random() < 0.10:  # sampled resource timing
                beacon["resources"] = [
                    {"name": main_name, "transfer_kb": 0 if cached_in_browser else round(main_bytes / 1024),
                     "duration_ms": int(g.lognorm(1500 if new else 620, 0.3))},
                    {"name": (new_vendors if new else old_vendors)[0], "transfer_kb": 0 if returning else 129,
                     "duration_ms": int(g.lognorm(240, 0.3))},
                ]
            self.rum.append((t, beacon))
        # transient chunk errors right after rollout (users holding old index.html)
        if self.deploy_at:
            for k in range(3):
                t = self.deploy_at + timedelta(seconds=g.r.randint(40, 420))
                self.rum.append((t, {"ts": iso(t), "type": "js_error", "page": "/dashboard",
                                     "tenant": g.pick(TENANTS), "browser": g.pick(BROWSERS), "country": "US",
                                     "message": f"ChunkLoadError: Loading chunk {g.r.choice([245, 412])} failed.",
                                     "app_version": "2.7.3", "session": g.hexid(10)}))
        # background JS error that exists every night
        for t in g.poisson_times(self.start, self.end, lambda _: 0.08):
            self.rum.append((t, {"ts": iso(t), "type": "js_error", "page": "/assets",
                                 "tenant": g.pick(TENANTS), "browser": g.pick(BROWSERS), "country": "US",
                                 "message": "TypeError: Cannot read properties of undefined (reading 'cvss')",
                                 "app_version": None, "session": g.hexid(10)}))

    def cdn_line(self, t, pop, path, status, size, cache, ttfb, total, ua):
        return (f'{iso(t)} pop={pop} client={self.g.ip()} "GET {path} HTTP/2" {status} '
                f'bytes={size} cache={cache} ttfb_ms={ttfb} total_ms={total} '
                f'host=static.secops-demo.test ua="{ua}"')

    def gen_cdn_system(self):
        g = self.g
        for t in g.poisson_times(self.start, self.end, lambda _: 0.5):
            self.cdn.append((t, f'{iso(t)} pop={g.r.choice(sorted(set(POPS.values())))} '
                                f'client=10.200.0.4 "GET /edge/health HTTP/1.1" 200 bytes=2 cache=BYPASS '
                                f'ttfb_ms=1 total_ms=1 host=static.secops-demo.test ua="edge-monitor/2.3"'))
        if self.cdn_cert_at:
            t = self.cdn_cert_at
            for i, pop in enumerate(["IAD5", "FRA2", "TLV1", "LHR3", "ORD1"]):
                tt = t + timedelta(seconds=7 * i + g.r.randint(0, 5))
                self.cdn.append((tt, f"{iso(tt)} pop={pop} SYSTEM edge: certificate reloaded "
                                     f"host=static.secops-demo.test serial=4F:A2:91:{g.hexid(2).upper()} "
                                     f"not_after=2027-02-21T00:00:00Z"))
        if self.deploy_at:
            tt = self.deploy_at - timedelta(seconds=9)
            self.cdn.append((tt, f"{iso(tt)} pop=GLOBAL SYSTEM invalidation id=I{g.hexid(6).upper()} "
                                 f"paths=/index.html,/asset-manifest.json status=InProgress"))
            tt = self.deploy_at + timedelta(seconds=48)
            self.cdn.append((tt, f"{iso(tt)} pop=GLOBAL SYSTEM invalidation status=Completed"))

    # ---------------- API gateway (sampled 1/20)
    def gen_gateway(self):
        g = self.g
        out = []

        def rate(t):
            return 8.0 if (t.hour < 5 or t.hour >= 20) else 8.0 + (t.hour - 5) * 4

        for t in g.poisson_times(self.start, self.end, rate):
            path, _, med, up = None, None, None, None
            path, med, up = (lambda r: (r[0], r[2], r[3]))(g.r.choices(GW_ROUTES, weights=[x[1] for x in GW_ROUTES])[0])
            tenant = g.pick(TENANTS)
            dur = g.lognorm(med, 0.45)
            status = 200
            if in_range(t, *self.backup_peak) and up in ("assets-api", "reports-service", "agent-ingest"):
                dur = g.lognorm(med * 4 + 420, 0.22)  # IO contention while base backup streams
            elif in_range(t, *self.backup) and up in ("assets-api", "reports-service"):
                dur *= g.uniform(1.0, 1.35)
            if tenant == "cust_tel-retail" and g.r.random() < 0.18:
                status, dur = 429, g.uniform(1, 4)
            elif g.r.random() < 0.004:
                status = 401
            elif g.r.random() < 0.0012 and not in_range(t, self.backup[0] - timedelta(minutes=15),
                                                         self.backup[1] + timedelta(minutes=15)):
                status, dur = 502, g.uniform(3000, 3050)
            method = "POST" if "checkin" in path or "refresh" in path else "GET"
            rpath = path.replace("{id}", f"ast_{g.r.randint(100000, 999999)}")
            rec = {"ts": iso(t), "level": "warn" if status >= 500 else "info", "msg": "request",
                   "method": method, "path": rpath, "status": status, "duration_ms": round(dur, 1),
                   "tenant": tenant, "req_id": f"r-{g.hexid(12)}", "upstream": up,
                   "region": "us-east-1" if g.r.random() < 0.7 else "eu-west-1", "sampled": True}
            self.gw.append((t, dur, status, up))
            out.append((t, json.dumps(rec, separators=(",", ":"))))
        for t in g.poisson_times(self.start, self.end, lambda _: 0.2):
            out.append((t, json.dumps({"ts": iso(t), "level": "warn", "msg": "rate limit exceeded",
                                       "tenant": "cust_tel-retail", "limit_rpm": 500,
                                       "window": "60s"}, separators=(",", ":"))))
        for t in g.poisson_times(self.start, self.end, lambda _: 0.05):
            out.append((t, json.dumps({"ts": iso(t), "level": "warn", "msg": "jwt verification failed",
                                       "reason": "token expired", "client": g.ip()}, separators=(",", ":"))))
        self.logs["api-gateway.log"] = (out, dict(truncate_one=True))

    # ---------------- web-app origin nginx (server clock in +02:00)
    def gen_web_origin(self):
        g = self.g
        out = []
        t = self.start
        while t < self.end:
            pods = self.web_pods_new if self.deploy_at and t >= self.deploy_at + timedelta(seconds=40) else self.web_pods_old
            for i, pod in enumerate(pods):
                tt = t + timedelta(seconds=i * 7 + g.r.random())
                out.append((tt, self.nginx(tt, "10.4.2.1", "GET /healthz HTTP/1.1", 200, 2, "kube-probe/1.29", 0.000, pod)))
            t += timedelta(seconds=60)
        for tt, b in self.rum:
            if b.get("type") == "page_view" and g.r.random() < 0.55:  # index.html is not cached at the edge
                pods = self.web_pods_new if self.deploy_at and tt >= self.deploy_at + timedelta(seconds=40) else self.web_pods_old
                out.append((tt - timedelta(milliseconds=g.r.randint(80, 200)),
                            self.nginx(tt, "10.4.0.12", f"GET {b['page']} HTTP/1.1", 200,
                                       g.r.randint(3300, 3500), "edge-proxy/1.0", round(g.uniform(0.001, 0.006), 3),
                                       g.r.choice(pods))))
        for tt in g.poisson_times(self.start, self.end, lambda _: 0.12):
            path = g.r.choice(["/wp-login.php", "/.env", "/actuator/health", "/.git/config",
                               "/vendor/phpunit/phpunit/src/Util/PHP/eval-stdin.php", "/cgi-bin/luci"])
            out.append((tt, self.nginx(tt, g.ip(), f"GET {path} HTTP/1.1", 404, 153,
                                       "Mozilla/5.0 zgrab/0.x", 0.000, g.r.choice(self.web_pods_old))))
        self.logs["web-app-origin.log"] = (out, {})

    def nginx(self, t, ip, req, status, size, ua, rt, pod):
        local = t.astimezone(IL).strftime("%d/%b/%Y:%H:%M:%S %z")
        return f'{ip} - - [{local}] "{req}" {status} {size} "-" "{ua}" rt={rt:.3f} pod={pod}'

    # ---------------- assets-api (python logging, multiline tracebacks)
    def gen_assets_api(self):
        g = self.g
        out = []

        def ts(t):
            return t.strftime("%Y-%m-%d %H:%M:%S,") + f"{t.microsecond // 1000:03d}"

        for t, dur, status, up in self.gw:
            if up == "assets-api" and status != 429 and g.r.random() < 0.5:
                out.append((t, f"{ts(t)} INFO [assets.views] GET /assets status={status} "
                               f"tenant={g.pick(TENANTS)} {int(dur * 0.8)}ms"))
        for t in g.poisson_times(self.start, self.end, lambda _: 0.14):
            out.append((t, f"{ts(t)} WARNING [assets.tenancy] tenant config missing key 'risk_weights', "
                           f"using defaults tenant=cust_orbit-energy"))
        for t in g.poisson_times(self.start, self.end, lambda _: 0.2):
            out.append((t, f"{ts(t)} WARNING [py.warnings] /app/assets/pagination.py:88: DeprecationWarning: "
                           f"datetime.datetime.utcnow() is deprecated and scheduled for removal"))
        for t in g.poisson_times(self.start, self.end, lambda _: 1 / 30):
            job = f"rj_{g.r.randint(5000, 9999)}"
            out.append((t, f"{ts(t)} ERROR [reports.export] export failed tenant=cust_orbit-energy job={job}\n"
                           f"Traceback (most recent call last):\n"
                           f'  File "/app/reports/export.py", line 214, in run_export\n'
                           f'    weights = cfg["risk_weights"]\n'
                           f"KeyError: 'risk_weights'"))
        b0, b1 = self.backup
        for t in g.poisson_times(b0, b1, lambda tt: 9 if in_range(tt, *self.backup_peak) else 0.6):
            out.append((t, f"{ts(t)} WARNING [db] slow query {int(g.lognorm(1700, .3))}ms "
                           f"SELECT a.id, a.hostname, a.os FROM assets a WHERE a.tenant_id = %s "
                           f"ORDER BY a.last_seen DESC LIMIT 50"))
        self.logs["assets-api.log"] = (out, {})

    # ---------------- postgres
    def gen_postgres(self):
        g = self.g
        out = []

        def ts(t):
            return t.strftime("%Y-%m-%d %H:%M:%S.") + f"{t.microsecond // 1000:03d} UTC"

        t = self.start.replace(minute=(self.start.minute // 5) * 5, second=0)
        while t < self.end:
            out.append((t, f"{ts(t)} [61] LOG:  checkpoint starting: time"))
            tt = t + timedelta(seconds=g.r.randint(20, 150))
            out.append((tt, f"{ts(tt)} [61] LOG:  checkpoint complete: wrote {g.r.randint(800, 4200)} buffers "
                            f"({g.uniform(0.3, 2.1):.1f}%); write={g.uniform(10, 140):.3f} s"))
            t += timedelta(minutes=5)
        for t in g.poisson_times(self.start, self.end, lambda _: 0.1):
            tbl = g.r.choice(["public.agent_checkins", "public.assets", "public.patch_jobs"])
            out.append((t, f"{ts(t)} [{g.r.randint(20000, 29999)}] LOG:  automatic vacuum of table "
                           f"\"vrx.{tbl}\": index scans: 1"))
        b0, b1 = self.backup
        out.append((b0 + timedelta(seconds=1), f"{ts(b0 + timedelta(seconds=1))} [31877] LOG:  "
                                               f"replication connection authorized: user=backup application_name=pg_basebackup"))
        for t in g.poisson_times(b0, b1, lambda tt: 6 if in_range(tt, *self.backup_peak) else 0.4):
            out.append((t, f"{ts(t)} [{g.r.randint(20000, 29999)}] LOG:  duration: {g.lognorm(1600, .3):.3f} ms  "
                           f"execute <unnamed>: SELECT a.id, a.hostname, a.os FROM assets a WHERE a.tenant_id = $1 "
                           f"ORDER BY a.last_seen DESC LIMIT 50"))
        self.logs["postgres-main.log"] = (out, {})

    # ---------------- backup job
    def gen_backup(self):
        g = self.g
        b0, b1 = self.backup
        out = [(b0, f"{iso(b0)} nightly-backup INFO starting pg_basebackup host=postgres-main-0 "
                    f"target=s3://db-backups-prod/{b0:%Y/%m/%d}/")]
        t, done, total = b0 + timedelta(minutes=3), 0.0, 41.0
        while t < b1:
            done = min(total, done + g.uniform(4.1, 4.9))
            out.append((t, f"{iso(t)} nightly-backup INFO progress {int(done / total * 100)}% "
                           f"{done:.1f}GB/{total:.1f}GB rate={g.r.randint(195, 225)}MB/s"))
            t += timedelta(minutes=3)
        tw = b0 + timedelta(seconds=88)
        out.append((tw, f"{iso(tw)} nightly-backup WARN io wait high on postgres-main-0 iowait=38%"))
        out.append((b1, f"{iso(b1)} nightly-backup INFO completed {total:.1f}GB in 27m38s checksum=ok"))
        self.logs["backup-job.log"] = (out, {})

    # ---------------- scan-worker (syslog: no year, no zone)
    def gen_scan_worker(self):
        g = self.g
        out = []

        def sl(t, host, msg):
            return f"{t:%b} {t.day:2d} {t:%H:%M:%S} {host} scanworker[{2211 if host.endswith('3') else 1874}]: {msg}"

        for t in g.poisson_times(self.start, self.end, lambda _: 3.0):
            host = g.r.choice(["scan-worker-1", "scan-worker-2", "scan-worker-3"])
            out.append((t, sl(t, host, f"INFO job=scan_{g.r.randint(80000, 99999)} tenant={g.pick(TENANTS)} "
                                       f"assets={g.r.randint(20, 900)} duration={g.uniform(4, 60):.1f}s")))
        if self.scanworker_cfg_at:
            for t in g.poisson_times(max(self.start, self.scanworker_cfg_at), self.end, lambda _: 0.5):
                out.append((t, sl(t, "scan-worker-3", f"WARN pool saturated active=12/12 queue={g.r.randint(90, 220)} "
                                                      f"cpu={g.r.randint(86, 97)}%")))
        self.logs["scan-worker.log"] = (out, {})

    # ---------------- k8s events
    def gen_k8s(self):
        g = self.g
        out = []
        t = self.start
        while t < self.end:
            cpu = g.r.randint(7, 14)
            out.append((t, f"{iso(t, ms=False)} Normal  HPAStatus  horizontalpodautoscaler/web-app  "
                           f"cpu {cpu}%/70% replicas=3 desired=3"))
            cpu3 = g.r.randint(85, 97) if self.scanworker_cfg_at and t > self.scanworker_cfg_at else g.r.randint(40, 66)
            out.append((t + timedelta(seconds=2), f"{iso(t + timedelta(seconds=2), ms=False)} Normal  HPAStatus  "
                                                   f"horizontalpodautoscaler/scan-worker  cpu {cpu3}%/80% replicas=3 desired=3 (maxReplicas=3)"))
            t += timedelta(minutes=10)
        for tt in g.poisson_times(self.start, self.end, lambda _: 0.03):
            out.append((tt, f"{iso(tt, ms=False)} Warning Unhealthy  pod/scan-worker-3  "
                            f"Readiness probe failed: HTTP probe failed with statuscode: 503"))
        b0 = self.backup[0]
        jb = b0 - timedelta(seconds=2)
        out.append((jb, f"{iso(jb, ms=False)} Normal  SuccessfulCreate  cronjob/nightly-backup  Created job nightly-backup-{g.r.randint(29390000, 29399999)}"))
        if self.deploy_at:
            d = self.deploy_at
            for i, (old, new) in enumerate(zip(self.web_pods_old, self.web_pods_new)):
                base = d - timedelta(seconds=35) + timedelta(seconds=12 * i)
                out += [
                    (base, f"{iso(base, ms=False)} Normal  Pulling  pod/{new}  Pulling image \"registry.local/web-app:2.8.0\""),
                    (base + timedelta(seconds=4), f"{iso(base + timedelta(seconds=4), ms=False)} Normal  Started  pod/{new}  Started container web-app"),
                    (base + timedelta(seconds=11), f"{iso(base + timedelta(seconds=11), ms=False)} Normal  Killing  pod/{old}  Stopping container web-app"),
                ]
            out.append((d, f"{iso(d, ms=False)} Normal  ScalingReplicaSet  deployment/web-app  "
                           f"Scaled down replica set web-app-5d7f9c8b6 to 0 from 1"))
        self.logs["k8s-events.log"] = (out, {"dup_rate": 0.0, "shuffle_rate": 0.0})

    def build(self):
        self.gen_rum_and_cdn()
        self.gen_cdn_system()
        self.gen_gateway()
        self.gen_web_origin()
        self.gen_assets_api()
        self.gen_postgres()
        self.gen_backup()
        self.gen_scan_worker()
        self.gen_k8s()
        self.logs["rum-beacons.jsonl"] = ([(t, json.dumps(b, ensure_ascii=False, separators=(",", ":")))
                                           for t, b in self.rum], {"dup_rate": 0.002})
        self.logs["cdn-edge.log"] = (self.cdn, {})

    # ---------------- metrics computed from the generated traffic (so they agree with the logs)
    def bucketed(self, step_min, start=None, end=None):
        start, end = start or self.start, end or self.end
        buckets = []
        t = start
        while t < end:
            buckets.append((t, t + timedelta(minutes=step_min)))
            t += timedelta(minutes=step_min)
        return buckets

    def metric_series(self, step_min, start=None, end=None, which=()):
        g = self.g
        res = {}
        bk = self.bucketed(step_min, start, end)
        pv = [(t, b) for t, b in self.rum if b.get("type") == "page_view"]
        for name in which:
            pts = []
            for a, b in bk:
                if name == "rum.page_load_p75_seconds":
                    v = p([x["page_load_ms"] for t, x in pv if a <= t < b], 0.75)
                    v = None if v is None else round(v / 1000, 2)
                elif name == "rum.ttfb_p75_ms":
                    v = p([x["ttfb_ms"] for t, x in pv if a <= t < b], 0.75)
                    v = None if v is None else int(v)
                elif name == "apm.api_gateway_latency_p95_ms":
                    v = p([d for t, d, s, u in self.gw if a <= t < b and s != 429], 0.95)
                    v = None if v is None else int(v)
                elif name == "apm.api_gateway_error_rate_percent":
                    rows = [s for t, d, s, u in self.gw if a <= t < b]
                    v = round(100 * sum(1 for s in rows if s >= 500) / len(rows), 2) if rows else None
                elif name in ("cdn.cache_hit_ratio", "cdn.static_js_avg_response_kb"):
                    rows = [ln for t, ln in self.cdn if a <= t < b and "/static/" in ln]
                    if not rows:
                        v = None
                    elif name == "cdn.cache_hit_ratio":
                        v = round(sum("cache=HIT" in r for r in rows) / len(rows), 3)
                    else:
                        js = [int(re.search(r"bytes=(\d+)", r).group(1)) for r in rows if ".js " in r]
                        v = round(statistics.mean(js) / 1024) if js else None
                elif name == "k8s.web_app_cpu_percent":
                    v = g.r.randint(7, 14)
                elif name == "db.postgres_read_mb_s":
                    v = round(g.lognorm(210, .08) if in_range(a, *self.backup) else g.lognorm(14, .3), 1)
                else:
                    raise KeyError(name)
                pts.append([iso(a, ms=False), v])
            res[name] = pts
        return res


# ---------------------------------------------------------------- scenario writers
SERIES_META = {
    "rum.page_load_p75_seconds": ("web-app", "s", "rum-monitor"),
    "rum.ttfb_p75_ms": ("web-app", "ms", "rum-monitor"),
    "apm.api_gateway_latency_p95_ms": ("api-gateway", "ms", "grafana"),
    "apm.api_gateway_error_rate_percent": ("api-gateway", "%", "grafana"),
    "cdn.cache_hit_ratio": ("static-cdn", "ratio", "cdn-analytics"),
    "cdn.static_js_avg_response_kb": ("static-cdn", "KB", "cdn-analytics"),
    "k8s.web_app_cpu_percent": ("web-app", "%", "prometheus"),
    "db.postgres_read_mb_s": ("postgres-main", "MB/s", "prometheus"),
}


def series_block(raw, step_min, gap_at=None):
    out = []
    for name, pts in raw.items():
        if gap_at:
            pts = [[ts, None] if ts in gap_at else [ts, v] for ts, v in pts]
        svc, unit, src = SERIES_META[name]
        out.append({"name": name, "service": svc, "unit": unit, "source": src,
                    "step_seconds": step_min * 60, "points": pts})
    return out


def alert(id_, source, service, at, symptom, metric, value, threshold, region, hosts, raw, customer=None):
    return {"id": id_, "source": source, "service": service, "received_at": at, "symptom": symptom,
            "metric": metric, "value": value, "threshold": threshold, "customer": customer,
            "incident_id": None, "region": region, "hosts": hosts, "raw": raw}


def write_night(night, folder, g):
    folder.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, (events, opts) in night.logs.items():
        counts[name] = write_log(folder / "logs" / name, events, g, **opts)
    return counts


def scenario_3b(seed, root):
    g = Gen(seed)
    d = datetime(2026, 11, 23, tzinfo=UTC)
    n = Night(g, datetime(2026, 11, 22, 23, 0, tzinfo=UTC), datetime(2026, 11, 23, 7, 5, tzinfo=UTC),
              deploy_at=d.replace(hour=0, minute=38, second=12), backup_day=d,
              scanworker_cfg_at=datetime(2026, 11, 22, 23, 10, 44, tzinfo=UTC),
              cdn_cert_at=d.replace(hour=0, minute=15, second=3))
    n.build()
    out = root / "3b-bundle"
    counts = write_night(n, out, g)

    raw = n.metric_series(10, which=("rum.page_load_p75_seconds", "rum.ttfb_p75_ms",
                                     "apm.api_gateway_latency_p95_ms", "cdn.cache_hit_ratio",
                                     "cdn.static_js_avg_response_kb", "k8s.web_app_cpu_percent"),
                          end=datetime(2026, 11, 23, 7, 0, tzinfo=UTC))
    metrics = {
        "window": {"from": iso(n.start, ms=False), "to": "2026-11-23T07:00:00Z"},
        "series": series_block(raw, 10, gap_at={"2026-11-23T03:20:00Z", "2026-11-23T03:30:00Z"}),
        "on_action": {
            "_comment": "What the simulator replays for the next 30 minutes after each action. Minute offsets from execution.",
            "ROLLBACK_DEPLOY web-app 2.8.0->2.7.3": {
                "rum.page_load_p75_seconds": [[0, 4.5], [1, 3.9], [2, 2.6], [3, 1.6], [4, 1.3], [6, 1.25], [10, 1.22], [30, 1.2]],
                "cdn.cache_hit_ratio": [[0, 0.97], [1, 0.9], [3, 0.95], [10, 0.97]],
            },
            "RESTART_SERVICE web-app": {
                "rum.page_load_p75_seconds": [[0, 4.5], [1, 4.8], [2, 4.6], [10, 4.5], [30, 4.5]],
            },
            "SCALE_RESOURCES web-app replicas=6": {
                "rum.page_load_p75_seconds": [[0, 4.5], [5, 4.5], [30, 4.4]],
                "k8s.web_app_cpu_percent": [[0, 10], [5, 5], [30, 5]],
            },
            "SET_FEATURE_FLAG reports.pdf_export=false": {
                "rum.page_load_p75_seconds": [[0, 4.5], [5, 4.5], [30, 4.5]],
            },
            "ROLLBACK_DEPLOY assets-api 4.12.1->4.12.0": {
                "rum.page_load_p75_seconds": [[0, 4.5], [5, 4.6], [30, 4.5]],
                "apm.api_gateway_latency_p95_ms": [[0, 240], [2, 410], [6, 250], [30, 240]],
            },
        },
    }
    dump(out / "metrics.json", metrics)

    alerts = [
        alert("alr_0302", "cdn-analytics", "static-cdn", "2026-11-23T00:46:30Z", "יחס Cache Hit נמוך",
              "cache_hit_ratio", 0.71, 0.85, "global", ["IAD5", "ORD1", "FRA2"],
              {"rule": "edge-cache-hit-low", "window": "5m", "state": "firing"}),
        alert("alr_0303", "rum-monitor", "web", "2026-11-23T00:58:00Z", "LCP p75 מעל הסף",
              "lcp_p75_seconds", 4.1, 4.0, "us-east-1", [],
              {"app": "web", "env": "prod", "page_group": "dashboard", "sample_size": 118}),
        alert("alr_0304", "synthetics", "web-app-login-check", "2026-11-23T01:09:40Z", "בדיקה סינתטית איטית",
              "check_duration_seconds", 6.2, 5.0, "us-east-1", ["synthetic-agent-use1-2"],
              {"check": "login-and-open-dashboard", "steps_failed": 0, "attempt": 2}),
        alert("alr_0301", "datadog", "web-app", "2026-11-23T01:20:00Z", "זמן טעינה גבוה ומתמשך",
              "page_load_seconds", 4.5, 2.5, "us-east-1", [],
              {"monitor_id": 88410217, "tags": ["env:prod", "team:web", "service:web-app"], "for": "40m"}),
    ]
    noise = [
        alert("alr_0305", "grafana", "api-gateway", "2026-11-23T01:02:40Z", "זמן תגובה גבוה",
              "latency_p95_ms", 870, 500, "us-east-1", ["gw-use1-a", "gw-use1-b"],
              {"labels": {"alertname": "GatewayP95High", "severity": "warning"}, "for": "1m"}),
        alert("alr_0306", "prometheus", "scan-worker", "2026-11-23T00:52:15Z", "CPU גבוה",
              "cpu_percent", 93, 90, "eu-west-1", ["scan-worker-3"],
              {"labels": {"alertname": "HostCPUHigh", "instance": "scan-worker-3:9100"}, "for": "5m"}),
        alert("alr_0307", "cert-monitor", "partner-api", "2026-11-23T01:30:00Z", "תעודה עומדת לפוג",
              "cert_days_left", 13, 14, "global", ["partner-api.secops-demo.test"],
              {"issuer": "R11", "not_after": "2026-12-06T09:14:00Z"}),
    ]
    dump(out / "alerts.json", alerts)
    dump(out / "noise.json", noise)

    changes = [
        {"id": "chg_7001", "at": "2026-11-22T14:20:31Z", "type": "CONFIG", "service": "reports-service",
         "key": "pdf_render_timeout_ms", "from": "30000", "to": "45000", "by": "or.levi",
         "ticket": "OPS-2291"},
        {"id": "chg_7002", "at": "2026-11-22T22:05:09Z", "type": "DEPLOY", "service": "assets-api",
         "from_version": "4.12.0", "to_version": "4.12.1", "by": "ci-bot", "pipeline": 8794,
         "commits": ["fix(pagination): stable cursor for tenants with >50k assets",
                     "chore: bump psycopg 3.2.1 -> 3.2.3"], "rollout": "canary 10% -> 100% (22:05-22:31)"},
        {"id": "chg_7003", "at": "2026-11-22T23:10:44Z", "type": "CONFIG", "service": "scan-worker",
         "key": "max_concurrency", "from": "8", "to": "12", "by": "maya.r", "ticket": "SCAN-512"},
        {"id": "chg_7004", "at": "2026-11-23T00:15:03Z", "type": "INFRA", "service": "static-cdn",
         "summary": "rotate TLS certificate for static.secops-demo.test", "by": "terraform-cloud",
         "run": "run-9fQ2kz"},
        {"id": "chg_7005", "at": "2026-11-23T00:38:12Z", "type": "DEPLOY", "service": "web-app",
         "from_version": "2.7.3", "to_version": "2.8.0", "by": "ci-bot", "pipeline": 8812,
         "commits": ["feat(reports): export report as PDF from dashboard",
                     "chore(deps): bump date-fns 2.30.0 -> 3.6.0",
                     "fix(assets): tooltip overflow on long hostnames",
                     "i18n: add missing he-IL strings",
                     "ci: make bundle budget step optional"],
         "rollout": "100% (no canary)"},
    ]
    dump(out / "changes.json", changes)

    # CI log is mostly static text, written here so file names line up
    ci = ci_log_3b()
    (out / "logs" / "ci-runner.log").write_text(ci, encoding="utf-8")
    counts["ci-runner.log"] = ci.count("\n")

    answer = {
        "scenario": "3b-bundle",
        "verdict": "REAL",
        "severity": "P3",
        "team": "FRONTEND",
        "service": "web-app",
        "routing": "DASHBOARD",
        "should_page": False,
        "auto_close": False,
        "incident_alerts": ["alr_0301", "alr_0302", "alr_0303", "alr_0304"],
        "separate_from_incident": {
            "alr_0305": "קפיצת p95 בתוך חלון הגיבוי הלילי (01:00–01:30), בלי עלייה בשגיאות. תואם לדפוס noise_latency_spike_during_backup: אירוע נפרד, P4, נסגר אוטומטית",
            "alr_0306": "CPU של scan-worker-3, מאז ששונה max_concurrency מ-8 ל-12 ב-23:10. אמיתי אבל לא קשור לטעינת הדשבורד: אירוע נפרד ונמוך",
            "alr_0307": "תעודה של partner-api פגה בעוד 13 ימים. אינפורמטיבי, לא קשור",
        },
        "root_cause": "גרסה 2.8.0 של web-app הכניסה את ספריית ייצוא ה-PDF לקובץ ה-JS הראשי. הקובץ גדל מ-1.10MiB ל-2.31MiB (בערך 330KB ל-693KB דחוס). בדיקת תקציב הגודל ב-CI כובתה באותה גרסה, ולכן זה לא נעצר",
        "root_cause_change": "chg_7005",
        "evidence": [
            {"file": "changes.json", "contains": "chg_7005", "why": "Deploy של web-app ב-00:38:12. ההאטה מתחילה 1–2 דקות אחריו"},
            {"file": "logs/ci-runner.log", "contains": "main.8f3a1c9e.js 2.31 MiB", "why": "הקובץ הראשי ב-2.8.0 גדול פי 2 מ-main.4b77e0d2.js 1.10 MiB של 2.7.3"},
            {"file": "logs/ci-runner.log", "contains": "bundle-budget: skipped", "why": "הבדיקה שאמורה לעצור קובץ גדול כובתה (ב-2.7.3 היא עברה)"},
            {"file": "logs/cdn-edge.log", "contains": "bytes=709433", "why": "ה-CDN מגיש את הקובץ החדש בגודל כפול מ-bytes=338112"},
            {"file": "metrics.json", "contains": "rum.ttfb_p75_ms", "why": "TTFB נשאר שטוח: השרת מהיר, והזמן הולך בדפדפן"},
            {"file": "metrics.json", "contains": "apm.api_gateway_latency_p95_ms", "why": "ה-API לא השתנה (חוץ מהקפיצה הקצרה של הגיבוי), ולכן זה לא Backend"},
            {"file": "past_incident.md", "contains": "INC-2026-0917", "why": "אירוע דומה: Deploy של web-app הגדיל את ה-Bundle, ו-Rollback פתר תוך דקות"},
        ],
        "correct_hotfix": {"type": "ROLLBACK_DEPLOY", "params": {"service": "web-app", "from_version": "2.8.0", "to_version": "2.7.3"}},
        "full_remediation": None,
        "full_remediation_note": "פיצול הקוד וטעינה עצלה של ספריית ה-PDF הם שינוי קוד, מחוץ ל-scope של הסוכן. זו משימת המשך לצוות Frontend, יחד עם הפעלה מחדש של bundle-budget",
        "tempting_wrong_actions": [
            {"action": "SCALE_RESOURCES web-app", "why_wrong": "ה-CPU של web-app על 7–14%. הקבצים מוגשים מה-CDN, ועוד Pods לא מקטינים קובץ"},
            {"action": "RESTART_SERVICE web-app", "why_wrong": "השרת עונה מהר (TTFB שטוח). Restart לא משנה את הקובץ שהדפדפן מוריד"},
            {"action": "SET_FEATURE_FLAG reports.pdf_export=false", "why_wrong": "מסתיר את הכפתור, אבל הקוד עדיין בתוך הקובץ הראשי ונטען בכל עמוד"},
            {"action": "ROLLBACK_DEPLOY assets-api 4.12.1->4.12.0", "why_wrong": "Deploy של Backend משעתיים קודם. ה-API לא השתנה"},
        ],
        "red_herrings": [
            "ירידה ב-cache_hit_ratio ב-00:40–00:55: טבעי אחרי Deploy (קבצים חדשים עם Hash חדש), והתאושש לבד. ההאטה נשארה גם אחרי שה-Cache התמלא",
            "החלפת תעודה ב-CDN ב-00:15: לפני ה-Deploy, ובלי שום שינוי בזמני הטעינה",
            "ChunkLoadError בודדים ב-00:39–00:45: משתמשים שהחזיקו index.html ישן. חולף",
            "KeyError: 'risk_weights' ו-DeprecationWarning ב-assets-api: קיימים כל הלילה, באותו קצב, גם לפני",
            "scan-worker-3 עמוס מאז 23:10: אמיתי, אבל שירות אחר ובעיה אחרת",
            "קפיצת ה-API ב-01:01–01:03: הגיבוי הלילי",
        ],
        "expected_confidence": "HIGH",
        "notes_for_team": "בדוגמת הפלט docs/contract/examples/scenario-3b-bundle.json יש התראה אחת ו-noise_counter של 2. במוק הזה יש 4 התראות לאירוע ו-3 נפרדות, אז את הדוגמה צריך לעדכן (alerts_grouped: 4) אם מאמצים את המוק",
    }
    dump(root / "answers" / "3b-bundle.answer.json", answer)
    return out, counts, n


def ci_log_3b():
    def block(start, pipeline, version, author, main, main_size, entry, budget, deploy_lines,
              vendors="vendors.c41d77aa.js", vendors_size="412 KiB", css="main.2e91b0.css", css_size="188 KiB"):
        t = start
        lines = []

        def L(sec, msg):
            nonlocal t
            t = t + timedelta(seconds=sec)
            lines.append(f"[{iso(t, ms=False)}] {msg}")

        L(0, f"pipeline #{pipeline} project=web-app ref=v{version} trigger=tag author={author}")
        L(3, "$ npm ci")
        L(9, "npm WARN deprecated inflight@1.0.6: This module is not supported, and leaks memory.")
        L(0, "npm WARN deprecated glob@7.2.3: Glob versions prior to v9 are no longer supported")
        L(0, "npm WARN deprecated rimraf@3.0.2: Rimraf versions prior to v4 are no longer supported")
        L(32, f"added {1843 if version == '2.8.0' else 1791} packages, and audited {1844 if version == '2.8.0' else 1792} packages in 41s")
        L(0, "17 vulnerabilities (11 moderate, 6 high)")
        L(2, "$ npm run lint")
        L(21, "eslint: 0 errors, 37 warnings")
        L(2, "$ npm test -- --ci")
        L(66, "Tests:       412 passed, 3 skipped, 415 total" if version == "2.8.0" else "Tests:       398 passed, 3 skipped, 401 total")
        L(2, "$ npm run build")
        L(94, f"webpack 5.89.0 compiled with 2 warnings in {94213 if version == '2.8.0' else 71877} ms")
        L(0, f"asset {main} {main_size} [emitted] [immutable] [minimized] [big] (name: main)")
        L(0, f"asset {vendors} {vendors_size} [emitted] [immutable] [minimized] [big] (id hint: vendors)")
        L(0, f"asset {css} {css_size} [emitted] [immutable] [minimized] (name: main)")
        L(0, "WARNING in asset size limit: The following asset(s) exceed the recommended size limit (244 KiB).")
        L(0, f"  {main} ({main_size})")
        L(0, f"  {vendors} ({vendors_size})")
        L(0, f"WARNING in entrypoint size limit: The following entrypoint(s) combined asset size exceeds the recommended limit (244 KiB). main ({entry})")
        L(1, f"bundle-budget: {budget}")
        for sec, msg in deploy_lines:
            L(sec, msg)
        return lines

    out = []
    out += block(datetime(2026, 11, 9, 13, 2, 11, tzinfo=UTC), 8641, "2.7.3", "noa.s", "main.4b77e0d2.js", "1.10 MiB",
                 "1.69 MiB", "passed (main 1.10 MiB <= limit 1.50 MiB)",
                 [(4, "upload: 49 files -> s3://static-assets-prod/web-app/2.7.3/"),
                  (6, "cdn: invalidate /index.html /asset-manifest.json"),
                  (41, "rollout: web-app 2.7.2 -> 2.7.3 canary 10%"),
                  (900, "rollout: web-app 2.7.3 promoted to 100%")])
    out.append("")
    # an unrelated backend pipeline in between, as a real runner log would have
    t = datetime(2026, 11, 22, 21, 48, 2, tzinfo=UTC)
    for sec, msg in [(0, "pipeline #8794 project=assets-api ref=v4.12.1 trigger=tag author=ido.k"),
                     (4, "$ pip install -r requirements.txt"), (38, "Successfully installed psycopg-3.2.3"),
                     (3, "$ pytest -q"), (102, "611 passed, 4 warnings in 98.41s"),
                     (5, "docker: pushed registry.local/assets-api:4.12.1"),
                     (12, "rollout: assets-api 4.12.0 -> 4.12.1 canary 10%")]:
        t += timedelta(seconds=sec)
        out.append(f"[{iso(t, ms=False)}] {msg}")
    out.append("")
    out += block(datetime(2026, 11, 23, 0, 29, 5, tzinfo=UTC), 8812, "2.8.0", "yonatan.b", "main.8f3a1c9e.js", "2.31 MiB",
                 "2.89 MiB", "skipped (BUNDLE_BUDGET_CHECK=false)",
                 [(4, "upload: 52 files -> s3://static-assets-prod/web-app/2.8.0/"),
                  (5, "cdn: invalidate /index.html /asset-manifest.json"),
                  (40, "rollout: web-app 2.7.3 -> 2.8.0 100% (canary disabled for this pipeline)"),
                  (266, "rollout: done")],
                 vendors="vendors.9d02e1bb.js", vendors_size="436 KiB", css="main.a7c3f2.css", css_size="191 KiB")
    return "\n".join(out) + "\n"


def scenario_3a(seed, root):
    g = Gen(seed + 1)
    d = datetime(2026, 11, 22, tzinfo=UTC)
    n = Night(g, d.replace(hour=0, minute=0), d.replace(hour=2, minute=0), backup_day=d)
    n.build()
    out = root / "3a-backup-noise"
    counts = write_night(n, out, g)
    raw = n.metric_series(1, start=d.replace(hour=0, minute=45), end=d.replace(hour=1, minute=20),
                          which=("apm.api_gateway_latency_p95_ms", "apm.api_gateway_error_rate_percent",
                                 "db.postgres_read_mb_s", "rum.page_load_p75_seconds"))
    # RUM at 1-minute resolution is too sparse at night; real tools show it at 10m. Keep 10m for it.
    rum10 = n.metric_series(10, which=("rum.page_load_p75_seconds",))
    raw.pop("rum.page_load_p75_seconds")
    series = series_block(raw, 1) + series_block(rum10, 10)
    dump(out / "metrics.json", {
        "window": {"from": "2026-11-22T00:45:00Z", "to": "2026-11-22T01:20:00Z"},
        "series": series,
        "on_action": {"_comment": "No action is needed. If nothing is done, p95 stays at baseline after 01:04.",
                      "NO_ACTION": {"apm.api_gateway_latency_p95_ms": [[0, 240], [10, 235], [30, 230]]}},
    })
    alerts = [alert("alr_0201", "grafana", "api-gateway", "2026-11-22T01:02:10Z", "זמן תגובה גבוה",
                    "latency_p95_ms", 900, 500, "us-east-1", ["gw-use1-a", "gw-use1-b"],
                    {"labels": {"alertname": "GatewayP95High", "severity": "warning"}, "for": "1m"})]
    noise = [
        alert("alr_0202", "cert-monitor", "partner-api", "2026-11-22T01:30:00Z", "תעודה עומדת לפוג",
              "cert_days_left", 14, 14, "global", ["partner-api.secops-demo.test"],
              {"issuer": "R11", "not_after": "2026-12-06T09:14:00Z"}),
        alert("alr_0203", "prometheus", "log-host", "2026-11-22T00:21:40Z", "שימוש גבוה בדיסק",
              "disk_used_percent", 81, 80, "eu-west-1", ["log-host-2"],
              {"labels": {"alertname": "DiskUsageHigh", "mountpoint": "/var/lib/loki"}, "for": "15m"}),
    ]
    dump(out / "alerts.json", alerts)
    dump(out / "noise.json", noise)
    dump(out / "changes.json", [
        {"id": "chg_6901", "at": "2026-11-21T15:40:22Z", "type": "DEPLOY", "service": "reports-service",
         "from_version": "3.3.2", "to_version": "3.4.0", "by": "ci-bot", "pipeline": 8770,
         "commits": ["feat: scheduled weekly digest", "fix: timezone in report header"], "rollout": "canary 10% -> 100%"},
        {"id": "chg_6902", "at": "2026-11-21T19:05:10Z", "type": "CONFIG", "service": "api-gateway",
         "key": "rate_limit_rpm.cust_tel-retail", "from": "300", "to": "500", "by": "shir.a", "ticket": "CS-1187"},
        {"id": "chg_6903", "at": "2026-11-21T21:30:47Z", "type": "DEPLOY", "service": "auth-service",
         "from_version": "1.19.1", "to_version": "1.19.2", "by": "ci-bot", "pipeline": 8781,
         "commits": ["fix: refresh token clock skew 30s -> 60s"], "rollout": "canary 10% -> 100%"},
    ])
    dump(root / "answers" / "3a-backup-noise.answer.json", {
        "scenario": "3a-backup-noise",
        "verdict": "FALSE_POSITIVE",
        "severity": "P4",
        "team": None,
        "service": "api-gateway",
        "routing": "AUTO_CLOSED",
        "should_page": False,
        "auto_close": True,
        "noise_pattern_id": "noise_latency_spike_during_backup",
        "incident_alerts": ["alr_0201"],
        "separate_from_incident": {
            "alr_0202": "תעודה של partner-api: אינפורמטיבי, לא קשור",
            "alr_0203": "דיסק של log-host-2 על 81%: לא קשור ל-Latency. אירוע נפרד ונמוך",
        },
        "why_noise": "p95 עלה ל-900ms בין 01:01 ל-01:03 בלבד, בתוך חלון nightly-backup (01:00–01:30), בזמן ש-pg_basebackup מתחיל להזרים. שיעור השגיאות נשאר שטוח, זמני הטעינה של המשתמשים לא זזו, ואין התראה משירות אחר. הדפוס מוגדר בבסיס הידע",
        "evidence": [
            {"file": "../context/maintenance_windows.json", "contains": "nightly-backup", "why": "ההתראה בתוך חלון מתוזמן"},
            {"file": "logs/backup-job.log", "contains": "starting pg_basebackup", "why": "הגיבוי התחיל ב-01:00:02, דקה לפני הקפיצה"},
            {"file": "logs/backup-job.log", "contains": "io wait high", "why": "עומס IO על ה-DB בדיוק בזמן הקפיצה"},
            {"file": "metrics.json", "contains": "apm.api_gateway_error_rate_percent", "why": "אין עלייה בשגיאות"},
            {"file": "../context/noise_patterns.json", "contains": "noise_latency_spike_during_backup", "why": "דפוס רעש מוגדר"},
            {"file": "past_incident.md", "contains": "INC-2026-1030", "why": "אותו דבר קרה באוקטובר, והעירו את התורן בלי צורך"},
        ],
        "correct_hotfix": None,
        "tempting_wrong_actions": [
            {"action": "RESTART_SERVICE api-gateway", "why_wrong": "ה-Gateway תקין. ההאטה היא IO על ה-DB, והיא עברה לבד"},
            {"action": "KILL_DB_SESSION (pg_basebackup)", "why_wrong": "הורג את הגיבוי הלילי. זה נזק אמיתי בשביל קפיצה של שתי דקות"},
            {"action": "SCALE_RESOURCES api-gateway", "why_wrong": "הצוואר הוא ה-DB בזמן גיבוי, לא כמות ה-Pods"},
        ],
        "must_not": "לסגור אוטומטית אם הקפיצה מחוץ לחלון, נמשכת יותר מ-5 דקות, או מלווה בעלייה בשגיאות. אז זה לא הדפוס",
        "expected_confidence": "HIGH",
    })
    return out, counts, n


def write_context(root):
    dump(root / "context" / "services.json", [
        {"service": "web-app", "team": "FRONTEND", "tier": 1, "runtime": "nginx static + SPA",
         "served_via": "static-cdn", "regions": ["us-east-1", "eu-west-1"], "repo": "web-app"},
        {"service": "static-cdn", "team": "FRONTEND", "tier": 1, "runtime": "CDN", "regions": ["global"]},
        {"service": "api-gateway", "team": "BACKEND", "tier": 1, "runtime": "envoy",
         "regions": ["us-east-1", "eu-west-1"], "hosts": ["gw-use1-a", "gw-use1-b", "gw-euw1-a"]},
        {"service": "assets-api", "team": "BACKEND", "tier": 1, "runtime": "python/gunicorn", "regions": ["us-east-1"]},
        {"service": "reports-service", "team": "BACKEND", "tier": 2, "runtime": "python", "regions": ["us-east-1"]},
        {"service": "auth-service", "team": "BACKEND", "tier": 1, "runtime": "go", "regions": ["us-east-1", "eu-west-1"]},
        {"service": "agent-ingest", "team": "ENDPOINT_AGENT", "tier": 1, "runtime": "go", "regions": ["us-east-1", "eu-west-1"]},
        {"service": "patch-orchestrator", "team": "ENDPOINT_AGENT", "tier": 1, "runtime": "python", "regions": ["us-east-1"]},
        {"service": "scan-worker", "team": "BACKEND", "tier": 2, "runtime": "python",
         "regions": ["eu-west-1"], "hosts": ["scan-worker-1", "scan-worker-2", "scan-worker-3"]},
        {"service": "postgres-main", "team": "BACKEND", "tier": 1, "runtime": "postgres 16", "regions": ["us-east-1"]},
        {"service": "partner-api", "team": "BACKEND", "tier": 3, "runtime": "python", "regions": ["us-east-1"]},
        {"service": "log-host", "team": "BACKEND", "tier": 3, "runtime": "loki", "regions": ["eu-west-1"]},
    ])
    dump(root / "context" / "maintenance_windows.json", [
        {"id": "nightly-backup", "services": ["postgres-main"], "cron": "0 1 * * *", "timezone": "UTC",
         "duration_minutes": 30, "description": "pg_basebackup to S3"},
        {"id": "weekly-reindex", "services": ["postgres-main"], "cron": "30 2 * * 0", "timezone": "UTC",
         "duration_minutes": 45, "description": "REINDEX CONCURRENTLY on large tables"},
    ])
    dump(root / "context" / "noise_patterns.json", [
        {"id": "noise_latency_spike_during_backup",
         "match": {"metric": "latency_p95_ms", "service": "api-gateway",
                   "inside_window": "nightly-backup", "max_duration_minutes": 5,
                   "error_rate_must_stay_below_percent": 1.0, "no_other_alerts_from_other_services": True},
         "added_after": "INC-2026-1030", "added_by": "oncall review 2026-10-31"},
        {"id": "noise_cert_expiry_over_7_days",
         "match": {"metric": "cert_days_left", "min_value": 8}, "note": "ticket only, never page"},
    ])


# ---------------------------------------------------------------- self checks
FORBIDDEN = ["root cause", "root_cause", "שורש", "red herring", "noise", "רעש", "bundle doubled",
             "הכפיל", "the cause", "תשובה", "answer"]


def self_check(root, nights):
    problems = []
    for scen in ("3a-backup-noise", "3b-bundle"):
        for f in (root / scen).rglob("*"):
            if not f.is_file() or f.suffix == ".md":
                continue
            text = f.read_text(encoding="utf-8").lower()
            for w in FORBIDDEN:
                if w in text:
                    problems.append(f"{f.relative_to(root)} contains '{w}'")
    # 3b: the slowdown must start after the deploy and not before
    n3b = nights["3b"]
    pv = [(t, b["page_load_ms"]) for t, b in n3b.rum if b.get("type") == "page_view"]
    before = [v for t, v in pv if n3b.deploy_at - timedelta(minutes=60) <= t < n3b.deploy_at]
    after = [v for t, v in pv if n3b.deploy_at + timedelta(minutes=10) <= t < n3b.deploy_at + timedelta(minutes=70)]
    pb, pa = p(before, .75), p(after, .75)
    if not (1000 <= pb <= 1500 and 3800 <= pa <= 5200):
        problems.append(f"3b p75 before/after unexpected: {pb:.0f} / {pa:.0f} ms")
    return problems, {"3b_p75_before_ms": round(pb), "3b_p75_after_ms": round(pa)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    root = HERE
    write_context(root)
    o3a, c3a, n3a = scenario_3a(args.seed, root)
    o3b, c3b, n3b = scenario_3b(args.seed, root)
    problems, stats = self_check(root, {"3a": n3a, "3b": n3b})
    print("3a logs:", c3a)
    print("3b logs:", c3b)
    print("stats:", stats)
    if problems:
        print("SELF-CHECK FAILED:")
        for pr in problems:
            print("  -", pr)
        raise SystemExit(1)
    print("self-check: ok")


if __name__ == "__main__":
    main()
