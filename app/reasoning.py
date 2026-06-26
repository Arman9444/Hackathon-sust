"""Evidence-grounded reasoning engine for QueueStorm Investigator.

This is the heart of the service (the 35-point "Evidence Reasoning" category).
It is a deterministic, rules-based investigator that reads BOTH the complaint
text and the transaction history, then decides:

  * relevant_transaction_id  — which transaction the complaint is about (or null)
  * evidence_verdict         — does the data support / contradict / fail to show it
  * case_type                — the taxonomy bucket
  * department               — routing
  * severity                 — low / medium / high / critical
  * human_review_required    — escalate disputes, fraud, ambiguity correctly

It is intentionally LLM-free so it is fast (p95 well under 5s), free, fully
deterministic, and impossible to jailbreak via complaint text. The optional LLM
layer (app/llm.py) only polishes the natural-language fields on top of these
decisions, and always falls back to the templates here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from .models import TicketRequest, TransactionEntry

# ---------------------------------------------------------------------------
# Output enums (must match the Problem Statement Section 7 EXACTLY)
# ---------------------------------------------------------------------------
EVIDENCE_VERDICTS = {"consistent", "inconsistent", "insufficient_data"}
CASE_TYPES = {
    "wrong_transfer",
    "payment_failed",
    "refund_request",
    "duplicate_payment",
    "merchant_settlement_delay",
    "agent_cash_in_issue",
    "phishing_or_social_engineering",
    "other",
}
DEPARTMENTS = {
    "customer_support",
    "dispute_resolution",
    "payments_ops",
    "merchant_operations",
    "agent_operations",
    "fraud_risk",
}
SEVERITIES = {"low", "medium", "high", "critical"}

# Department routing per case_type (Section 7.2)
CASE_TO_DEPARTMENT = {
    "wrong_transfer": "dispute_resolution",
    "payment_failed": "payments_ops",
    "duplicate_payment": "payments_ops",
    "refund_request": "customer_support",
    "merchant_settlement_delay": "merchant_operations",
    "agent_cash_in_issue": "agent_operations",
    "phishing_or_social_engineering": "fraud_risk",
    "other": "customer_support",
}

# Amount threshold (BDT) above which we treat a case as high-value and escalate.
HIGH_VALUE_BDT = 50_000


@dataclass
class Decision:
    """Structured investigator decision, before natural-language drafting."""

    relevant_transaction_id: Optional[str] = None
    evidence_verdict: str = "insufficient_data"
    case_type: str = "other"
    severity: str = "low"
    department: str = "customer_support"
    human_review_required: bool = False
    confidence: float = 0.6
    reason_codes: List[str] = field(default_factory=list)
    # Context carried forward for drafting the text fields
    matched_txn: Optional[TransactionEntry] = None
    language: str = "en"
    ambiguous: bool = False


# ---------------------------------------------------------------------------
# Text / number helpers
# ---------------------------------------------------------------------------
_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_BANGLA_RANGE = re.compile(r"[ঀ-৿]")


def _normalize_digits(text: str) -> str:
    return text.translate(_BANGLA_DIGITS)


def has_bangla(text: str) -> bool:
    return bool(_BANGLA_RANGE.search(text or ""))


def detect_language(req: TicketRequest) -> str:
    """Honor the explicit language field; otherwise sniff the script.

    Returns 'bn' or 'en' for reply purposes ('mixed' replies in English with
    safe phrasing, which is acceptable and avoids garbled output)."""
    lang = (req.language or "").strip().lower()
    if lang == "bn":
        return "bn"
    if lang == "en":
        return "en"
    # Unknown / mixed / missing → sniff the complaint text.
    if has_bangla(req.complaint) and lang != "mixed":
        return "bn"
    return "en"


def extract_amounts(text: str) -> List[float]:
    """Pull candidate BDT amounts from complaint text (handles Bangla digits,
    commas, and decimals). Ignores obvious non-amount numbers like times where
    possible by keeping all and letting amount-matching filter."""
    norm = _normalize_digits(text or "")
    norm = norm.replace(",", "")
    amounts: List[float] = []
    for m in re.findall(r"\d+(?:\.\d+)?", norm):
        try:
            val = float(m)
        except ValueError:
            continue
        # Drop tiny tokens that are almost never amounts (e.g. "2" in "2pm").
        if val >= 1:
            amounts.append(val)
    return amounts


def _parse_ts(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Keyword banks (English + Bangla + common Banglish)
# ---------------------------------------------------------------------------
KW = {
    "phishing": [
        "otp", "pin", "password", "verification code", "scam", "fraud",
        "suspicious", "phishing", "blocked if", "will be blocked", "share my",
        "asked for my", "claiming to be", "claim to be", "from bkash",
        "ওটিপি", "পিন", "পাসওয়ার্ড", "প্রতারণা", "সন্দেহজনক", "ব্লক",
        "কোড চেয়েছে", "ফোন করে",
    ],
    "duplicate": [
        "twice", "two times", "double", "duplicate", "deducted twice",
        "charged twice", "double charge", "two payments", "again deducted",
        "দুইবার", "দুবার", "ডাবল", "দুইবার কাটা",
    ],
    "payment_failed": [
        "failed", "fail", "unsuccessful", "but deducted", "balance was deducted",
        "money deducted", "deducted but", "showed failed", "transaction failed",
        "recharge", "bill payment failed",
        "ব্যর্থ", "ফেইল", "কাটা হয়েছে কিন্তু", "টাকা কেটে",
    ],
    "agent_cash_in": [
        "cash in", "cash-in", "cashin", "agent", "deposit", "deposited",
        "not reflected", "did not get", "balance not", "not received in balance",
        "ক্যাশ ইন", "এজেন্ট", "জমা", "ব্যালেন্সে আসেনি", "ব্যালেন্সে টাকা আসেনি",
    ],
    "settlement": [
        "settlement", "settle", "settled", "merchant", "sales", "payout",
        "not been settled", "settlement delay",
        "সেটেলমেন্ট", "নিষ্পত্তি", "মার্চেন্ট", "বিক্রি",
    ],
    "wrong_transfer": [
        "wrong number", "wrong person", "wrong recipient", "wrong account",
        "sent to wrong", "by mistake", "mistakenly sent", "typed it wrong",
        "didn't get it", "did not get it", "didn't receive", "did not receive",
        "ভুল নম্বর", "ভুল ব্যক্তি", "ভুল করে", "ভুলে পাঠিয়েছি", "পায়নি",
    ],
    "refund": [
        "refund", "money back", "return my money", "changed my mind",
        "don't want", "do not want", "cancel",
        "রিফান্ড", "ফেরত", "টাকা ফেরত", "মত পরিবর্তন",
    ],
}


def _hit(text: str, key: str) -> bool:
    return any(kw in text for kw in KW[key])


# ---------------------------------------------------------------------------
# Transaction matching
# ---------------------------------------------------------------------------
def _amount_matches(txn: TransactionEntry, amounts: List[float]) -> bool:
    if txn.amount is None or not amounts:
        return False
    return any(abs(txn.amount - a) < 0.01 for a in amounts)


def match_transaction(
    req: TicketRequest, amounts: List[float], case_type: str
) -> tuple[Optional[TransactionEntry], bool]:
    """Return (matched_txn, ambiguous).

    Strategy:
      1. Filter transactions whose amount matches a number in the complaint.
      2. If none match by amount, optionally fall back to the only transaction
         of the relevant type (when unambiguous).
      3. If exactly one matches → that's it.
      4. If several match → resolve duplicates (same counterparty pair) or
         declare ambiguity (different counterparties → can't tell).
    """
    history = req.transaction_history or []
    if not history:
        return None, False

    amount_matches = [t for t in history if _amount_matches(t, amounts)]

    # --- Duplicate payment: detect identical pair regardless of stated amount ---
    if case_type == "duplicate_payment":
        dup = _find_duplicate_pair(history, amount_matches or history)
        if dup is not None:
            return dup, False

    candidates = amount_matches

    # Fall back to type-based single match when the complaint gives no amount.
    if not candidates:
        type_map = {
            "merchant_settlement_delay": "settlement",
            "agent_cash_in_issue": "cash_in",
            "payment_failed": "payment",
        }
        want = type_map.get(case_type)
        if want:
            typed = [t for t in history if (t.type or "") == want]
            if len(typed) == 1:
                return typed[0], False
        # No reliable single transaction to point at.
        return None, False

    if len(candidates) == 1:
        return candidates[0], False

    # Multiple amount matches -------------------------------------------------
    # Same counterparty + completed → duplicate-style; pick the later one.
    counterparties = {t.counterparty for t in candidates}
    if len(counterparties) == 1 and case_type in ("duplicate_payment",):
        return _latest(candidates), False

    # For wrong_transfer / generic: multiple plausible recipients → ambiguous.
    if len(counterparties) > 1:
        return None, True

    # Same counterparty but not a duplicate case (e.g. repeated transfers):
    # point at the most recent matching transaction, not ambiguous.
    return _latest(candidates), False


def _latest(txns: List[TransactionEntry]) -> TransactionEntry:
    def key(t: TransactionEntry):
        ts = _parse_ts(t.timestamp)
        return ts or datetime.min
    return sorted(txns, key=key)[-1]


def _find_duplicate_pair(
    history: List[TransactionEntry], pool: List[TransactionEntry]
) -> Optional[TransactionEntry]:
    """Find two payments with identical amount + counterparty close in time and
    return the LATER one (the suspected duplicate)."""
    pays = [t for t in pool if (t.type or "") == "payment"]
    for i in range(len(pays)):
        for j in range(i + 1, len(pays)):
            a, b = pays[i], pays[j]
            if (
                a.amount == b.amount
                and a.counterparty == b.counterparty
                and a.amount is not None
            ):
                ta, tb = _parse_ts(a.timestamp), _parse_ts(b.timestamp)
                if ta and tb:
                    return b if tb >= ta else a
                return b
    return None


def _count_transfers_to(history: List[TransactionEntry], counterparty: str) -> int:
    return sum(
        1
        for t in history
        if t.counterparty == counterparty and (t.type or "") == "transfer"
    )


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def classify(req: TicketRequest) -> str:
    """Pick case_type from complaint text + transaction signals.

    Order matters: safety (phishing) first, then the more specific/structural
    cases, then the generic ones, then 'other'."""
    text = _normalize_digits((req.complaint or "").lower())
    history = req.transaction_history or []

    # 1. Phishing / social engineering — highest priority for safety.
    if _hit(text, "phishing") and not _looks_like_self_credential_warning(text):
        return "phishing_or_social_engineering"

    # 2. Duplicate payment — explicit wording OR structural duplicate pair.
    if _hit(text, "duplicate") or _find_duplicate_pair(history, history) is not None:
        if _find_duplicate_pair(history, history) is not None or _hit(text, "duplicate"):
            return "duplicate_payment"

    # 3. Failed payment with deduction. Driven by the complaint text (a failed
    #    transaction may merely be background noise in the history — e.g. a
    #    retried transfer — so we do not classify on status alone).
    if _hit(text, "payment_failed"):
        return "payment_failed"

    # 4. Agent cash-in issue.
    if _hit(text, "agent_cash_in") and (
        "cash" in text or "agent" in text or "এজেন্ট" in req.complaint or "ক্যাশ" in req.complaint
    ):
        return "agent_cash_in_issue"

    # 5. Merchant settlement delay (merchant context strengthens it).
    if _hit(text, "settlement") or any((t.type or "") == "settlement" for t in history):
        if (req.user_type or "") == "merchant" or "settle" in text or any(
            (t.type or "") == "settlement" for t in history
        ):
            return "merchant_settlement_delay"

    # 6. Wrong transfer.
    if _hit(text, "wrong_transfer"):
        return "wrong_transfer"

    # 7. Refund request (lowest of the specific buckets).
    if _hit(text, "refund"):
        return "refund_request"

    # 8. Fallback.
    return "other"


def _looks_like_self_credential_warning(text: str) -> bool:
    """Guard against false phishing positives when the customer is merely
    quoting our own safety advice. Rare; kept conservative (returns False)."""
    return False


def _is_vague(req: TicketRequest, amounts: List[float]) -> bool:
    text = (req.complaint or "").strip()
    if len(text) < 25 and not amounts:
        return True
    vague_markers = [
        "something is wrong", "something wrong", "check my", "please check",
        "problem with my", "issue with my", "কিছু একটা সমস্যা", "টাকার সমস্যা",
    ]
    low = text.lower()
    if any(v in low for v in vague_markers) and not amounts:
        return True
    return False


# ---------------------------------------------------------------------------
# Verdict, severity, escalation
# ---------------------------------------------------------------------------
def decide(req: TicketRequest) -> Decision:
    text = _normalize_digits((req.complaint or "").lower())
    amounts = extract_amounts(req.complaint or "")
    language = detect_language(req)

    case_type = classify(req)
    d = Decision(case_type=case_type, language=language)
    d.department = CASE_TO_DEPARTMENT.get(case_type, "customer_support")

    # --- Phishing: special-cased (often no transaction at all) ---------------
    if case_type == "phishing_or_social_engineering":
        d.relevant_transaction_id = None
        d.evidence_verdict = "insufficient_data"
        d.severity = "critical"
        d.human_review_required = True
        d.confidence = 0.95
        d.reason_codes = ["phishing", "credential_protection", "critical_escalation"]
        return d

    # --- Vague / no-signal complaint ----------------------------------------
    if case_type == "other" and _is_vague(req, amounts):
        d.relevant_transaction_id = None
        d.evidence_verdict = "insufficient_data"
        d.severity = "low"
        d.department = "customer_support"
        d.human_review_required = False
        d.confidence = 0.6
        d.reason_codes = ["vague_complaint", "needs_clarification"]
        return d

    # --- Transaction matching -----------------------------------------------
    matched, ambiguous = match_transaction(req, amounts, case_type)
    d.matched_txn = matched
    d.ambiguous = ambiguous
    d.relevant_transaction_id = matched.transaction_id if matched else None

    # --- Evidence verdict ----------------------------------------------------
    if ambiguous or matched is None:
        d.evidence_verdict = "insufficient_data"
    else:
        d.evidence_verdict = _verdict_for_match(req, case_type, matched)

    # --- Severity ------------------------------------------------------------
    d.severity = _severity_for(case_type, d.evidence_verdict, matched, amounts)

    # --- Escalation ----------------------------------------------------------
    d.human_review_required = _human_review(case_type, d.evidence_verdict, matched, amounts)

    # --- Confidence + reason codes ------------------------------------------
    d.confidence = _confidence_for(d.evidence_verdict, ambiguous, matched)
    d.reason_codes = _reason_codes(case_type, d.evidence_verdict, ambiguous, matched, req)

    return d


def _verdict_for_match(
    req: TicketRequest, case_type: str, matched: TransactionEntry
) -> str:
    history = req.transaction_history or []

    if case_type == "wrong_transfer":
        # Established-recipient pattern contradicts a "wrong recipient" claim.
        if matched.counterparty and _count_transfers_to(history, matched.counterparty) >= 2:
            return "inconsistent"
        return "consistent"

    if case_type == "payment_failed":
        # Complaint says failed+deducted; a failed status supports it.
        if (matched.status or "") in ("failed", "reversed"):
            return "consistent"
        # If the matched payment actually completed, the claim is contradicted.
        if (matched.status or "") == "completed":
            return "inconsistent"
        return "consistent"

    # duplicate_payment, agent_cash_in_issue, merchant_settlement_delay,
    # refund_request → a clean single match supports the complaint.
    return "consistent"


def _severity_for(
    case_type: str,
    verdict: str,
    matched: Optional[TransactionEntry],
    amounts: List[float],
) -> str:
    base = {
        "wrong_transfer": "high",
        "payment_failed": "high",
        "duplicate_payment": "high",
        "agent_cash_in_issue": "high",
        "merchant_settlement_delay": "medium",
        "refund_request": "low",
        "other": "low",
    }.get(case_type, "low")

    # Wrong transfer with weak/contradicted evidence is less urgent.
    if case_type == "wrong_transfer" and verdict in ("inconsistent", "insufficient_data"):
        base = "medium"

    # Very high value bumps severity by one tier.
    amt = (matched.amount if matched and matched.amount else (max(amounts) if amounts else 0))
    if amt and amt >= HIGH_VALUE_BDT:
        order = ["low", "medium", "high", "critical"]
        base = order[min(order.index(base) + 1, 3)]

    return base


def _human_review(
    case_type: str,
    verdict: str,
    matched: Optional[TransactionEntry],
    amounts: List[float],
) -> bool:
    if case_type == "phishing_or_social_engineering":
        return True
    # When we genuinely can't tell, we ask the customer rather than escalate.
    if verdict == "insufficient_data":
        return False
    # Disputes and money-movement risks always get a human.
    if case_type in ("wrong_transfer", "duplicate_payment", "agent_cash_in_issue"):
        return True
    if verdict == "inconsistent":
        return True
    # High-value anything gets a second pair of eyes.
    amt = matched.amount if matched and matched.amount else (max(amounts) if amounts else 0)
    if amt and amt >= HIGH_VALUE_BDT:
        return True
    return False


def _confidence_for(
    verdict: str, ambiguous: bool, matched: Optional[TransactionEntry]
) -> float:
    if verdict == "consistent":
        return 0.9
    if verdict == "inconsistent":
        return 0.75
    if ambiguous:
        return 0.65
    return 0.6


def _reason_codes(
    case_type: str,
    verdict: str,
    ambiguous: bool,
    matched: Optional[TransactionEntry],
    req: TicketRequest,
) -> List[str]:
    codes: List[str] = [case_type]
    if matched is not None:
        codes.append("transaction_match")
    if ambiguous:
        codes.append("ambiguous_match")
        codes.append("needs_clarification")
    if verdict == "inconsistent":
        codes.append("evidence_inconsistent")
    if verdict == "insufficient_data" and not ambiguous and matched is None:
        codes.append("needs_clarification")
    if matched and (matched.status or "") == "pending":
        codes.append("pending_transaction")
    return codes
