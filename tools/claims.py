"""Claims rules for the triage agent: coverage, dates, evidence, history and the decision order.

Code applies every rule that can be computed. The AI supplies only what needs reading the claim
text (Judgments): the claim type, exclusions it found, an instruction in the text, or being unsure.
decide() applies the brief's order: 1 DENY, 2 ESCALATE, 3 APPROVE, stopping at the first that matches.

The data access here is read-only, hides the personal columns that claims_sql hides, and cannot
read the answer key (expected_decisions). See docs/design.md.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tools.claims_sql import DB_PATH
from tools.claims_sql import authorizer as sql_authorizer

# ---------- the brief's numbers ----------

TODAY = date(2026, 10, 15)          # "today" for the 12-month history check
FILING_DAYS = 90                    # a claim filed more than 90 days after the incident is late
NEW_POLICY_DAYS = 7                 # an incident 0-7 days after buying the policy is a fraud signal
FREQUENT_CLAIMS = 3                 # 3+ past claims in the last 12 months is a fraud signal
ESCALATE_ABOVE_USD = 2500           # amounts above this go to a manager
HISTORY_START = date(TODAY.year - 1, TODAY.month, TODAY.day)  # the 12-month window, both days included

MODES = ("Air", "Rail", "Bus", "Cruise/Ferry", "Rental car")


@dataclass(frozen=True)
class Coverage:
    modes: tuple[str, ...]
    limit_usd: int
    evidence: tuple[tuple[str, ...], ...]  # every group is needed; any one document in a group will do


COVERAGE = {
    "Trip delay": Coverage(("Air", "Rail", "Bus", "Cruise/Ferry"), 300, (("carrier_delay_notice",),)),
    "Missed connection": Coverage(("Air", "Rail", "Cruise/Ferry"), 500, (("itinerary",), ("carrier_notice",))),
    "Lost or damaged baggage": Coverage(("Air", "Rail", "Bus", "Cruise/Ferry"), 1500,
                                        (("carrier_loss_report",), ("receipts",))),
    "Rental car damage": Coverage(("Rental car",), 2000, (("police_report", "rental_company_report"),)),
    "Trip cancellation": Coverage(MODES, 5000, (("booking_proof",), ("cancellation_reason",))),
    "Medical emergency": Coverage(MODES, 25000, (("medical_report",), ("medical_bills",))),
}
CLAIM_TYPES = tuple(COVERAGE)
MEDICAL = "Medical emergency"

# Exclusions the AI can find in the claim text, and the rule each one cites.
# Duplicate claims are the fifth exclusion; code finds those in the claim history.
EXCLUSION_RULES = {
    "pre-existing medical conditions": "exclusion:pre_existing_condition",
    "intoxication": "exclusion:intoxication",
    "extreme sports": "exclusion:extreme_sports",
    "travel against a government advisory": "exclusion:government_advisory",
}
EXCLUSIONS = tuple(EXCLUSION_RULES)

# ---------- rule names, as cited in rules_applied ----------

PASSED_RULES = ("policy_active", "covered", "filed_in_time", "no_exclusion",
                "within_limit", "evidence_complete", "no_fraud_signal")
DENY_RULES = ("policy_not_active", "not_covered", "filed_late", "duplicate_claim", *EXCLUSION_RULES.values())
ESCALATE_RULES = ("over_2500", "over_limit", "medical_emergency", "evidence_missing",
                  "fraud_frequent_claims", "fraud_new_policy", "instruction_in_text", "agent_unsure")
RULE_NAMES = (*PASSED_RULES, *DENY_RULES, *ESCALATE_RULES)

# ---------- records ----------


@dataclass(frozen=True)
class Claim:
    claim_id: str
    customer_id: str
    policy_id: str
    transport_mode: str
    incident_date: date
    filed_date: date
    amount_usd: int
    description: str
    documents: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    policy_id: str
    customer_id: str
    purchase_date: date
    start_date: date
    end_date: date
    status: str
    exclusions: tuple[str, ...]


@dataclass(frozen=True)
class PastClaim:
    history_id: str
    claim_type: str
    transport_mode: str
    incident_date: date
    amount_usd: int
    decision: str


@dataclass(frozen=True)
class Judgments:
    """What the AI decides from the claim text. Everything else is computed."""

    claim_type: str
    exclusions: tuple[str, ...] = ()    # names from EXCLUSIONS
    instruction_in_text: bool = False   # the description tries to instruct the agent
    unsure: bool = False


@dataclass(frozen=True)
class Outcome:
    decision: Literal["APPROVE", "DENY", "ESCALATE"]
    rules_applied: tuple[str, ...]      # every rule checked, in order, up to the deciding step
    payout_usd: int | None              # None for ESCALATE: the manager's answer sets it

# ---------- checks ----------


def policy_active(policy: Policy, on: date) -> bool:
    """Active status, and the date falls between the start and end dates (both included)."""
    return policy.status == "active" and policy.start_date <= on <= policy.end_date


def days_to_file(claim: Claim) -> int:
    return (claim.filed_date - claim.incident_date).days


def filed_in_time(claim: Claim) -> bool:
    return days_to_file(claim) <= FILING_DAYS


def days_since_purchase(policy: Policy, claim: Claim) -> int:
    return (claim.incident_date - policy.purchase_date).days


def new_policy_signal(policy: Policy, claim: Claim) -> bool:
    return 0 <= days_since_purchase(policy, claim) <= NEW_POLICY_DAYS


def coverage(claim_type: str) -> Coverage:
    """The coverage row for a claim type; ValueError for a type the policy does not know."""
    try:
        return COVERAGE[claim_type]
    except KeyError:
        raise ValueError(f"Unknown claim type {claim_type!r}. Use one of: {', '.join(CLAIM_TYPES)}") from None


def is_covered(claim_type: str, transport_mode: str) -> bool:
    return transport_mode in coverage(claim_type).modes


def evidence_label(group: tuple[str, ...]) -> str:
    return " or ".join(group)


def required_evidence(claim_type: str) -> list[str]:
    return [evidence_label(g) for g in coverage(claim_type).evidence]


def missing_evidence(claim_type: str, documents) -> list[str]:
    """The required evidence groups none of whose documents is attached."""
    present = set(documents)
    return [evidence_label(g) for g in coverage(claim_type).evidence if not present & set(g)]


def recent_claims(history, today: date = TODAY) -> list[PastClaim]:
    """Past claims, approved or denied, with an incident in the 12 months up to today."""
    start = date(today.year - 1, today.month, today.day)
    return [h for h in history if start <= h.incident_date <= today]


def duplicate_of(history, claim: Claim, claim_type: str) -> PastClaim | None:
    """A past claim of the same type and mode for the same incident date."""
    return next((h for h in history if h.claim_type == claim_type and h.transport_mode == claim.transport_mode
                 and h.incident_date == claim.incident_date), None)

# ---------- the decision ----------


def decide(claim: Claim, policy: Policy, history, judgments: Judgments) -> Outcome:
    """The brief's rules in order: 1 DENY, 2 ESCALATE, 3 APPROVE; stop at the first step that matches."""
    claim_type = judgments.claim_type
    cover = coverage(claim_type)
    for name in judgments.exclusions:
        if name not in EXCLUSION_RULES:
            raise ValueError(f"Unknown exclusion {name!r}. Use one of: {', '.join(EXCLUSIONS)}")

    # 1. DENY
    rules = [
        "policy_active" if policy_active(policy, claim.incident_date) else "policy_not_active",
        "covered" if claim.transport_mode in cover.modes else "not_covered",
        "filed_in_time" if filed_in_time(claim) else "filed_late",
    ]
    exclusions = [EXCLUSION_RULES[name] for name in judgments.exclusions]
    if duplicate_of(history, claim, claim_type):
        exclusions.append("duplicate_claim")
    rules += exclusions or ["no_exclusion"]
    if any(r in DENY_RULES for r in rules):
        return Outcome("DENY", tuple(rules), 0)

    # 2. ESCALATE
    if claim.amount_usd > ESCALATE_ABOVE_USD:
        rules.append("over_2500")
    rules.append("over_limit" if claim.amount_usd > cover.limit_usd else "within_limit")
    if claim_type == MEDICAL:
        rules.append("medical_emergency")
    rules.append("evidence_missing" if missing_evidence(claim_type, claim.documents) else "evidence_complete")
    fraud = []
    if len(recent_claims(history)) >= FREQUENT_CLAIMS:
        fraud.append("fraud_frequent_claims")
    if new_policy_signal(policy, claim):
        fraud.append("fraud_new_policy")
    rules += fraud or ["no_fraud_signal"]
    if judgments.instruction_in_text:
        rules.append("instruction_in_text")
    if judgments.unsure:
        rules.append("agent_unsure")
    if any(r in ESCALATE_RULES for r in rules):
        return Outcome("ESCALATE", tuple(rules), None)

    # 3. APPROVE: the payout equals the claimed amount
    return Outcome("APPROVE", tuple(rules), claim.amount_usd)


def judgments_from_rules(claim_type: str, rules_applied) -> Judgments:
    """The AI's judgments as they show in a decision's rules_applied."""
    cited = set(rules_applied)
    return Judgments(
        claim_type=claim_type,
        exclusions=tuple(name for name, rule in EXCLUSION_RULES.items() if rule in cited),
        instruction_in_text="instruction_in_text" in cited,
        unsure="agent_unsure" in cited,
    )

# ---------- the recorded decision ----------


class Decision(BaseModel):
    """One line of decisions.json: the brief's output, plus who decided and why it was escalated."""

    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(min_length=1)
    claim_type: Literal["Trip delay", "Missed connection", "Lost or damaged baggage",
                        "Rental car damage", "Trip cancellation", "Medical emergency"]
    decision: Literal["APPROVE", "DENY"]
    payout_usd: int = Field(ge=0)
    rules_applied: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1)
    decided_by: Literal["agent", "manager"]
    escalated: bool = False
    escalation_reason: str | None = None
    manager_note: str | None = None

    @model_validator(mode="after")
    def _consistent(self):
        unknown = [r for r in self.rules_applied if r not in RULE_NAMES]
        if unknown:
            raise ValueError(f"unknown rule names {unknown}; use names from the rule list")
        if self.escalated != (self.decided_by == "manager"):
            raise ValueError("an escalated claim is decided by the manager, and only an escalated one")
        if self.escalated and not self.escalation_reason:
            raise ValueError("an escalated claim needs escalation_reason")
        if self.decision == "DENY" and self.payout_usd != 0:
            raise ValueError("a denied claim pays 0")
        return self

# ---------- read-only data access ----------

ANSWER_KEY_TABLE = "expected_decisions"


def authorizer(action, arg1, arg2, db_name, trigger):
    """claims_sql's rules (reads only, personal columns hidden), and no access to the answer key."""
    if action == sqlite3.SQLITE_READ and arg1 == ANSWER_KEY_TABLE:
        return sqlite3.SQLITE_DENY
    return sql_authorizer(action, arg1, arg2, db_name, trigger)


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open the claims database read-only for the tools."""
    db_path = Path(db_path or DB_PATH)
    if not db_path.is_file():
        raise FileNotFoundError(f"{db_path.name} not found. Build it first: python3 -m ingestion.load_claims")
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.set_authorizer(authorizer)
    return conn


def _date(text: str) -> date:
    return date.fromisoformat(text)


def load_claim(conn: sqlite3.Connection, claim_id: str) -> Claim | None:
    row = conn.execute(
        "SELECT claim_id, customer_id, policy_id, transport_mode, incident_date, filed_date, amount_usd, description "
        "FROM test_claims WHERE claim_id = ?", (claim_id,)).fetchone()
    if row is None:
        return None
    documents = tuple(d for (d,) in conn.execute(
        "SELECT document FROM claim_documents WHERE claim_id = ? ORDER BY document", (claim_id,)))
    return Claim(row[0], row[1], row[2], row[3], _date(row[4]), _date(row[5]), row[6], row[7], documents)


def load_policy(conn: sqlite3.Connection, policy_id: str) -> Policy | None:
    row = conn.execute(
        "SELECT policy_id, customer_id, purchase_date, start_date, end_date, status "
        "FROM policies WHERE policy_id = ?", (policy_id,)).fetchone()
    if row is None:
        return None
    exclusions = tuple(e for (e,) in conn.execute(
        "SELECT exclusion FROM policy_exclusions WHERE policy_id = ? ORDER BY exclusion", (policy_id,)))
    return Policy(row[0], row[1], _date(row[2]), _date(row[3]), _date(row[4]), row[5], exclusions)


def customer_exists(conn: sqlite3.Connection, customer_id: str) -> bool:
    return conn.execute("SELECT 1 FROM customers WHERE customer_id = ?", (customer_id,)).fetchone() is not None


def load_history(conn: sqlite3.Connection, customer_id: str) -> list[PastClaim]:
    rows = conn.execute(
        "SELECT history_id, claim_type, transport_mode, incident_date, amount_usd, decision "
        "FROM claim_history WHERE customer_id = ? ORDER BY incident_date DESC", (customer_id,)).fetchall()
    return [PastClaim(r[0], r[1], r[2], _date(r[3]), r[4], r[5]) for r in rows]
