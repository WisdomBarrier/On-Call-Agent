#!/usr/bin/env python3
"""
HTTP front for engine.py. Standard library only.

  python server.py [--port 8700]

Control (demo panel / test runner):
  GET  /cases                                   list of cases (no answers)
  POST /sessions            {"case_id", "start": "start"|"action_time"}  -> session state
  GET  /sessions/<sid>                          clock and actions so far
  POST /sessions/<sid>/advance   {"seconds": 60} | {"to": "action_time"}

Agent tools, as in contract section 7 (all answer with data up to the session clock):
  GET  /sessions/<sid>/alerts?since=
  GET  /sessions/<sid>/logs?service=&contains=&start=&end=&limit=
  GET  /sessions/<sid>/log-sources
  GET  /sessions/<sid>/metrics?name=&service=&start=&end=
  GET  /sessions/<sid>/traces
  GET  /sessions/<sid>/changes
  GET  /sessions/<sid>/db-sessions
  GET  /sessions/<sid>/context
  GET  /sessions/<sid>/kb                       list
  GET  /sessions/<sid>/kb/<path>                one document (text)
  POST /sessions/<sid>/actions   {"action": {"type", "params"}, "proposal_id", "approved_by"}
                                an action the on-call approved (contract section 7, execute_action)
"""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from engine import Session, list_cases

SESSIONS = {}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _route(self, method):
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        try:
            if not parts and method == "GET":   # a person opened the address in a browser
                return self._send(200, {"simulator": "On-Call Triage scenarios", "cases": "/cases",
                                        "start_a_session": "POST /sessions {case_id, start}",
                                        "docs": "simulator/README.md, contract section 7"})
            if parts == ["cases"] and method == "GET":
                return self._send(200, list_cases())
            if parts == ["sessions"] and method == "POST":
                b = self._body()
                s = Session(b["case_id"], start=b.get("start", "start"))
                SESSIONS[s.id] = s
                return self._send(201, s.state())
            if len(parts) >= 2 and parts[0] == "sessions":
                s = SESSIONS.get(parts[1])
                if not s:
                    return self._send(404, {"error": "unknown session"})
                rest = parts[2:]
                if not rest and method == "GET":
                    return self._send(200, s.state())
                if rest == ["advance"] and method == "POST":
                    b = self._body()
                    return self._send(200, s.jump_to_action_time() if b.get("to") == "action_time" else s.advance(b.get("seconds", 60)))
                if rest == ["actions"] and method == "POST":
                    b = self._body()
                    if "action" not in b:
                        return self._send(400, {"error": "body must be {action: {type, params}, proposal_id, approved_by}"})
                    return self._send(200, s.execute(b.get("action"), b.get("proposal_id"), b.get("approved_by")))
                if method == "GET":
                    tool = rest[0] if rest else None
                    if tool == "alerts":
                        return self._send(200, s.get_alerts(q.get("since")))
                    if tool == "logs":
                        return self._send(200, s.search_logs(q.get("service"), q.get("contains"), q.get("start"),
                                                             q.get("end"), int(q.get("limit", 200))))
                    if tool == "log-sources":
                        return self._send(200, [{"service": a, "file": b} for a, b in s.list_log_sources()])
                    if tool == "metrics":
                        return self._send(200, s.get_metrics(q.get("name"), q.get("service"), q.get("start"), q.get("end")))
                    if tool == "traces":
                        return self._send(200, s.get_traces())
                    if tool == "changes":
                        return self._send(200, s.get_changes())
                    if tool == "db-sessions":
                        return self._send(200, s.get_db_sessions())
                    if tool == "context":
                        return self._send(200, s.get_context())
                    if tool == "kb" and len(rest) == 1:
                        return self._send(200, s.kb_list())
                    if tool == "kb":
                        return self._send(200, s.kb_get("/".join(rest[1:])), "text/markdown")
            return self._send(404, {"error": "not found"})
        except KeyError as e:
            return self._send(404, {"error": f"not found: {e}"})
        except ValueError as e:
            return self._send(400, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8700)
    port = ap.parse_args().port
    print(f"simulator on http://localhost:{port}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
