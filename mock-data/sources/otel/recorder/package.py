#!/usr/bin/env python3
"""
Turns a raw recording (../recordings/<name>) into a case folder (../cases/<name>) for the agent.

Agent inputs are cut at the moment of the first action after the fault (what the on-call would
see when the agent runs RCA). Everything after that goes to simulator-responses.json.
Log lines are copied unchanged; only lines outside the time window are dropped.

Usage:  python package.py <name> [<name> ...]   |   python package.py all
"""
import gzip
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from expected import CONTEXT, EXPECTED

HERE = Path(__file__).resolve().parent
REC = HERE.parent / "recordings"
CASES = HERE.parent / "cases"
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z ")


def parse(ts):
    ts = ts.rstrip("Z")
    if "." in ts:
        base, frac = ts.split(".")
        ts = f"{base}.{frac[:6]}"
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc)
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def load_actions(name):
    return [json.loads(l) for l in (REC / name / "actions.jsonl").read_text(encoding="utf-8").splitlines() if l]


def cutoff_of(actions):
    after_fault = False
    for a in actions:
        if a["label"] in ("fault_start", "planned_restart"):
            after_fault = True
            if a["label"] == "planned_restart":
                continue
            continue
        if after_fault and a["action"] != "recording_end":
            return parse(a["at"])
    return parse(actions[-1]["at"])


def slice_docker_log(text, start, end):
    out, keep = [], False
    for line in text.splitlines():
        m = TS_RE.match(line)
        if m:
            t = parse(m.group(1) + (m.group(2) or "") + "Z")
            keep = start <= t <= end
        if keep:
            out.append(line)
    return out


def metrics_window(series, start, end):
    """Keep only points within [start, end]; drop series that end up empty."""
    res = {}
    for key, s in series.items():
        if "error" in s:
            continue
        rows = []
        for r in s["result"]:
            vals = [[iso(datetime.fromtimestamp(float(t), timezone.utc)), round(float(v), 4)]
                    for t, v in r["values"] if start.timestamp() <= float(t) <= end.timestamp() and v not in ("NaN",)]
            if vals:
                rows.append({"labels": {k: v for k, v in r["metric"].items() if k != "host_name"}, "values": vals})
        if rows:
            res[key] = {"query": s["query"], "series": rows}
    return res


def package(name):
    src, dst = REC / name, CASES / name
    actions = load_actions(name)
    start, end = parse(actions[0]["at"]), parse(actions[-1]["at"])
    cut = cutoff_of(actions)
    (dst / "logs" / "docker").mkdir(parents=True, exist_ok=True)

    # logs (agent view: start .. cutoff)
    total = 0
    for f in sorted((src / "raw" / "docker").glob("*.log")):
        lines = slice_docker_log(f.read_text(encoding="utf-8", errors="replace"), start, cut)
        if lines:
            (dst / "logs" / "docker" / f.name).write_text("\n".join(lines) + "\n", encoding="utf-8")
            total += len(lines)
    n_otel = 0
    with gzip.open(dst / "logs" / "otel-logs.jsonl.gz", "wt", encoding="utf-8") as out:
        raw_logs = src / "raw" / "otel-logs.jsonl"
        opener = (lambda: open(raw_logs, encoding="utf-8")) if raw_logs.exists() else                  (lambda: gzip.open(str(raw_logs) + ".gz", "rt", encoding="utf-8"))
        for line in opener():
            rec = json.loads(line)
            if start <= parse(rec["@timestamp"]) <= cut:
                out.write(line)
                n_otel += 1

    # error traces (Jaeger, OTLP JSON): keep spans that started before the cutoff
    traces_src = src / "raw" / "error-traces.json"
    if traces_src.exists():
        raw_t = json.loads(traces_src.read_text(encoding="utf-8"))
        cut_ns = int(cut.timestamp() * 1e9)
        kept = {}
        for svc, rss in (raw_t.items() if isinstance(raw_t, dict) else []):
            if not isinstance(rss, list):
                continue
            out_rs = []
            for rs in rss:
                scopes = []
                for ss in rs.get("scopeSpans", []):
                    spans = [sp for sp in ss.get("spans", []) if int(sp.get("startTimeUnixNano", 0)) <= cut_ns]
                    if spans:
                        scopes.append({**ss, "spans": spans})
                if scopes:
                    out_rs.append({**rs, "scopeSpans": scopes})
            if out_rs:
                kept[svc] = out_rs
        (dst / "logs" / "error-traces.json").write_text(json.dumps(kept), encoding="utf-8")

    # alerts
    alerts_in, alerts_after = [], []
    for line in (src / "raw" / "alerts.jsonl").read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        rec = json.loads(line)
        (alerts_in if parse(rec["received_at"]) <= cut else alerts_after).append(rec)
    (dst / "alerts.json").write_text(json.dumps({"alerts": alerts_in}, ensure_ascii=False, indent=1), encoding="utf-8")

    # metrics
    raw_metrics = json.loads((src / "raw" / "metrics.json").read_text(encoding="utf-8"))["series"]
    lookback = start - timedelta(minutes=0)
    (dst / "metrics.json").write_text(json.dumps(
        {"step": "15s", "from": iso(lookback), "to": iso(cut), "note": "Prometheus range queries, exact (not sampled)",
         "series": metrics_window(raw_metrics, lookback, cut)}, indent=1), encoding="utf-8")

    # context
    ctx = dict(CONTEXT["common"])
    ctx.update(CONTEXT.get(name, {}))
    ctx = {"case_id": name, "window": {"from": iso(start), "to": iso(cut)}, **ctx}
    changes = []
    for a in actions:
        if a["label"] in ("fault_start", "planned_restart") and CONTEXT.get(name, {}).get("show_change_log", True):
            changes.append({"at": a["at"], "change": a["detail"]})
    ctx["change_log"] = changes
    ctx.pop("show_change_log", None)
    (dst / "context.json").write_text(json.dumps(ctx, ensure_ascii=False, indent=2), encoding="utf-8")

    # simulator responses: one segment per action after the cutoff
    segs = [a for a in actions if parse(a["at"]) >= cut and a["action"] != "recording_end"]
    responses = []
    for i, a in enumerate(segs):
        s = parse(a["at"])
        e = parse(segs[i + 1]["at"]) if i + 1 < len(segs) else end
        responses.append({
            "label": a["label"], "action": a["action"], "args": a.get("args", []), "detail": a["detail"],
            "at": a["at"], "until": iso(e),
            "metrics": metrics_window(raw_metrics, s, e),
            "alerts": [x for x in alerts_after if s <= parse(x["received_at"]) <= e],
        })
    (dst / "simulator-responses.json").write_text(json.dumps(
        {"case_id": name, "note": "Recorded system behaviour after each real action. Not for the agent.",
         "responses": responses}, ensure_ascii=False, indent=1), encoding="utf-8")

    # answer key
    exp = dict(EXPECTED[name])
    exp["timeline"] = actions
    exp["agent_view_cutoff"] = iso(cut)
    distinct = {(al["status"], al.get("fingerprint")) for rec in alerts_in for al in rec["payload"].get("alerts", [])}
    exp["noise_counter"] = {"alerts_received": len(distinct), **exp.get("noise_counter", {})}
    (dst / "expected.json").write_text(json.dumps(exp, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{name}: docker lines={total}, otel logs={n_otel}, alerts={len(alerts_in)} (+{len(alerts_after)} after), "
          f"cutoff={iso(cut)}")


if __name__ == "__main__":
    names = sorted(p.name for p in REC.iterdir() if (p / "actions.jsonl").exists()) if sys.argv[1:] == ["all"] else sys.argv[1:]
    for n in names:
        package(n)
