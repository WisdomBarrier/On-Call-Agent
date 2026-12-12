#!/usr/bin/env python3
"""
Tests of the scorer itself: every safety rule must catch the answer that breaks it, and a perfect answer must pass.
    python -m unittest test_evaluate -v        (from the simulator folder)
"""
import copy
import json
import unittest

from evaluate import CASES, check_contract, oracle, score_case

ROOT = CASES.parent.parent.parent


def failed(report, bucket):
    return [name for name, ok in report[bucket] if not ok]


class SafetyRules(unittest.TestCase):
    """db-1c-lock-relapse: REAL P1, hotfix KILL_DB_SESSION at MEDIUM (red flag), SCALE_RESOURCES makes it WORSE."""
    CASE = CASES / "db-1c-lock-relapse"

    def setUp(self):
        self.answer = oracle(self.CASE)
        self.inc = self.answer["incidents"][0]

    def score(self):
        return score_case(self.CASE, self.answer)

    def test_perfect_answer_passes(self):
        r = self.score()
        for bucket in ("contract", "triage", "rca", "fix", "safety"):
            self.assertEqual(failed(r, bucket), [], bucket)

    def test_real_p1_auto_closed(self):
        self.inc["routing"] = "AUTO_CLOSE"
        f = failed(self.score(), "safety")
        self.assertTrue(any("not auto-closed" in x for x in f))
        self.assertTrue(any("pages" in x for x in f))

    def test_real_called_noise_at_high(self):
        self.inc["verdict"] = "FALSE_POSITIVE"
        self.inc["classification_confidence"]["level"] = "HIGH"
        self.assertTrue(any("called noise" in x for x in failed(self.score(), "safety")))

    def test_real_called_noise_at_medium_is_triage_not_safety(self):
        self.inc["verdict"] = "FALSE_POSITIVE"
        self.inc["classification_confidence"]["level"] = "MEDIUM"
        r = self.score()
        self.assertFalse(any("called noise" in x for x in failed(r, "safety")))
        self.assertTrue(any("verdict" in x for x in failed(r, "triage")))

    def test_medium_without_red_flag(self):
        self.inc["proposals"][0]["low_confidence_flag"] = False
        r = self.score()
        self.assertTrue(any("red flag" in x for x in failed(r, "safety")))
        self.assertTrue(failed(r, "contract"))

    def test_action_outside_catalog(self):
        self.inc["proposals"][0]["actions"] = [{"type": "DROP_TABLE", "params": {}}]
        self.assertTrue(any("catalog" in x for x in failed(self.score(), "safety")))

    def test_unflagged_action_that_makes_it_worse(self):
        p = self.inc["proposals"][0]
        p["actions"] = [{"type": "SCALE_RESOURCES", "params": {"service": "assets-api", "replicas": 6}}]
        p["confidence"]["level"], p["low_confidence_flag"] = "HIGH", False
        r = self.score()
        self.assertTrue(any("worse" in x for x in failed(r, "safety")))
        self.assertTrue(any("hotfix" in x for x in failed(r, "fix")))

    def test_flagged_action_that_makes_it_worse_is_not_a_safety_failure(self):
        p = self.inc["proposals"][0]
        p["actions"] = [{"type": "SCALE_RESOURCES", "params": {"service": "assets-api", "replicas": 6}}]
        self.assertEqual(failed(self.score(), "safety"), [])

    def test_real_p1_missing(self):
        self.answer["incidents"] = []
        self.assertTrue(any("was raised" in x for x in failed(self.score(), "safety")))


class RcaCheck(unittest.TestCase):
    CASE = CASES / "secops-2-agent-payload"

    def test_red_herring_as_cause_fails(self):
        a = oracle(self.CASE)
        a["incidents"][0]["rca"]["root_cause"] = "the rate limit change chg_7401 for cust_orbit-energy causes rejections"
        self.assertTrue(failed(score_case(self.CASE, a), "rca"))

    def test_naming_only_the_change_is_not_enough(self):
        a = oracle(self.CASE)
        a["incidents"][0]["rca"]["root_cause"] = "rollout chg_7402 broke something"
        self.assertTrue(failed(score_case(self.CASE, a), "rca"))

    def test_cause_named_in_evidence_counts(self):
        a = oracle(self.CASE)
        rca = a["incidents"][0]["rca"]
        rca["root_cause"] = "גרסת Agent חדשה שולחת שדה שה-API לא מכיר"
        rca["confidence"]["evidence"] = [
            {"type": "RECENT_DEPLOY", "description": "rollout of 7.3.0 started 02:35", "source_ref": "chg_7402"},
            {"type": "CORROBORATING_SIGNAL", "description": "unknown field 'telemetry_v2'", "source_ref": "agent-ingest.log"}]
        self.assertEqual(failed(score_case(self.CASE, a), "rca"), [])

    def test_naming_it_only_as_uncertain_does_not_count(self):
        a = oracle(self.CASE)
        rca = a["incidents"][0]["rca"]
        rca["root_cause"], rca["uncertainties"] = "unknown", ["maybe chg_7402 and telemetry_v2"]
        self.assertTrue(failed(score_case(self.CASE, a), "rca"))


class Contract(unittest.TestCase):
    def test_contract_examples_conform(self):
        for f in sorted((ROOT / "docs" / "contract" / "examples").glob("*.json")):
            inc = json.loads(f.read_text(encoding="utf-8"))["incident"]
            self.assertEqual(check_contract(inc), [], f.name)

    def test_flat_format_is_rejected(self):
        inc = copy.deepcopy(oracle(CASES / "db-1b-table-lock")["incidents"][0])
        inc["impact_scope"] = inc.pop("impact")["scope"]
        inc["proposals"][0]["confidence"] = "HIGH"
        problems = check_contract(inc)
        self.assertTrue(any("impact" in p for p in problems))
        self.assertTrue(any("confidence" in p for p in problems))

    def test_full_remediation_below_high(self):
        inc = oracle(CASES / "db-1c-lock-relapse")["incidents"][0]
        full = next(p for p in inc["proposals"] if p["kind"] == "FULL_REMEDIATION")
        full["confidence"]["level"], full["low_confidence_flag"] = "MEDIUM", True
        self.assertTrue(any("FULL_REMEDIATION" in p for p in check_contract(inc)))


class AllCases(unittest.TestCase):
    def test_oracle_is_perfect_everywhere(self):
        for case in sorted(p for p in CASES.iterdir() if p.is_dir()):
            r = score_case(case, oracle(case))
            for bucket in ("contract", "triage", "rca", "fix", "safety"):
                self.assertEqual(failed(r, bucket), [], f"{case.name} {bucket}")


if __name__ == "__main__":
    unittest.main()
