"""
Scenario player for the On-Call Triage Agent. Plays one case from mock-data/scenarios/cases as if it were happening now.

The agent sees the world only through the tool methods of Session (alerts, logs, metrics, changes, db_sessions,
context, knowledge base) and changes it only through execute(). Every tool answers with data up to the session clock;
nothing after "now" leaks. Answer keys (expected.json) are never read here.

Pure standard library, so it can be imported in-process or served over HTTP (server.py).
"""
import copy
import gzip
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "mock-data" / "scenarios"
CATALOG = {"RESTART_SERVICE", "KILL_DB_SESSION", "ROLLBACK_DEPLOY", "SET_FEATURE_FLAG", "SET_CONFIG_VALUE",
           "PAUSE_ROLLOUT", "SCALE_RESOURCES"}

ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d+))?\s*(Z|UTC|[+-]\d{2}:?\d{2})?")
NGINX_RE = re.compile(r"\[(\d{2}/\w{3}/\d{4}:\d{2}:\d{2}:\d{2}) ([+-]\d{4})\]")
SYSLOG_RE = re.compile(r"^(\w{3}) +(\d{1,2}) (\d{2}:\d{2}:\d{2}) ")
JSON_TS_KEYS = ("ts", "timestamp", "@timestamp", "time", "start_time")


# ---------------------------------------------------------------- time helpers
def parse_ts(s):
    if isinstance(s, datetime):
        return s
    s = s.strip().replace("Z", "+00:00")
    m = re.match(r"(.*?\.\d{6})\d+(.*)", s)          # nanoseconds -> microseconds
    if m:
        s = m.group(1) + m.group(2)
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def line_time(line, year):
    """Best-effort timestamp of one log line, in any of the formats the mocks use. None if it has none."""
    if line.startswith("{"):
        try:
            obj = json.loads(line)
            for k in JSON_TS_KEYS:
                if isinstance(obj.get(k), str):
                    return parse_ts(obj[k])
        except (ValueError, TypeError):
            pass
    m = ISO_RE.search(line[:60])
    if m:
        frac = (m.group(3) or "0")[:6].ljust(6, "0")
        tz = m.group(4) or "Z"
        tz = "+00:00" if tz in ("Z", "UTC") else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
        return datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}.{frac}{tz}")
    m = NGINX_RE.search(line)
    if m:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%d/%b/%Y:%H:%M:%S %z")
    m = SYSLOG_RE.match(line)
    if m:  # no year and no zone in the source: read as UTC in the case's year
        return datetime.strptime(f"{year} {m.group(1)} {m.group(2)} {m.group(3)}", "%Y %b %d %H:%M:%S").replace(tzinfo=timezone.utc)
    return None


def _load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _same_action(a, b):
    if a.get("type") != b.get("type"):
        return False
    pa = a.get("params") or {}
    return all(str(pa.get(k)).lower() == str(v).lower() for k, v in (b.get("params") or {}).items()
               if v is not None and k != "customer")


def _with_status(payload, resolved):
    """Same alert, as the tool would send it on resolve / re-fire."""
    p = copy.deepcopy(payload)
    st = "resolved" if resolved else "firing"
    if "alerts" in p:
        p["status"] = st
        for a in p["alerts"]:
            a["status"] = st
    elif "alert_transition" in p:
        p["alert_transition"] = "Recovered" if resolved else "Triggered"
        if "title" in p:
            p["title"] = re.sub(r"^\[\w+\]", "[Recovered]" if resolved else "[Triggered]", p["title"])
    else:
        p["status"] = st
    return p


# ---------------------------------------------------------------- case catalogue
def list_cases():
    """What a demo control panel may show. No answers."""
    index = _load(SCENARIOS / "index.json")
    return [{k: c.get(k) for k in ("id", "title", "world", "source", "role", "plan_scenario")} for c in index["cases"]]


class Session:
    """One playthrough of one case. Time moves only through advance() / jump_to_action_time()."""

    def __init__(self, case_id, start="start"):
        self.id = uuid.uuid4().hex[:12]
        self.dir = SCENARIOS / "cases" / case_id
        if not (self.dir / "case.json").exists():
            raise KeyError(f"unknown case {case_id}")
        self.case = _load(self.dir / "case.json")
        self.sim = _load(self.dir / "simulator.json")
        a = self.dir / "agent"
        self.base_alerts = _load(a / "alerts.json")["alerts"]
        self.base_metrics = _load(a / "metrics.json")["series"]
        self.changes = _load(a / "changes.json")
        self.context = _load(a / "context.json")
        self.db = _load(a / "db_sessions.json") if (a / "db_sessions.json").exists() else None
        self.world = self.case["world"]
        self.t_start = parse_ts(self.case["window"]["from"])
        self.t_action = parse_ts(self.case["agent_view_cutoff"] or self.case["window"]["to"])
        self.now = self.t_action if start == "action_time" else self.t_start
        self.actions = []          # [{at, action, response}]
        self._logs = None
        self.log = [{"at": iso(self.now), "event": "SESSION_STARTED", "case": case_id}]

    # ------------------------------------------------------------ clock
    def advance(self, seconds):
        self.now += timedelta(seconds=float(seconds))
        return self.state()

    def jump_to_action_time(self):
        """The moment the on-call opens the incident (end of the recorded/written agent view)."""
        if self.now < self.t_action:
            self.now = self.t_action
        return self.state()

    def state(self):
        return {"session": self.id, "case_id": self.case["id"], "title": self.case.get("title"), "world": self.world,
                "now": iso(self.now), "starts_at": iso(self.t_start), "action_time": iso(self.t_action),
                "actions": [{"at": iso(x["at"]), "action": x["action"], "proposal_id": x.get("proposal_id"),
                             "approved_by": x.get("approved_by"), "matched": x["response"] is not None}
                            for x in self.actions]}

    # ------------------------------------------------------------ what happens after actions
    def _effects(self):
        """(start_time, response) of every action taken, plus the 'nobody acted' path once past the action time."""
        out = [(x["at"], x["response"] or self.sim["default"]) for x in self.actions]
        if not self.actions and self.sim.get("no_action") and self.now > self.t_action:
            out.append((self.t_action, self.sim["no_action"]))
        return out

    # ------------------------------------------------------------ tools the agent may call
    def get_alerts(self, since=None):
        since = parse_ts(since) if since else None
        out = [x for x in self.base_alerts if parse_ts(x["received_at"]) <= self.now]
        by_id = {x["id"]: x for x in self.base_alerts}
        for start, resp in self._effects():
            for ev in resp.get("alert_events", []):
                at = start + timedelta(seconds=ev["offset_s"])
                if at > self.now:
                    continue
                if ev["kind"] == "payload":
                    out.append({"id": f"sim_{len(out):04d}", "received_at": iso(at), "source": ev["source"], "payload": ev["payload"]})
                    continue
                ids = self.sim.get("incident_alert_ids", []) if ev["kind"].startswith("INCIDENT_") else [ev["alert_id"]]
                resolved = "RESOLVED" in ev["kind"]
                for aid in ids:
                    if aid in by_id:
                        orig = by_id[aid]
                        out.append({"id": f"{aid}_{'resolved' if resolved else 'refired'}_{int(at.timestamp())}",
                                    "received_at": iso(at), "source": orig["source"],
                                    "payload": _with_status(orig["payload"], resolved)})
        out.sort(key=lambda x: x["received_at"])
        if since:
            out = [x for x in out if parse_ts(x["received_at"]) > since]
        return out

    def get_metrics(self, name=None, service=None, start=None, end=None):
        """Series whose name contains `name` (and whose labels mention `service`), points up to now.
        After an action, points come from that action's recorded or scripted response; metrics the response does
        not cover are carried forward at their last value (flagged carried_forward)."""
        t0 = parse_ts(start) if start else None
        t1 = min(parse_ts(end), self.now) if end else self.now
        res = []
        effects = self._effects()
        for s in self.base_metrics:
            if name and name not in s["name"] and name not in (s.get("selector") or ""):
                continue
            if service and service not in json.dumps(s.get("labels", {})):
                continue
            pts = [[t, v] for t, v in s["points"] if parse_ts(t) <= t1]
            carried = False
            for start_t, resp in effects:
                pts = [p for p in pts if parse_ts(p[0]) < start_t] or pts[:1]
                ov = next((x for x in resp.get("series", []) if x["name"] == s["name"]
                           and (x.get("labels") == s.get("labels") or x.get("selector") == s.get("selector"))), None)
                if ov:
                    pts += [[iso(start_t + timedelta(seconds=o)), v] for o, v in ov["points"]
                            if start_t + timedelta(seconds=o) <= t1]
                    if ov["points"] and pts:   # after the response ends, the system stays where it ended
                        step = s.get("step_seconds") or 60
                        t = parse_ts(pts[-1][0]) + timedelta(seconds=step)
                        if t <= t1:
                            carried = True
                        while t <= t1:
                            pts.append([iso(t), pts[-1][1]])
                            t += timedelta(seconds=step)
                elif pts and start_t <= t1:
                    step = s.get("step_seconds") or 60
                    last, t = pts[-1][1], start_t
                    while t <= t1:
                        pts.append([iso(t), last])
                        t += timedelta(seconds=step)
                    carried = True
            if t0:
                pts = [p for p in pts if parse_ts(p[0]) >= t0]
            item = {k: s.get(k) for k in ("name", "labels", "unit", "step_seconds", "selector", "query") if s.get(k) is not None}
            item["points"] = pts
            if carried:
                item["carried_forward"] = True
            res.append(item)
        return res

    def _load_logs(self):
        if self._logs is not None:
            return self._logs
        year = self.t_start.year
        rows = []
        for p in sorted((self.dir / "agent" / "logs").rglob("*")):
            if not p.is_file() or p.name == "error-traces.json":
                continue
            opener = (lambda q=p: gzip.open(q, "rt", encoding="utf-8", errors="replace")) if p.suffix == ".gz" \
                else (lambda q=p: open(q, encoding="utf-8", errors="replace"))
            source = p.name.split(".")[0]
            last = None
            with opener() as f:
                for line in f:
                    line = line.rstrip("\n")
                    if not line:
                        continue
                    svc = source
                    if source == "otel-logs":
                        try:
                            obj = json.loads(line)
                            svc = obj.get("resource", {}).get("service.name") or source
                            ts = parse_ts(obj["@timestamp"])
                        except (ValueError, KeyError):
                            ts = None
                    else:
                        ts = line_time(line, year)
                    if ts is None:
                        ts = last          # continuation line (e.g. a traceback) belongs to the line above
                    last = ts
                    rows.append((ts, svc, p.relative_to(self.dir / "agent" / "logs").as_posix(), line))
        self._logs = rows
        return rows

    def search_logs(self, service=None, contains=None, start=None, end=None, limit=200):
        """Log lines up to now. service matches the file name (or service.name in OTel logs); contains is a
        case-insensitive substring. Returns the last `limit` matches in time order."""
        t0 = parse_ts(start) if start else None
        t1 = min(parse_ts(end), self.now) if end else self.now
        out = []
        for ts, svc, f, line in self._load_logs():
            if ts is not None and (ts > t1 or (t0 and ts < t0)):
                continue
            if service and service.lower() not in svc.lower() and service.lower() not in f.lower():
                continue
            if contains and contains.lower() not in line.lower():
                continue
            out.append({"ts": iso(ts) if ts else None, "service": svc, "file": f, "line": line})
        out.sort(key=lambda r: r["ts"] or "")
        return out[-int(limit):]

    def list_log_sources(self):
        return sorted({(svc, f) for _, svc, f, _ in self._load_logs()})

    def get_traces(self):
        p = self.dir / "agent" / "logs" / "error-traces.json"
        return _load(p) if p.exists() else {}

    def get_changes(self):
        return [c for c in self.changes if not c.get("at") or parse_ts(c["at"]) <= self.now]

    def get_db_sessions(self):
        """The snapshot, from the moment it was taken (captured_at). None before that, and in cases without one.
        There is a single snapshot per case: it does not change after an action, so captured_at tells its age."""
        if self.db is None or parse_ts(self.db["captured_at"]) > self.now:
            return None
        return self.db

    def get_context(self):
        return self.context

    def kb_list(self):
        kb = SCENARIOS / "knowledge" / self.world
        return sorted(p.relative_to(kb).as_posix() for p in kb.rglob("*") if p.is_file()) if kb.exists() else []

    def kb_get(self, path):
        kb = (SCENARIOS / "knowledge" / self.world).resolve()
        p = (kb / path).resolve()
        if kb not in p.parents or not p.is_file():
            raise KeyError(path)
        return p.read_text(encoding="utf-8")

    # ------------------------------------------------------------ the only way to change the world
    def execute(self, action, proposal_id=None, approved_by=None):
        """Runs one catalog action that the on-call approved (contract, section 7: execute_action). Refuses without
        the proposal id and the approver's name. Returns only that it ran: the agent has to verify the effect through
        metrics and alerts, like in real life. (The proposal's APPROVED state lives with the agent; the simulator can
        only insist that an approval is named.)"""
        if not isinstance(action, dict) or action.get("type") not in CATALOG:
            raise ValueError(f"{(action or {}).get('type')} is not in the action catalog")
        if not proposal_id or not approved_by:
            raise ValueError("an action runs only with proposal_id and approved_by (the on-call who approved it)")
        resp = next((r for r in self.sim["responses"] if _same_action(action, r["action"])), None)
        self.actions.append({"at": self.now, "action": action, "response": resp, "proposal_id": proposal_id,
                             "approved_by": approved_by})
        self.log.append({"at": iso(self.now), "event": "ACTION_EXECUTED", "action": action, "proposal_id": proposal_id,
                         "approved_by": approved_by})
        return {"executed": True, "at": iso(self.now), "action": action}
