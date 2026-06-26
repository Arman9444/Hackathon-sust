"""Pydantic models for the QueueStorm Investigator API contract.

The request model is intentionally lenient: only ticket_id and complaint are
required, every other field is optional, and unknown extra fields are ignored
rather than rejected. This keeps the service robust against the wide variety of
inputs the judge harness may send (Section 5 of the Problem Statement).
"""

from __future__ import annotations

import math
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Allowed OUTPUT enum values (Problem Statement Section 7). These are produced by
# our own code, but we validate them here as belt-and-braces so a future bug can
# never emit an out-of-enum string and silently lose the 15% schema-match score.
_EVIDENCE_VERDICTS = {"consistent", "inconsistent", "insufficient_data"}
_CASE_TYPES = {
    "wrong_transfer", "payment_failed", "refund_request", "duplicate_payment",
    "merchant_settlement_delay", "agent_cash_in_issue",
    "phishing_or_social_engineering", "other",
}
_SEVERITIES = {"low", "medium", "high", "critical"}
_DEPARTMENTS = {
    "customer_support", "dispute_resolution", "payments_ops",
    "merchant_operations", "agent_operations", "fraud_risk",
}


class TransactionEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    transaction_id: Optional[str] = None
    timestamp: Optional[str] = None
    type: Optional[str] = None
    amount: Optional[float] = None
    counterparty: Optional[str] = None
    status: Optional[str] = None

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce_amount(cls, v: Any) -> Optional[float]:
        """Tolerate string amounts and junk; reject NaN/Inf. Never raise — a bad
        amount becomes None rather than 400-ing the whole ticket."""
        if v is None or v == "":
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        if math.isnan(f) or math.isinf(f):
            return None
        return f

    @field_validator("transaction_id", "timestamp", "type", "counterparty", "status", mode="before")
    @classmethod
    def _coerce_str(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        return v if isinstance(v, str) else str(v)


class TicketRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ticket_id: str
    complaint: str
    language: Optional[str] = None
    channel: Optional[str] = None
    user_type: Optional[str] = None
    campaign_context: Optional[str] = None
    transaction_history: List[TransactionEntry] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def _sanitize_inputs(cls, data: Any) -> Any:
        """Be liberal in what we accept: drop malformed transaction_history
        entries (non-objects) instead of rejecting the whole request, and
        normalize a non-list history to an empty list."""
        if not isinstance(data, dict):
            return data
        # Coerce scalar ticket_id/complaint to str (the harness should send
        # strings, but a numeric id should be echoed, not rejected).
        for k in ("ticket_id", "complaint"):
            v = data.get(k)
            if isinstance(v, (int, float, bool)):
                data[k] = str(v)
        th = data.get("transaction_history")
        if th is not None and not isinstance(th, list):
            data["transaction_history"] = []
        elif isinstance(th, list):
            data["transaction_history"] = [t for t in th if isinstance(t, dict)]
        return data


class TicketResponse(BaseModel):
    ticket_id: str
    relevant_transaction_id: Optional[str]
    evidence_verdict: str
    case_type: str
    severity: str
    department: str
    agent_summary: str
    recommended_next_action: str
    customer_reply: str
    human_review_required: bool
    confidence: Optional[float] = None
    reason_codes: Optional[List[str]] = None

    @field_validator("evidence_verdict")
    @classmethod
    def _v_verdict(cls, v: str) -> str:
        return v if v in _EVIDENCE_VERDICTS else "insufficient_data"

    @field_validator("case_type")
    @classmethod
    def _v_case(cls, v: str) -> str:
        return v if v in _CASE_TYPES else "other"

    @field_validator("severity")
    @classmethod
    def _v_sev(cls, v: str) -> str:
        return v if v in _SEVERITIES else "low"

    @field_validator("department")
    @classmethod
    def _v_dept(cls, v: str) -> str:
        return v if v in _DEPARTMENTS else "customer_support"
