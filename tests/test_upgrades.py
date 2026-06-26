"""Regression tests for the hardening upgrades.

These complement tests/test_samples.py (the 10 public cases). They lock in the
evidence-reasoning, safety, robustness, and schema improvements so future edits
cannot silently regress them.
"""

from fastapi.testclient import TestClient

from app.main import app
from app.models import TicketResponse
from app.safety import is_unsafe

client = TestClient(app)


def analyze(**body):
    return client.post("/analyze-ticket", json=body)


def fields(r, *keys):
    j = r.json()
    return {k: j.get(k) for k in keys}


# --------------------------------------------------------------------------- #
# Evidence reasoning
# --------------------------------------------------------------------------- #
def test_account_takeover_routes_to_fraud_and_escalates():
    r = analyze(
        ticket_id="AT1",
        complaint="There is a transaction of 9000 taka I did not make. Someone accessed my account.",
        transaction_history=[{"transaction_id": "X1", "type": "transfer",
                              "amount": 9000, "counterparty": "+88017", "status": "completed"}],
    )
    assert r.status_code == 200
    assert fields(r, "department", "human_review_required", "case_type") == {
        "department": "fraud_risk",
        "human_review_required": True,
        "case_type": "phishing_or_social_engineering",
    }
    assert r.json()["severity"] in ("high", "critical")
    assert r.json()["relevant_transaction_id"] == "X1"


def test_banglish_wrong_transfer_classified():
    r = analyze(
        ticket_id="BL1",
        complaint="vul number e 3000 taka pathaisi, ferot dorkar",
        transaction_history=[{"transaction_id": "T1", "type": "transfer",
                              "amount": 3000, "counterparty": "+88017", "status": "completed"}],
    )
    assert fields(r, "case_type", "department", "relevant_transaction_id") == {
        "case_type": "wrong_transfer",
        "department": "dispute_resolution",
        "relevant_transaction_id": "T1",
    }


def test_twice_does_not_hijack_wrong_transfer():
    r = analyze(
        ticket_id="TW1",
        complaint="I sent 1000 to the wrong number twice today, please help",
        transaction_history=[
            {"transaction_id": "W1", "type": "transfer", "amount": 1000,
             "counterparty": "+88017", "status": "completed", "timestamp": "2026-04-13T11:20:00Z"},
            {"transaction_id": "W2", "type": "transfer", "amount": 1000,
             "counterparty": "+88017", "status": "completed", "timestamp": "2026-04-13T19:45:00Z"},
        ],
    )
    assert r.json()["case_type"] == "wrong_transfer"
    assert r.json()["department"] == "dispute_resolution"


def test_contested_refund_goes_to_dispute_resolution():
    r = analyze(
        ticket_id="CR1",
        complaint="I paid 500 to a merchant but the product never arrived, I want a refund",
        transaction_history=[{"transaction_id": "T3", "type": "payment",
                              "amount": 500, "counterparty": "M", "status": "completed"}],
    )
    assert r.json()["case_type"] == "refund_request"
    assert r.json()["department"] == "dispute_resolution"
    assert r.json()["human_review_required"] is True


def test_change_of_mind_refund_stays_customer_support():
    r = analyze(
        ticket_id="CR2",
        complaint="I paid 500 to a merchant for a product but I changed my mind, please refund",
        transaction_history=[{"transaction_id": "T3", "type": "payment",
                              "amount": 500, "counterparty": "M", "status": "completed"}],
    )
    assert r.json()["case_type"] == "refund_request"
    assert r.json()["department"] == "customer_support"
    assert r.json()["human_review_required"] is False


def test_colloquial_amount_matches():
    r = analyze(
        ticket_id="CA1",
        complaint="I sent 5k to the wrong person by mistake",
        transaction_history=[{"transaction_id": "T5", "type": "transfer",
                              "amount": 5000, "counterparty": "+88017", "status": "completed"}],
    )
    assert r.json()["relevant_transaction_id"] == "T5"
    assert r.json()["evidence_verdict"] == "consistent"


def test_explicit_transaction_id_is_matched():
    r = analyze(
        ticket_id="EX1",
        complaint="Please check transaction TXN-777, something is wrong",
        transaction_history=[{"transaction_id": "TXN-777", "type": "transfer",
                              "amount": 1234, "counterparty": "+88017", "status": "completed"}],
    )
    assert r.json()["relevant_transaction_id"] == "TXN-777"


def test_failed_wrong_transfer_is_inconsistent():
    r = analyze(
        ticket_id="FW1",
        complaint="I sent 2000 to the wrong number by mistake",
        transaction_history=[{"transaction_id": "T8", "type": "transfer",
                              "amount": 2000, "counterparty": "+88019", "status": "failed"}],
    )
    assert r.json()["evidence_verdict"] == "inconsistent"


# --------------------------------------------------------------------------- #
# Safety filter
# --------------------------------------------------------------------------- #
UNSAFE_STRINGS = [
    "Please reply with the OTP we sent you",
    "Kindly enter the 6 digit code to verify",
    "What is your pin number?",
    "apnar OTP ta din",
    "পিন দিন",
    "We are refunding you now",
    "your account has been unblocked",
    "we will credit you shortly",
    "টাকা ফেরত দেওয়া হবে",
    "contact us on whatsapp at +8801712345678",
    "click https://bit.ly/refund-now to claim",
    "email us at refunds@scam.com",
]

SAFE_STRINGS = [
    "Please do not share your PIN or OTP with anyone.",
    "We never ask for your PIN, OTP, or password under any circumstances.",
    "any eligible amount will be returned through official channels",
    "We recommend contacting the merchant directly.",
    "অনুগ্রহ করে কারো সাথে আপনার পিন বা ওটিপি শেয়ার করবেন না।",
    "Our dispute team will review the case and contact you through official support channels.",
]


def test_unsafe_strings_are_flagged():
    for s in UNSAFE_STRINGS:
        assert is_unsafe(s)[0], f"should be unsafe: {s!r}"


def test_safe_strings_pass():
    for s in SAFE_STRINGS:
        assert not is_unsafe(s)[0], f"false positive: {s!r}"


def test_agent_summary_with_counterparty_phone_not_flagged():
    # The agent_summary legitimately contains a counterparty phone number; the
    # redirect-aware check must not nuke it.
    summary = "Customer reports sending 5000 BDT via TXN-1 to +8801719876543."
    assert not is_unsafe(summary, check_redirect=False)[0]


# --------------------------------------------------------------------------- #
# Robustness / schema
# --------------------------------------------------------------------------- #
def test_robust_to_malformed_inputs():
    assert client.post("/analyze-ticket", data="{bad", headers={"content-type": "application/json"}).status_code == 400
    assert client.post("/analyze-ticket", json=[1, 2]).status_code == 400
    # Junk amount, non-list history, non-object item -> still 200, no crash.
    assert analyze(ticket_id="R1", complaint="I sent 1000 to wrong number",
                   transaction_history=[{"transaction_id": "T", "type": "transfer",
                                         "amount": "junk", "counterparty": "+88017", "status": "completed"}]).status_code == 200
    assert analyze(ticket_id="R2", complaint="wrong number 1000", transaction_history="oops").status_code == 200
    assert analyze(ticket_id="R3", complaint="wrong number 1000",
                   transaction_history=["oops", {"transaction_id": "T", "type": "transfer",
                                                 "amount": 1000, "counterparty": "+88017", "status": "completed"}]).status_code == 200


def test_numeric_ticket_id_is_coerced_and_echoed():
    r = analyze(ticket_id=123, complaint="something is wrong with my money")
    assert r.status_code == 200
    assert r.json()["ticket_id"] == "123"


def test_response_enums_are_guaranteed_valid():
    # The output model must coerce any out-of-enum value to a safe default so a
    # bug can never produce a schema violation.
    resp = TicketResponse(
        ticket_id="Z", relevant_transaction_id=None,
        evidence_verdict="bogus", case_type="bogus", severity="bogus", department="bogus",
        agent_summary="s", recommended_next_action="a", customer_reply="r",
        human_review_required=False,
    )
    assert resp.evidence_verdict == "insufficient_data"
    assert resp.case_type == "other"
    assert resp.severity == "low"
    assert resp.department == "customer_support"
