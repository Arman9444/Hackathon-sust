"""Pydantic models for the QueueStorm Investigator API contract.

The request model is intentionally lenient: only ticket_id and complaint are
required, every other field is optional, and unknown extra fields are ignored
rather than rejected. This keeps the service robust against the wide variety of
inputs the judge harness may send (Section 5 of the Problem Statement).
"""

from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field

# --- Enums (kept as plain string Literals via validation in reasoning, not here) ---
# We deliberately do NOT enforce input enums strictly; the harness may send
# values we should tolerate. Output enums are produced by our own code and are
# therefore always valid.


class TransactionEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    transaction_id: Optional[str] = None
    timestamp: Optional[str] = None
    type: Optional[str] = None
    amount: Optional[float] = None
    counterparty: Optional[str] = None
    status: Optional[str] = None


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
