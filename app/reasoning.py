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
    # Fraud sub-type for the phishing/fraud_risk bucket: "credential_phishing"
    # (someone asked for OTP/PIN) vs "account_takeover" (unauthorized activity).
    fraud_subtype: Optional[str] = None
    # True when a refund_request carries dispute markers (non-delivery, fraud,
    # overcharge) and should be routed to dispute_resolution, not customer_support.
    contested_refund: bool = False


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


# Colloquial / abbreviated magnitude suffixes (English, Banglish, Bangla).
_AMOUNT_MULTIPLIERS = {
    "k": 1_000,
    "hajar": 1_000,
    "hazar": 1_000,
    "haza": 1_000,
    "হাজার": 1_000,
    "lakh": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "lakhs": 100_000,
    "লাখ": 100_000,
    "lk": 100_000,
    "crore": 10_000_000,
    "koti": 10_000_000,
    "কোটি": 10_000_000,
    "cr": 10_000_000,
}


def extract_amounts(text: str) -> List[float]:
    """Pull candidate BDT amounts from complaint text (handles Bangla digits,
    commas, decimals, and colloquial magnitude suffixes like '5k', '5 hajar',
    '5 lakh', '৫ হাজার'). Both the raw and multiplied values are kept as
    candidates so amount-matching can pick whichever aligns with the history."""
    norm = _normalize_digits(text or "")
    norm = norm.replace(",", "")
    low = norm.lower()
    amounts: List[float] = []
    # Number optionally followed by a magnitude unit (Latin or Bangla letters).
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*([a-zঀ-৿]*)", low):
        try:
            val = float(m.group(1))
        except ValueError:
            continue
        # Drop tiny tokens that are almost never amounts (e.g. "2" in "2pm").
        if val < 1:
            continue
        amounts.append(val)
        unit = m.group(2) or ""
        for suffix, mult in _AMOUNT_MULTIPLIERS.items():
            if unit.startswith(suffix):
                amounts.append(val * mult)
                break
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
    # Credential solicitation or impersonation — the genuine phishing signals.
    "phishing_cred": [
        "otp", "pin", "password", "verification code", "security code",
        "one time password", "one-time password", "6 digit code", "6-digit code",
        "six digit code", "card number", "cvv",
        "code chaiche", "code chacche", "otp chacche", "otp cheyeche",
        "otp chai", "pin chacche", "pin chai",
        "ওটিপি", "পিন", "পাসওয়ার্ড", "কোড চেয়েছে", "ভেরিফিকেশন কোড", "কোড চাইছে",
    ],
    "impersonation": [
        "claiming to be", "claim to be", "from bkash", "calling from",
        "called me saying", "pretending to be", "says he is from",
        "said they are from", "posing as", "impersonat",
        "bkash theke", "bkash er lok", "bkash bole", "nijeke",
        "নিজেকে", "প্রতিনিধি দাবি", "বিকাশ থেকে", "ফোন করে বলছে",
    ],
    # Bare scam words — only meaningful WITH a contact context (see _is_phishing).
    "scam_word": [
        "scam", "fraud", "phishing", "suspicious call", "fake call",
        "প্রতারণা", "প্রতারক", "ভুয়া", "সন্দেহজনক",
    ],
    "contact_ctx": [
        "call", "called", "calling", "sms", "text message", "message", "msg",
        "number", "link", "someone", "unknown", "stranger", "call kore",
        "ফোন", "কল", "এসএমএস", "লিংক", "কেউ",
    ],
    # Unauthorized / account-takeover — a fraud category routed to fraud_risk.
    "account_takeover": [
        "did not make", "didn't make", "did not do", "didnt make",
        "not authorized", "unauthorized", "i never made", "never authorized",
        "someone accessed", "someone used my", "account hacked", "hacked",
        "account compromised", "without my permission", "without permission",
        "i did not authorize", "stolen money", "money stolen",
        "ami kori nai", "ami transaction kori nai", "ami pathai nai",
        "amar account hack", "ami kori ni", "ami korini",
        "আমি করিনি", "আমি করি নাই", "আমি লেনদেন করিনি", "অ্যাকাউন্ট হ্যাক",
        "অনুমতি ছাড়া", "আমার অনুমতি ছাড়া",
    ],
    "duplicate": [
        # Duplicate-SPECIFIC phrasing only (bare "twice" was over-triggering).
        "deducted twice", "charged twice", "twice deducted", "double charge",
        "double charged", "double payment", "duplicate", "two payments",
        "paid twice", "charged two times", "two times charged", "again deducted",
        "dui bar", "duibar", "dubar", "dui baar",
        "দুইবার কাটা", "দুবার কাটা", "দুইবার টাকা", "ডাবল চার্জ", "ডুপ্লিকেট",
    ],
    "payment_failed": [
        "failed", "fail", "unsuccessful", "but deducted", "balance was deducted",
        "money deducted", "deducted but", "showed failed", "transaction failed",
        "recharge", "bill payment failed", "payment failed",
        "kintu taka kete", "taka kete niyeche", "taka kete nieche",
        "kete niyeche", "kete nieche", "balance kete", "fail hoyeche",
        "ব্যর্থ", "ফেইল", "কাটা হয়েছে কিন্তু", "টাকা কেটে", "কেটে নিয়েছে",
    ],
    "agent_cash_in": [
        "cash in", "cash-in", "cashin", "agent", "deposit", "deposited",
        "not reflected", "did not get", "balance not", "not received in balance",
        "cash in korechi", "agent ke", "agent er kache", "jma", "jama",
        "balance e ase nai", "balance e asheni", "balance e dhukeni",
        "ক্যাশ ইন", "এজেন্ট", "জমা", "ব্যালেন্সে আসেনি", "ব্যালেন্সে টাকা আসেনি",
    ],
    "settlement": [
        "settlement", "settle", "settled", "merchant", "sales", "payout",
        "not been settled", "settlement delay", "settle hoyni", "bikri",
        "সেটেলমেন্ট", "নিষ্পত্তি", "মার্চেন্ট", "বিক্রি", "সেল",
    ],
    "cash_out": [
        "cash out", "cash-out", "cashout", "withdraw", "withdrawal",
        "cash out korte", "tola", "uttolon",
        "ক্যাশ আউট", "উত্তোলন", "টাকা তুলতে",
    ],
    "wrong_transfer": [
        "wrong number", "wrong person", "wrong recipient", "wrong account",
        "sent to wrong", "by mistake", "mistakenly sent", "typed it wrong",
        "didn't get it", "did not get it", "didn't receive", "did not receive",
        "wrong num", "vul number", "vul nombor", "bhul number", "bul number",
        "vul manush", "bhul manush", "vul kore", "bhul kore", "vule pathai",
        "vul e pathai", "vromosh", "vul houaye",
        "ভুল নম্বর", "ভুল ব্যক্তি", "ভুল করে", "ভুলে পাঠিয়েছি", "পায়নি",
    ],
    "refund": [
        "refund", "money back", "return my money", "changed my mind",
        "don't want", "do not want", "cancel",
        "ferot", "taka ferot", "ferot chai", "refund chai", "money ferot",
        "রিফান্ড", "ফেরত", "টাকা ফেরত", "মত পরিবর্তন",
    ],
    # Markers that make a refund a CONTESTED dispute (route to dispute_resolution).
    "refund_dispute": [
        "never received", "not received", "never got", "not delivered",
        "did not deliver", "didn't deliver", "not as described", "wrong item",
        "defective", "overcharged", "double charged", "disputed", "dispute",
        "chargeback", "scam", "fraud", "fake product", "cheated",
        "product never", "item never", "delivery pai ni", "ponno pai ni",
        "পণ্য পাইনি", "ডেলিভারি পাইনি", "পাইনি", "প্রতারণা",
    ],
    # Merchant-purchase context — helps disambiguate refund/dispute vs transfer.
    "purchase_ctx": [
        "merchant", "product", "order", "seller", "item", "shop", "store",
        "purchase", "bought", "ponno", "dokan", "order korechi",
        "পণ্য", "অর্ডার", "দোকান", "মার্চেন্ট",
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

    # An explicitly cited transaction id is unambiguous and wins outright.
    explicit = _match_by_explicit_id(req, history)
    if explicit is not None:
        return explicit, False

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
    """Find two payments with identical amount + counterparty and return the
    LATER one (the suspected duplicate). O(n) single pass keyed by
    (amount, counterparty) — safe for large transaction histories under the
    p95 latency target."""
    seen: dict = {}
    for t in pool:
        if (t.type or "") != "payment" or t.amount is None:
            continue
        key = (t.amount, t.counterparty)
        prev = seen.get(key)
        if prev is not None:
            ta, tb = _parse_ts(prev.timestamp), _parse_ts(t.timestamp)
            if ta and tb:
                return t if tb >= ta else prev
            return t
        seen[key] = t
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
def _is_account_takeover(text: str) -> bool:
    """Unauthorized-activity / account-compromise report ('I didn't make this
    transaction', 'someone accessed my account', 'hacked')."""
    return _hit(text, "account_takeover")


def _is_phishing(text: str) -> bool:
    """Genuine phishing / social engineering: a credential solicitation or an
    impersonation, OR a bare scam word in an unsolicited-contact context. The
    bare words 'fraud'/'scam' alone no longer force this bucket."""
    if _hit(text, "phishing_cred") or _hit(text, "impersonation"):
        return True
    if _hit(text, "scam_word") and _hit(text, "contact_ctx"):
        return True
    return False


def _match_by_explicit_id(
    req: TicketRequest, history: List[TransactionEntry]
) -> Optional[TransactionEntry]:
    """If the complaint explicitly cites a transaction_id present in the
    history, that transaction is unambiguously the relevant one."""
    low = (req.complaint or "").lower()
    for t in history:
        tid = (t.transaction_id or "").strip().lower()
        if tid and tid in low:
            return t
    return None


def classify(req: TicketRequest, has_dup_pair: Optional[bool] = None) -> str:
    """Pick case_type from complaint text + transaction signals.

    Order matters: safety (fraud) first, then the more specific/structural
    cases, then the generic ones, then 'other'."""
    text = _normalize_digits((req.complaint or "").lower())
    history = req.transaction_history or []
    if has_dup_pair is None:
        has_dup_pair = _find_duplicate_pair(history, history) is not None

    # 1. Account takeover / unauthorized activity — fraud, routed to fraud_risk.
    if _is_account_takeover(text):
        return "phishing_or_social_engineering"

    # 2. Phishing / social engineering — credentials or impersonation only.
    if _is_phishing(text):
        return "phishing_or_social_engineering"

    # 3. Duplicate payment — explicit duplicate phrasing OR a structural pair.
    #    A clear wrong-transfer complaint with no structural pair is NOT a
    #    duplicate (the bare word 'twice' used to over-trigger this bucket).
    if _hit(text, "duplicate") or has_dup_pair:
        if has_dup_pair or not _hit(text, "wrong_transfer"):
            return "duplicate_payment"

    # 4. Failed payment / failed cash-out with a deduction claim. Driven by the
    #    complaint text (a failed transaction may merely be background noise in
    #    the history — e.g. a retried transfer — so we do not classify on status
    #    alone).
    if _hit(text, "payment_failed"):
        return "payment_failed"

    # 5. Agent cash-in issue.
    if _hit(text, "agent_cash_in") and (
        "cash" in text or "agent" in text or "এজেন্ট" in req.complaint or "ক্যাশ" in req.complaint
    ):
        return "agent_cash_in_issue"

    # 6. Merchant settlement delay (merchant context strengthens it).
    if _hit(text, "settlement") or any((t.type or "") == "settlement" for t in history):
        if (req.user_type or "") == "merchant" or "settle" in text or any(
            (t.type or "") == "settlement" for t in history
        ):
            return "merchant_settlement_delay"

    # 7. Refund/dispute on a merchant purchase beats the generic wrong-transfer
    #    'didn't receive' signal: the money reached the merchant; the goods did
    #    not. Routing/severity for contested vs change-of-mind is set in decide().
    if _hit(text, "refund") and (_hit(text, "purchase_ctx") or _hit(text, "refund_dispute")):
        return "refund_request"

    # 8. Wrong transfer.
    if _hit(text, "wrong_transfer"):
        return "wrong_transfer"

    # 9. Refund request (change-of-mind and the rest).
    if _hit(text, "refund"):
        return "refund_request"

    # 10. Fallback.
    return "other"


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
    history = req.transaction_history or []
    has_dup_pair = _find_duplicate_pair(history, history) is not None
    explicit = _match_by_explicit_id(req, history)

    case_type = classify(req, has_dup_pair=has_dup_pair)
    d = Decision(case_type=case_type, language=language)
    d.department = CASE_TO_DEPARTMENT.get(case_type, "customer_support")

    # --- Fraud bucket: credential phishing OR account takeover ---------------
    if case_type == "phishing_or_social_engineering":
        d.department = "fraud_risk"
        if _is_account_takeover(text):
            d.fraud_subtype = "account_takeover"
            # Tie to a cited / single / amount-matched txn if one is obvious.
            matched = explicit
            if matched is None and len(history) == 1:
                matched = history[0]
            if matched is None:
                am = [t for t in history if _amount_matches(t, amounts)]
                if len(am) == 1:
                    matched = am[0]
            d.matched_txn = matched
            d.relevant_transaction_id = matched.transaction_id if matched else None
            # We can see the transaction but cannot confirm authorization here.
            d.evidence_verdict = "insufficient_data"
            amt = (matched.amount if matched and matched.amount else (max(amounts) if amounts else 0))
            d.severity = "critical" if (amt and amt >= HIGH_VALUE_BDT) else "high"
            d.human_review_required = True
            d.confidence = 0.85
            d.reason_codes = ["account_takeover", "unauthorized_transaction", "fraud_escalation"]
            return d
        d.fraud_subtype = "credential_phishing"
        d.relevant_transaction_id = None
        d.evidence_verdict = "insufficient_data"
        d.severity = "critical"
        d.human_review_required = True
        d.confidence = 0.95
        d.reason_codes = ["phishing", "credential_protection", "critical_escalation"]
        return d

    # --- Vague / no-signal complaint ----------------------------------------
    if case_type == "other" and _is_vague(req, amounts):
        if explicit is not None:
            # The customer named a specific transaction even if the issue is
            # unclear — get the id right and ask what went wrong.
            d.matched_txn = explicit
            d.relevant_transaction_id = explicit.transaction_id
            d.evidence_verdict = "insufficient_data"
            d.severity = "low"
            d.department = "customer_support"
            d.human_review_required = False
            d.confidence = 0.6
            d.reason_codes = ["transaction_referenced", "needs_clarification"]
            return d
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

    # --- Contested refund: route disputes away from plain customer_support ---
    if case_type == "refund_request" and _hit(text, "refund_dispute"):
        d.contested_refund = True
        d.department = "dispute_resolution"

    # --- Severity ------------------------------------------------------------
    d.severity = _severity_for(case_type, d.evidence_verdict, matched, amounts, d.contested_refund)

    # --- Escalation ----------------------------------------------------------
    d.human_review_required = _human_review(
        case_type, d.evidence_verdict, matched, amounts, d.contested_refund
    )

    # --- Confidence + reason codes ------------------------------------------
    d.confidence = _confidence_for(d.evidence_verdict, ambiguous, matched)
    d.reason_codes = _reason_codes(
        case_type, d.evidence_verdict, ambiguous, matched, req, d.contested_refund
    )

    return d


def _verdict_for_match(
    req: TicketRequest, case_type: str, matched: TransactionEntry
) -> str:
    history = req.transaction_history or []

    if case_type == "wrong_transfer":
        # A failed/reversed transfer means the money never actually left, so a
        # "I sent it to the wrong person" claim is not supported by the data.
        if (matched.status or "") in ("failed", "reversed"):
            return "inconsistent"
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
    contested_refund: bool = False,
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

    # A contested/disputed refund is more urgent than a change-of-mind refund.
    if case_type == "refund_request" and contested_refund:
        base = "medium"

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
    contested_refund: bool = False,
) -> bool:
    if case_type == "phishing_or_social_engineering":
        return True
    # A contested/disputed refund always gets a human, even if evidence is thin.
    if case_type == "refund_request" and contested_refund:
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
    contested_refund: bool = False,
) -> List[str]:
    codes: List[str] = [case_type]
    if matched is not None:
        codes.append("transaction_match")
    if contested_refund:
        codes.append("contested_refund")
        codes.append("dispute")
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
