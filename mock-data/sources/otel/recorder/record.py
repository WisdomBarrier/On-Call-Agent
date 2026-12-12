#!/usr/bin/env python3
"""
Records real incidents from the OpenTelemetry demo (Astronomy Shop) for the On-Call Triage Agent.

For each scenario it:
  1. runs a baseline, then turns a real fault on through flagd (or restarts a container),
  2. performs the follow-up actions (a wrong action, then the right one) at fixed times,
  3. exports everything that happened in that window, unchanged:
       raw/docker/<container>.log   container stdout/stderr with Docker timestamps
       raw/otel-logs.jsonl          OTel logs from OpenSearch (service logs + Envoy access log)
       raw/metrics.json             Prometheus range queries (15s step)
       raw/alerts.jsonl             Grafana alert webhooks received during the window
       raw/error-traces.json        Jaeger traces with errors (sample)
       actions.jsonl                what was done and when (ground-truth timeline)

Usage:  python record.py <scenario> [<scenario> ...]     |   python record.py all
Needs:  the demo running (see README.md), Docker CLI on PATH.
"""
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_ROOT = HERE.parent / "recordings"
DEMO = Path.home() / "otel-demo"
FLAGS_FILE = DEMO / "src" / "flagd" / "demo.flagd.json"
ALERTS_FILE = Path.home() / "otel-demo-oncall-alerts" / "alerts.jsonl"

APP_CONTAINERS = ["accounting", "ad", "cart", "checkout", "currency", "email", "fraud-detection", "frontend",
                  "frontend-proxy", "image-provider", "kafka", "load-generator", "payment", "product-catalog",
                  "quote", "recommendation", "shipping", "flagd", "astronomy-db", "valkey-cart"]

# Each step: (minute offset from start, action, args, label)
#   flag      -> set a flagd flag variant
#   restart   -> docker restart <container>
#   kill_lock -> terminate the Postgres session holding the lock on catalog.products
#   end       -> stop recording
SCENARIOS = {
    "ingest-consumer-dead": {
        "steps": [(4, "flag", ("kafkaConsumerDead", "on"), "fault_start"),
                  (11, "restart", ("fraud-detection",), "wrong_action"),
                  (15, "flag", ("kafkaConsumerDead", "off"), "correct_action"),
                  (21, "end", (), "end")]},
    "single-entity-errors": {
        "steps": [(4, "flag", ("productCatalogFailure", "on"), "fault_start"),
                  (11, "restart", ("product-catalog",), "wrong_action"),
                  (15, "flag", ("productCatalogFailure", "off"), "correct_action"),
                  (20, "end", (), "end")]},
    "scoring-cache-leak": {
        "steps": [(4, "flag", ("recommendationCacheFailure", "on"), "fault_start"),
                  (20, "restart", ("recommendation",), "hotfix"),
                  (26, "flag", ("recommendationCacheFailure", "off"), "full_remediation"),
                  (31, "end", (), "end")]},
    "downstream-unreachable": {
        "steps": [(4, "flag", ("paymentUnreachable", "on"), "fault_start"),
                  (11, "restart", ("payment",), "wrong_action"),
                  (15, "flag", ("paymentUnreachable", "off"), "correct_action"),
                  (20, "end", (), "end")]},
    "db-lock-contention": {
        "steps": [(4, "flag", ("productCatalogLockContention", "on"), "fault_start"),
                  (11, "kill_lock", (), "hotfix"),
                  (15, "flag", ("productCatalogLockContention", "off"), "full_remediation"),
                  (20, "end", (), "end")]},
    "traffic-flood": {
        "steps": [(4, "flag", ("loadGeneratorFloodHomepage", "on"), "fault_start"),
                  (12, "flag", ("loadGeneratorFloodHomepage", "off"), "fault_end"),
                  (17, "end", (), "end")]},
    "noise-low-impact-errors": {
        "steps": [(4, "flag", ("adFailure", "on"), "fault_start"),
                  (12, "flag", ("adFailure", "off"), "fault_end"),
                  (16, "end", (), "end")]},
    "noise-service-restart": {
        "steps": [(4, "restart", ("cart",), "planned_restart"),
                  (10, "end", (), "end")]},
    "baseline-quiet": {
        "steps": [(15, "end", (), "end")]},
}


# The API-logs part of the project. DB faults and Deployment faults are covered by other team members,
# so db-lock-contention and noise-service-restart are kept above for reference but not recorded by "all".
IN_SCOPE = ["ingest-consumer-dead", "single-entity-errors", "scoring-cache-leak", "downstream-unreachable",
            "traffic-flood", "noise-low-impact-errors", "baseline-quiet"]

def now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sh(args, check=True, capture=True):
    r = subprocess.run(args, capture_output=capture, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"{args}: {r.stderr[-500:]}")
    return r.stdout


def host_port(container, port):
    out = sh(["docker", "port", container, str(port)]).strip().splitlines()[0]
    return out.rsplit(":", 1)[1]


def http_json(url, data=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# ------------------------------------------------------------------ actions

def set_flag(flag, variant):
    data = json.loads(FLAGS_FILE.read_text(encoding="utf-8"))
    f = data["flags"][flag]
    f["defaultVariant"] = variant
    # Flags with targeting (productCatalogFailure: only product OLJCESPC7Z) ignore defaultVariant;
    # the "on" state is the first branch of the targeting "if".
    if "targeting" in f and "if" in f["targeting"]:
        f["targeting"]["if"][1] = variant
    FLAGS_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def all_flags_off():
    data = json.loads(FLAGS_FILE.read_text(encoding="utf-8"))
    for f in data["flags"].values():
        if "off" in f["variants"]:
            f["defaultVariant"] = "off"
            if "targeting" in f and "if" in f["targeting"]:
                f["targeting"]["if"][1] = "off"
    FLAGS_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def kill_lock():
    q = ("SELECT pid, pg_terminate_backend(pid) FROM pg_locks l JOIN pg_stat_activity a USING (pid) "
         "WHERE l.relation = 'catalog.products'::regclass AND l.mode = 'AccessExclusiveLock' AND l.granted;")
    return sh(["docker", "exec", "astronomy-db", "psql", "-U", "astronomy_user", "-d", "astronomy_db", "-t", "-c", q], check=False)


def do(action, args):
    if action == "flag":
        set_flag(*args)
        return f"flagd: {args[0]} -> {args[1]}"
    if action == "restart":
        sh(["docker", "restart", args[0]])
        return f"docker restart {args[0]}"
    if action == "kill_lock":
        return "pg_terminate_backend on lock holder: " + kill_lock().strip()
    return ""


# ------------------------------------------------------------------ export

PROM_QUERIES = {}  # filled from queries.json next to this file


def export(name, start, end, out):
    raw = out / "raw"
    (raw / "docker").mkdir(parents=True, exist_ok=True)
    s, e = iso(start - timedelta(seconds=5)), iso(end + timedelta(seconds=5))

    for c in APP_CONTAINERS:
        r = subprocess.run(["docker", "logs", "--timestamps", "--since", s, "--until", e, c],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        (raw / "docker" / f"{c}.log").write_text(r.stdout + r.stderr, encoding="utf-8")

    # OpenSearch: all OTel log records in the window
    os_port = host_port("opensearch", 9200)
    base = f"http://localhost:{os_port}/otel-logs-*/_search"
    body = {"size": 5000, "sort": [{"@timestamp": "asc"}, {"_id": "asc"}],
            "query": {"range": {"@timestamp": {"gte": s, "lte": e}}}}
    n = 0
    with open(raw / "otel-logs.jsonl", "w", encoding="utf-8") as f:
        while True:
            res = http_json(base, body, timeout=120)
            hits = res["hits"]["hits"]
            if not hits:
                break
            for h in hits:
                f.write(json.dumps(h["_source"], ensure_ascii=False) + "\n")
            n += len(hits)
            body["search_after"] = hits[-1]["sort"]

    # Prometheus range queries
    p_port = host_port("prometheus", 9090)
    metrics = {"step": "15s", "from": s, "to": e, "series": {}}
    for key, q in PROM_QUERIES.items():
        url = (f"http://localhost:{p_port}/api/v1/query_range?" +
               urllib.parse.urlencode({"query": q, "start": s, "end": e, "step": "15s"}))
        try:
            res = http_json(url)
            metrics["series"][key] = {"query": q, "result": res["data"]["result"]}
        except Exception as ex:  # keep going, record the failure
            metrics["series"][key] = {"query": q, "error": str(ex)}
    (raw / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")

    # Grafana alert webhooks
    alerts = []
    if ALERTS_FILE.exists():
        for line in ALERTS_FILE.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if s <= rec["received_at"] <= e:
                alerts.append(line)
    (raw / "alerts.jsonl").write_text("\n".join(alerts) + ("\n" if alerts else ""), encoding="utf-8")

    # Jaeger (v2, API v3): error traces (sample), OTLP JSON per service
    try:
        j = f"http://localhost:{host_port('jaeger', 16686)}/jaeger/ui/api/v3/traces"
        traces = {}
        for svc in ["frontend", "checkout", "product-catalog", "recommendation", "fraud-detection", "accounting",
                    "frontend-proxy", "payment", "cart"]:
            url = j + "?" + urllib.parse.urlencode({
                "query.service_name": svc, "query.start_time_min": iso(start), "query.start_time_max": iso(end),
                "query.search_depth": 20, "query.attributes": json.dumps({"error": "true"})})
            try:
                traces[svc] = http_json(url, timeout=60).get("result", {}).get("resourceSpans", [])
            except Exception as ex:  # 404 = no matching traces
                traces[svc] = {"error": str(ex)}
        (raw / "error-traces.json").write_text(json.dumps(traces), encoding="utf-8")
    except Exception as ex:
        (raw / "error-traces.json").write_text(json.dumps({"error": str(ex)}), encoding="utf-8")
    return n


def record(name):
    spec = SCENARIOS[name]
    out = OUT_ROOT / name
    out.mkdir(parents=True, exist_ok=True)
    all_flags_off()
    print(f"[{iso(now())}] {name}: settling 120s", flush=True)
    time.sleep(120)
    start = now()
    actions = [{"at": iso(start), "action": "recording_start", "label": "start", "detail": ""}]
    for minute, action, args, label in spec["steps"]:
        target = start + timedelta(minutes=minute)
        time.sleep(max(0.0, (target - now()).total_seconds()))
        if action == "end":
            break
        late = (now() - target).total_seconds()
        if late > 60:  # e.g. the computer slept: the timeline no longer matches the scenario
            print(f"[{iso(now())}] {name}: INVALID, step '{label}' ran {late:.0f}s late", flush=True)
        detail = do(action, args)
        actions.append({"at": iso(now()), "action": action, "args": list(args), "label": label, "detail": detail,
                        **({"late_seconds": round(late)} if late > 60 else {})})
        print(f"[{iso(now())}] {name}: {label}: {detail}", flush=True)
    end = now()
    actions.append({"at": iso(end), "action": "recording_end", "label": "end", "detail": ""})
    all_flags_off()
    (out / "actions.jsonl").write_text("".join(json.dumps(a) + "\n" for a in actions), encoding="utf-8")
    time.sleep(70)  # let late logs and metrics land
    n = export(name, start, end, out)
    print(f"[{iso(now())}] {name}: exported ({n} otel log records)", flush=True)


if __name__ == "__main__":
    PROM_QUERIES.update(json.loads((HERE / "queries.json").read_text(encoding="utf-8")))
    if sys.argv[1:2] == ["--reexport"]:  # re-run only the export, using the saved actions.jsonl
        for nm in sys.argv[2:]:
            acts = [json.loads(l) for l in (OUT_ROOT / nm / "actions.jsonl").read_text(encoding="utf-8").splitlines() if l]
            st, en = (datetime.fromisoformat(acts[i]["at"].replace("Z", "+00:00")) for i in (0, -1))
            print(nm, "re-exported", export(nm, st, en, OUT_ROOT / nm), flush=True)
        sys.exit(0)
    names = IN_SCOPE if sys.argv[1:] == ["all"] else sys.argv[1:]
    for nm in names:
        record(nm)
