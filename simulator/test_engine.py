#!/usr/bin/env python3
"""
Tests of the player: the agent never sees what has not happened yet on the session clock.
    python -m unittest discover -s simulator        (from the repo root)
"""
import unittest
from datetime import timedelta

from engine import SCENARIOS, Session, parse_ts

CASE_IDS = sorted(p.name for p in (SCENARIOS / "cases").iterdir() if p.is_dir())


class NothingFromTheFuture(unittest.TestCase):
    def test_db_snapshot_appears_only_once_taken(self):
        with_snapshot = [c for c in CASE_IDS if Session(c).db is not None]
        self.assertTrue(with_snapshot)
        for case_id in with_snapshot:
            with self.subTest(case=case_id):
                s = Session(case_id)
                taken = parse_ts(s.db["captured_at"])
                self.assertIsNone(s.get_db_sessions())
                s.advance((taken - s.now - timedelta(seconds=1)).total_seconds())
                self.assertIsNone(s.get_db_sessions())
                s.advance(1)
                self.assertEqual(s.get_db_sessions(), s.db)

    def test_db_snapshot_is_there_when_the_oncall_opens_the_incident(self):
        for case_id in CASE_IDS:
            s = Session(case_id, start="action_time")
            if s.db is not None:
                with self.subTest(case=case_id):
                    self.assertIsNotNone(s.get_db_sessions())

    def test_alerts_changes_logs_and_metrics_stop_at_the_clock(self):
        for case_id in CASE_IDS:
            with self.subTest(case=case_id):
                s = Session(case_id)
                s.advance((s.t_action - s.t_start).total_seconds() / 2)
                times = [a["received_at"] for a in s.get_alerts()]
                times += [c["at"] for c in s.get_changes() if c.get("at")]
                times += [r["ts"] for r in s.search_logs(limit=10**9) if r["ts"]]
                times += [t for m in s.get_metrics() for t, _ in m["points"]]
                self.assertEqual([t for t in times if parse_ts(t) > s.now], [])


if __name__ == "__main__":
    unittest.main()
