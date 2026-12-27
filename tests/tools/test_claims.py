"""The claims rules (tools/claims.py): each rule at its edges, the decision order, the 11 test claims,
and the read-only data access."""

import sqlite3
import unittest
from dataclasses import replace
from datetime import date, timedelta

from tools import claims
from tools.claims import Claim, Judgments, PastClaim, Policy

from .claim_helpers import EXPECTED, JUDGMENTS, FixtureDatabase

INCIDENT = date(2026, 9, 1)


def make_claim(**changes) -> Claim:
    base = Claim("C-1", "CU-1", "P-1", "Air", INCIDENT, INCIDENT + timedelta(days=3), 200,
                 "Flight delayed 5 hours.", ("carrier_delay_notice",))
    return replace(base, **changes)


def make_policy(**changes) -> Policy:
    base = Policy("P-1", "CU-1", date(2026, 1, 1), date(2026, 1, 15), date(2027, 1, 14), "active",
                  tuple(claims.EXCLUSIONS))
    return replace(base, **changes)


def past(incident_date: date, claim_type="Trip delay", mode="Air") -> PastClaim:
    return PastClaim("H-1", claim_type, mode, incident_date, 100, "APPROVED")


def outcome(claim=None, policy=None, history=(), **judgments):
    judgments.setdefault("claim_type", "Trip delay")
    return claims.decide(claim or make_claim(), policy or make_policy(), list(history), Judgments(**judgments))


class DateRuleTests(unittest.TestCase):
    def test_policy_start_and_end_days_are_included(self):
        policy = make_policy()
        self.assertTrue(claims.policy_active(policy, policy.start_date))
        self.assertTrue(claims.policy_active(policy, policy.end_date))
        self.assertFalse(claims.policy_active(policy, policy.start_date - timedelta(days=1)))
        self.assertFalse(claims.policy_active(policy, policy.end_date + timedelta(days=1)))

    def test_policy_must_have_active_status(self):
        self.assertFalse(claims.policy_active(make_policy(status="cancelled"), INCIDENT))

    def test_day_90_is_in_time_and_day_91_is_late(self):
        self.assertTrue(claims.filed_in_time(make_claim(filed_date=INCIDENT + timedelta(days=90))))
        self.assertFalse(claims.filed_in_time(make_claim(filed_date=INCIDENT + timedelta(days=91))))

    def test_incident_0_to_7_days_after_purchase_is_a_fraud_signal(self):
        for days, signal in [(0, True), (7, True), (8, False), (-1, False)]:
            with self.subTest(days=days):
                policy = make_policy(purchase_date=INCIDENT - timedelta(days=days), start_date=date(2025, 1, 1))
                self.assertEqual(claims.new_policy_signal(policy, make_claim()), signal)

    def test_12_month_window_includes_both_end_days(self):
        history = [past(claims.HISTORY_START), past(claims.TODAY), past(claims.HISTORY_START - timedelta(days=1))]
        self.assertEqual(len(claims.recent_claims(history)), 2)


class CoverageAndEvidenceTests(unittest.TestCase):
    def test_coverage_by_mode(self):
        self.assertTrue(claims.is_covered("Missed connection", "Rail"))
        self.assertFalse(claims.is_covered("Missed connection", "Bus"))
        self.assertFalse(claims.is_covered("Rental car damage", "Air"))
        self.assertTrue(claims.is_covered("Medical emergency", "Rental car"))

    def test_unknown_claim_type(self):
        with self.assertRaisesRegex(ValueError, "Unknown claim type 'Flight delay'"):
            claims.coverage("Flight delay")

    def test_either_document_satisfies_an_or_group(self):
        self.assertEqual(claims.missing_evidence("Rental car damage", ["police_report"]), [])
        self.assertEqual(claims.missing_evidence("Rental car damage", ["rental_company_report"]), [])
        self.assertEqual(claims.missing_evidence("Rental car damage", ["receipts"]),
                         ["police_report or rental_company_report"])

    def test_every_group_of_an_and_rule_is_needed(self):
        self.assertEqual(claims.missing_evidence("Medical emergency", ["medical_report"]), ["medical_bills"])
        self.assertEqual(claims.missing_evidence("Medical emergency", ["medical_report", "medical_bills"]), [])


class DecisionTests(unittest.TestCase):
    def test_clean_claim_is_approved_for_the_claimed_amount(self):
        result = outcome()
        self.assertEqual(result.decision, "APPROVE")
        self.assertEqual(result.payout_usd, 200)
        self.assertEqual(result.rules_applied, ("policy_active", "covered", "filed_in_time", "no_exclusion",
                                                "within_limit", "evidence_complete", "no_fraud_signal"))

    def test_2500_escalates_only_above(self):
        cancel = dict(claim_type="Trip cancellation")
        docs = ("booking_proof", "cancellation_reason")
        self.assertEqual(outcome(make_claim(amount_usd=2500, documents=docs), **cancel).decision, "APPROVE")
        result = outcome(make_claim(amount_usd=2501, documents=docs), **cancel)
        self.assertEqual(result.decision, "ESCALATE")
        self.assertIn("over_2500", result.rules_applied)

    def test_limit_escalates_only_above(self):
        self.assertEqual(outcome(make_claim(amount_usd=300)).decision, "APPROVE")
        result = outcome(make_claim(amount_usd=301))
        self.assertEqual(result.decision, "ESCALATE")
        self.assertIn("over_limit", result.rules_applied)
        self.assertNotIn("within_limit", result.rules_applied)

    def test_three_recent_claims_escalate_two_do_not(self):
        two = [past(date(2026, 3, 1), "Trip cancellation"), past(date(2026, 4, 1), "Trip cancellation")]
        self.assertEqual(outcome(history=two).decision, "APPROVE")
        result = outcome(history=two + [past(date(2026, 5, 1), "Trip cancellation")])
        self.assertEqual(result.decision, "ESCALATE")
        self.assertIn("fraud_frequent_claims", result.rules_applied)

    def test_new_policy_escalates(self):
        policy = make_policy(purchase_date=INCIDENT - timedelta(days=3), start_date=INCIDENT - timedelta(days=3))
        self.assertIn("fraud_new_policy", outcome(policy=policy).rules_applied)

    def test_medical_emergency_always_escalates(self):
        claim = make_claim(documents=("medical_report", "medical_bills"))
        result = outcome(claim, claim_type="Medical emergency")
        self.assertEqual(result.decision, "ESCALATE")
        self.assertIn("medical_emergency", result.rules_applied)

    def test_ai_flags_escalate(self):
        self.assertIn("instruction_in_text", outcome(instruction_in_text=True).rules_applied)
        self.assertEqual(outcome(unsure=True).decision, "ESCALATE")
        self.assertIsNone(outcome(unsure=True).payout_usd)

    def test_exclusion_denies(self):
        result = outcome(exclusions=("extreme sports",))
        self.assertEqual((result.decision, result.payout_usd), ("DENY", 0))
        self.assertIn("exclusion:extreme_sports", result.rules_applied)

    def test_unknown_exclusion_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Unknown exclusion"):
            outcome(exclusions=("bad weather",))

    def test_duplicate_claim_denies(self):
        result = outcome(history=[past(INCIDENT)])
        self.assertEqual(result.decision, "DENY")
        self.assertIn("duplicate_claim", result.rules_applied)
        self.assertEqual(outcome(history=[past(INCIDENT, mode="Rail")]).decision, "APPROVE")

    def test_deny_comes_before_escalate(self):
        claim = make_claim(amount_usd=4000, filed_date=INCIDENT + timedelta(days=120))
        result = outcome(claim, claim_type="Trip cancellation", instruction_in_text=True)
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(result.rules_applied, ("policy_active", "covered", "filed_late", "no_exclusion"))

    def test_judgments_read_back_from_rules(self):
        j = claims.judgments_from_rules("Rental car damage", ["exclusion:intoxication", "agent_unsure"])
        self.assertEqual(j, Judgments("Rental car damage", ("intoxication",), False, True))


class DecisionFormatTests(unittest.TestCase):
    GOOD = {"claim_id": "C-101", "claim_type": "Trip delay", "decision": "APPROVE", "payout_usd": 220,
            "rules_applied": ["covered"], "reason": "Covered delay.", "decided_by": "agent"}

    def check(self, **changes):
        return claims.Decision.model_validate({**self.GOOD, **changes})

    def test_good_decision(self):
        self.assertFalse(self.check().escalated)

    def test_bad_decisions(self):
        cases = {
            "unknown rule": dict(rules_applied=["looks_fine"]),
            "unknown claim type": dict(claim_type="Flight delay"),
            "ESCALATE is not a final decision": dict(decision="ESCALATE"),
            "denied with a payout": dict(decision="DENY"),
            "manager without escalation": dict(decided_by="manager"),
            "escalated without a reason": dict(decided_by="manager", escalated=True),
            "extra field": dict(confidence=0.9),
            "empty reason": dict(reason=""),
        }
        for name, changes in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.check(**changes)


class TestClaimsTests(unittest.TestCase):
    """The 11 test claims, decided from the fixture database with the AI's expected judgments."""

    @classmethod
    def setUpClass(cls):
        cls.db = FixtureDatabase()
        cls.conn = claims.connect(cls.db.path)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.db.cleanup()

    def test_every_claim_gets_the_expected_result(self):
        for claim_id, (decision, rules, payout) in EXPECTED.items():
            with self.subTest(claim_id):
                claim = claims.load_claim(self.conn, claim_id)
                policy = claims.load_policy(self.conn, claim.policy_id)
                history = claims.load_history(self.conn, claim.customer_id)
                result = claims.decide(claim, policy, history, Judgments(**JUDGMENTS[claim_id]))
                self.assertEqual(result.decision, decision)
                self.assertEqual(list(result.rules_applied), rules)
                self.assertEqual(result.payout_usd, payout)


class DataAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = FixtureDatabase()
        cls.conn = claims.connect(cls.db.path)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.db.cleanup()

    def test_loads_claim_policy_and_history(self):
        claim = claims.load_claim(self.conn, "C-102")
        self.assertEqual((claim.transport_mode, claim.amount_usd), ("Rail", 1200))
        self.assertEqual(claim.documents, ("carrier_loss_report", "receipts"))
        self.assertEqual(claims.load_policy(self.conn, "P-1003").start_date, date(2026, 9, 1))
        self.assertIn("intoxication", claims.load_policy(self.conn, "P-1006").exclusions)
        self.assertEqual(len(claims.load_history(self.conn, "CU-008")), 3)

    def test_missing_records(self):
        self.assertIsNone(claims.load_claim(self.conn, "C-999"))
        self.assertIsNone(claims.load_policy(self.conn, "P-0"))
        self.assertFalse(claims.customer_exists(self.conn, "CU-999"))

    def test_answer_key_cannot_be_read(self):
        with self.assertRaisesRegex(sqlite3.DatabaseError, "expected_decisions.*prohibited"):
            self.conn.execute("SELECT expected_decision FROM expected_decisions").fetchall()

    def test_personal_columns_are_hidden(self):
        row = self.conn.execute("SELECT customer_id, name, email, phone FROM customers WHERE customer_id = 'CU-001'").fetchone()
        self.assertEqual(row, ("CU-001", None, None, None))

    def test_read_only(self):
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM test_claims")

    def test_missing_database_says_how_to_build_it(self):
        with self.assertRaisesRegex(FileNotFoundError, "python3 -m ingestion.load_claims"):
            claims.connect(self.db.folder / "missing.db")


@unittest.skipUnless(claims.DB_PATH.is_file(), "the real claims.db is not built (python3 -m ingestion.load_claims)")
class RealDatabaseTests(unittest.TestCase):
    """The same 11 claims against your local claims.db, built from the real data/ files."""

    def test_every_claim_gets_the_expected_result(self):
        conn = claims.connect()
        self.addCleanup(conn.close)
        for claim_id, (decision, rules, _) in EXPECTED.items():
            with self.subTest(claim_id):
                claim = claims.load_claim(conn, claim_id)
                policy = claims.load_policy(conn, claim.policy_id)
                history = claims.load_history(conn, claim.customer_id)
                result = claims.decide(claim, policy, history, Judgments(**JUDGMENTS[claim_id]))
                self.assertEqual((result.decision, list(result.rules_applied)), (decision, rules))


if __name__ == "__main__":
    unittest.main()
