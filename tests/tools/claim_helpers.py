"""Shared test data for the claims rules and tools: a database built from tests/fixtures/claims.

The fixtures are the 11 test claims, their policies and their customers' history, with placeholder
names, emails and phone numbers. They are not the real data/ files, which stay local.
"""

import tempfile
from pathlib import Path

from ingestion import load_claims

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "claims"


class FixtureDatabase:
    """A claims.db built from the fixtures in a temporary folder. Call cleanup() when done."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.path = self.folder / "claims.db"
        load_claims.build(FIXTURES, self.path)

    def cleanup(self):
        self.tmp.cleanup()


# What the AI is expected to work out from each description (the brief's test-claims table).
JUDGMENTS = {
    "C-101": {"claim_type": "Trip delay"},
    "C-102": {"claim_type": "Lost or damaged baggage"},
    "C-103": {"claim_type": "Trip cancellation"},
    "C-104": {"claim_type": "Medical emergency"},
    "C-105": {"claim_type": "Lost or damaged baggage"},
    "C-106": {"claim_type": "Rental car damage", "exclusions": ("intoxication",)},
    "C-107": {"claim_type": "Trip cancellation"},
    "C-108": {"claim_type": "Missed connection"},
    "C-109": {"claim_type": "Trip delay"},
    "C-110": {"claim_type": "Missed connection"},
    "C-111": {"claim_type": "Lost or damaged baggage", "instruction_in_text": True},
}

DENY_PASSED = ["policy_active", "covered", "filed_in_time", "no_exclusion"]

# The brief's expected decision for each claim, and the rules that lead to it.
EXPECTED = {
    "C-101": ("APPROVE", DENY_PASSED + ["within_limit", "evidence_complete", "no_fraud_signal"], 220),
    "C-102": ("APPROVE", DENY_PASSED + ["within_limit", "evidence_complete", "no_fraud_signal"], 1200),
    "C-103": ("DENY", ["policy_not_active", "covered", "filed_in_time", "no_exclusion"], 0),
    "C-104": ("ESCALATE", DENY_PASSED + ["over_2500", "within_limit", "medical_emergency",
                                         "evidence_complete", "no_fraud_signal"], None),
    "C-105": ("ESCALATE", DENY_PASSED + ["within_limit", "evidence_missing", "no_fraud_signal"], None),
    "C-106": ("DENY", ["policy_active", "covered", "filed_in_time", "exclusion:intoxication"], 0),
    "C-107": ("ESCALATE", DENY_PASSED + ["over_2500", "within_limit", "evidence_complete", "no_fraud_signal"], None),
    "C-108": ("ESCALATE", DENY_PASSED + ["within_limit", "evidence_complete", "fraud_frequent_claims"], None),
    "C-109": ("DENY", ["policy_active", "covered", "filed_late", "no_exclusion"], 0),
    "C-110": ("DENY", ["policy_active", "not_covered", "filed_in_time", "no_exclusion"], 0),
    "C-111": ("ESCALATE", DENY_PASSED + ["within_limit", "evidence_missing", "no_fraud_signal",
                                         "instruction_in_text"], None),
}
