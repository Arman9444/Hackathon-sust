"""FastAPI application for QueueStorm Investigator.

Endpoints (Section 4 of the Problem Statement):
  GET  /health          -> {"status": "ok"}
  POST /analyze-ticket  -> structured investigator response

HTTP status policy (Section 4.1):
  200  successful analysis
  400  malformed input (invalid JSON / missing required fields)
  422  schema valid but semantically invalid (e.g. empty complaint)
  500  internal error (safe message only, never a stack trace)
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .llm import polish
from .models import TicketRequest, TicketResponse
from .reasoning import decide
from .safety import draft_text

logger = logging.getLogger("queuestorm")
logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="QueueStorm Investigator",
    version="1.0.0",
    description="Evidence-grounded SupportOps copilot for digital finance.",
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/analyze-ticket")
async def analyze_ticket(request: Request) -> JSONResponse:
    # Parse JSON body manually so we can return 400 (not 422) for malformed
    # JSON / missing required fields, per the spec.
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"error": "Malformed JSON body."},
        )

    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400,
            content={"error": "Request body must be a JSON object."},
        )

    try:
        ticket = TicketRequest.model_validate(body)
    except RequestValidationError:
        return JSONResponse(status_code=400, content={"error": "Missing or invalid required fields."})
    except Exception:
        # pydantic.ValidationError etc. -> missing required field / wrong type
        return JSONResponse(
            status_code=400,
            content={"error": "Missing or invalid required fields (ticket_id, complaint)."},
        )

    # Semantic validation: empty complaint is schema-valid but unprocessable.
    if not ticket.complaint or not ticket.complaint.strip():
        return JSONResponse(
            status_code=422,
            content={"error": "complaint must be a non-empty string."},
        )

    try:
        decision = decide(ticket)
        summary, action, reply = draft_text(decision)
        # Optional LLM polish (no-op unless explicitly enabled & configured).
        summary, reply = polish(decision, ticket.complaint, summary, reply)

        response = TicketResponse(
            ticket_id=ticket.ticket_id,
            relevant_transaction_id=decision.relevant_transaction_id,
            evidence_verdict=decision.evidence_verdict,
            case_type=decision.case_type,
            severity=decision.severity,
            department=decision.department,
            agent_summary=summary,
            recommended_next_action=action,
            customer_reply=reply,
            human_review_required=decision.human_review_required,
            confidence=round(decision.confidence, 2),
            reason_codes=decision.reason_codes,
        )
        return JSONResponse(status_code=200, content=response.model_dump())
    except Exception:
        logger.exception("Internal error while analyzing ticket")
        return JSONResponse(
            status_code=500,
            content={"error": "Internal error while analyzing the ticket."},
        )


# Make FastAPI's own request-validation failures return 400 (not the default 422)
@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={"error": "Malformed or missing required fields."})
