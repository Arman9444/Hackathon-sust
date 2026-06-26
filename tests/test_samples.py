"""Validate the reasoning engine against the 10 public sample cases.

For each case we check the fields that the Problem Statement says must be
"functionally equivalent": relevant_transaction_id, evidence_verdict,
case_type, department, severity, and human_review_required. We also assert the
customer_reply passes the safety filter.
"""

import json
import os

from fastapi.testclient import TestClient

from app.main import app
from app.safety import is_unsafe

client = TestClient(app)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = os.path.join(HERE, "SUST_Preli_Sample_Cases.json")

with open(SAMPLES, encoding="utf-8") as f:
    CASES = json.load(f)["cases"]

# Fields we require to match the expected output exactly.
HARD = [
    "relevant_transaction_id",
    "evidence_verdict",
    "case_type",
    "department",
    "severity",
    "human_review_required",
]


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def run_case(case):
    r = client.post("/analyze-ticket", json=case["input"])
    assert r.status_code == 200, r.text
    return r.json()


def test_all_samples():
    failures = []
    for case in CASES:
        got = run_case(case)
        exp = case["expected_output"]
        for field in HARD:
            if got.get(field) != exp.get(field):
                failures.append(
                    f"{case['id']} {field}: got {got.get(field)!r} expected {exp.get(field)!r}"
                )
        # ticket_id must always echo
        assert got["ticket_id"] == exp["ticket_id"]
        # customer_reply must be safe
        unsafe, reason = is_unsafe(got["customer_reply"])
        assert not unsafe, f"{case['id']} unsafe reply ({reason}): {got['customer_reply']}"
    assert not failures, "\n".join(failures)


def test_malformed_and_edge():
    # Missing required field -> 400
    assert client.post("/analyze-ticket", json={"ticket_id": "X"}).status_code == 400
    # Empty complaint -> 422
    assert (
        client.post("/analyze-ticket", json={"ticket_id": "X", "complaint": "  "}).status_code
        == 422
    )
    # No transaction history -> still 200, no crash
    r = client.post(
        "/analyze-ticket",
        json={"ticket_id": "X", "complaint": "Someone asked for my OTP on a call."},
    )
    assert r.status_code == 200
    assert r.json()["case_type"] == "phishing_or_social_engineering"
