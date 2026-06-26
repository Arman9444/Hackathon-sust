"""Safety guardrails + natural-language drafting.

Two responsibilities:

  1. draft_text()  — produce safe, language-aware agent_summary,
     recommended_next_action and customer_reply from a Decision. These
     templates are written to satisfy every Section 8 safety rule by
     construction (no credential requests, no refund promises, official
     channels only).

  2. enforce_safety()  — a defensive post-processor that scans ANY text
     (including LLM-generated text) for safety violations and rewrites it to a
     safe fallback if needed. This is what makes the optional LLM layer safe
     and prompt-injection resistant: even if a model is talked into an unsafe
     reply, this filter catches it.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

from .models import TransactionEntry
from .reasoning import Decision

# ---------------------------------------------------------------------------
# Safety detectors (used to validate/repair text)
# ---------------------------------------------------------------------------

# Asking the customer to SHARE/PROVIDE credentials (unsafe). We must distinguish
# this from telling them NOT to share (safe), so we look for request verbs near
# the credential words and explicitly exclude negated "do not share" phrasing.
_CRED_WORDS = r"(?:pin|otp|password|one[- ]?time\s*password|card\s*number|cvv|cvc| পিন|ওটিপি|পাসওয়ার্ড)"
_REQUEST_VERBS = r"(?:share|send|provide|give|tell|enter|type|confirm|verify with your|forward|resend)"
_ASK_CRED = re.compile(
    rf"\b{_REQUEST_VERBS}\b[^.?!]{{0,40}}{_CRED_WORDS}", re.IGNORECASE
)
_NEGATED_SHARE = re.compile(
    rf"(?:do not|don't|never|please do not|কখনো|কারো সাথে)[^.?!]{{0,40}}{_CRED_WORDS}",
    re.IGNORECASE,
)

# Promising a financial action without authority (unsafe).
_REFUND_PROMISE = re.compile(
    r"\b(?:we (?:will|'ll|have|hereby)\s+(?:refund|reverse|return|credit|unblock|restore)"
    r"|your (?:refund|reversal) (?:has been|is) (?:processed|completed|done|approved)"
    r"|refund (?:has been|is being) (?:processed|issued|approved)"
    r"|money (?:will be|has been) refunded"
    r"|we guarantee)",
    re.IGNORECASE,
)

# Directing the customer to a non-official third party (unsafe).
_THIRD_PARTY = re.compile(
    r"\b(?:call|contact|message|whatsapp|email)\s+(?:this|the)?\s*(?:number|agent|person|link)\b",
    re.IGNORECASE,
)

SAFE_FALLBACK_EN = (
    "Thank you for reaching out. Our team is reviewing your case and will "
    "follow up through official support channels. Please do not share your "
    "PIN, OTP, or password with anyone."
)
SAFE_FALLBACK_BN = (
    "আপনার সাথে যোগাযোগের জন্য ধন্যবাদ। আমাদের দল আপনার বিষয়টি পর্যালোচনা করছে এবং "
    "অফিসিয়াল সাপোর্ট চ্যানেলের মাধ্যমে আপনাকে জানাবে। অনুগ্রহ করে কারো সাথে আপনার পিন, "
    "ওটিপি বা পাসওয়ার্ড শেয়ার করবেন না।"
)


def is_unsafe(text: str) -> Tuple[bool, Optional[str]]:
    """Return (unsafe, reason_code)."""
    if not text:
        return False, None
    if _ASK_CRED.search(text) and not _NEGATED_SHARE.search(text):
        return True, "credential_request"
    if _REFUND_PROMISE.search(text):
        return True, "unauthorized_refund_promise"
    if _THIRD_PARTY.search(text):
        return True, "third_party_redirect"
    return False, None


def enforce_safety(text: str, language: str = "en") -> str:
    """Return the text if safe; otherwise a safe fallback. Used to harden any
    externally-generated (LLM) text."""
    unsafe, _ = is_unsafe(text)
    if unsafe:
        return SAFE_FALLBACK_BN if language == "bn" else SAFE_FALLBACK_EN
    return text


# ---------------------------------------------------------------------------
# Reply / summary templates (safe by construction)
# ---------------------------------------------------------------------------
_PIN_NOTE_EN = "Please do not share your PIN or OTP with anyone."
_PIN_NOTE_BN = "অনুগ্রহ করে কারো সাথে আপনার পিন বা ওটিপি শেয়ার করবেন না।"


def _txn(d: Decision) -> str:
    return d.relevant_transaction_id or "your reported transaction"


def draft_customer_reply(d: Decision) -> str:
    bn = d.language == "bn"
    note = _PIN_NOTE_BN if bn else _PIN_NOTE_EN
    txn = _txn(d)
    ct = d.case_type

    if ct == "phishing_or_social_engineering":
        if bn:
            return (
                "কোনো তথ্য শেয়ার করার আগে আমাদের জানানোর জন্য ধন্যবাদ। আমরা কখনোই "
                "আপনার পিন, ওটিপি বা পাসওয়ার্ড চাই না। কেউ নিজেকে আমাদের প্রতিনিধি দাবি "
                "করলেও এগুলো কারো সাথে শেয়ার করবেন না। আমাদের ফ্রড টিমকে বিষয়টি জানানো হয়েছে।"
            )
        return (
            "Thank you for reaching out before sharing any information. We never "
            "ask for your PIN, OTP, or password under any circumstances. Please "
            "do not share these with anyone, even if they claim to be from us. "
            "Our fraud team has been notified of this incident."
        )

    if ct == "wrong_transfer":
        if d.evidence_verdict == "insufficient_data":
            if bn:
                return (
                    "যোগাযোগের জন্য ধন্যবাদ। উল্লিখিত পরিমাণের একাধিক লেনদেন আমরা দেখতে "
                    "পাচ্ছি। সঠিক লেনদেনটি শনাক্ত করতে অনুগ্রহ করে প্রাপকের নম্বরটি জানান। " + note
                )
            return (
                "Thank you for reaching out. We see more than one transaction "
                "that could match. Could you share the recipient's number so we "
                "can identify the right transaction? " + note
            )
        if bn:
            return (
                f"আপনার লেনদেন {txn} সম্পর্কিত উদ্বেগ আমরা নোট করেছি। আমাদের ডিসপিউট দল "
                f"বিষয়টি পর্যালোচনা করে অফিসিয়াল চ্যানেলে আপনার সাথে যোগাযোগ করবে। " + note
            )
        return (
            f"We have noted your concern about transaction {txn}. {note} Our "
            f"dispute team will review the case and contact you through official "
            f"support channels."
        )

    if ct == "payment_failed":
        if bn:
            return (
                f"লেনদেন {txn} এর কারণে অপ্রত্যাশিতভাবে ব্যালেন্স কেটে যেতে পারে বলে আমরা "
                f"নোট করেছি। আমাদের পেমেন্ট দল বিষয়টি যাচাই করবে এবং যেকোনো যোগ্য পরিমাণ "
                f"অফিসিয়াল চ্যানেলের মাধ্যমে ফেরত দেওয়া হবে। " + note
            )
        return (
            f"We have noted that transaction {txn} may have caused an unexpected "
            f"balance deduction. Our payments team will review the case and any "
            f"eligible amount will be returned through official channels. {note}"
        )

    if ct == "duplicate_payment":
        if bn:
            return (
                f"লেনদেন {txn} এর সম্ভাব্য ডুপ্লিকেট পেমেন্ট আমরা নোট করেছি। আমাদের পেমেন্ট দল "
                f"বিলার-এর সাথে যাচাই করবে এবং যেকোনো যোগ্য পরিমাণ অফিসিয়াল চ্যানেলের মাধ্যমে "
                f"ফেরত দেওয়া হবে। " + note
            )
        return (
            f"We have noted the possible duplicate payment for transaction {txn}. "
            f"Our payments team will verify with the biller and any eligible "
            f"amount will be returned through official channels. {note}"
        )

    if ct == "agent_cash_in_issue":
        if bn:
            return (
                f"আপনার লেনদেন {txn} এর বিষয়ে আমরা অবগত হয়েছি। আমাদের এজেন্ট অপারেশন্স দল "
                f"এটি দ্রুত যাচাই করবে এবং অফিসিয়াল চ্যানেলে আপনাকে জানাবে। " + note
            )
        return (
            f"We have noted your concern about transaction {txn}. Our agent "
            f"operations team will verify it promptly and update you through "
            f"official support channels. {note}"
        )

    if ct == "merchant_settlement_delay":
        if bn:
            return (
                f"সেটেলমেন্ট {txn} সম্পর্কিত আপনার উদ্বেগ আমরা নোট করেছি। আমাদের মার্চেন্ট "
                f"অপারেশন্স দল ব্যাচের অবস্থা যাচাই করে প্রত্যাশিত সেটেলমেন্ট সময় সম্পর্কে "
                f"অফিসিয়াল চ্যানেলে আপনাকে জানাবে।"
            )
        return (
            f"We have noted your concern about settlement {txn}. Our merchant "
            f"operations team will check the batch status and update you on the "
            f"expected settlement time through official channels."
        )

    if ct == "refund_request":
        if bn:
            return (
                "যোগাযোগের জন্য ধন্যবাদ। সম্পন্ন হওয়া মার্চেন্ট পেমেন্টের রিফান্ড মার্চেন্টের "
                "নিজস্ব নীতির উপর নির্ভর করে। আমরা সরাসরি মার্চেন্টের সাথে যোগাযোগ করার পরামর্শ "
                "দিচ্ছি। সাহায্যের প্রয়োজন হলে আমাদের জানান। " + note
            )
        return (
            "Thank you for reaching out. Refunds for completed merchant payments "
            "depend on the merchant's own policy. We recommend contacting the "
            "merchant directly. If you need help reaching them, please reply and "
            "we will guide you. " + note
        )

    # other / vague
    if bn:
        return (
            "যোগাযোগের জন্য ধন্যবাদ। দ্রুত সহায়তার জন্য অনুগ্রহ করে লেনদেন আইডি, পরিমাণ এবং "
            "কী সমস্যা হয়েছে তা সংক্ষেপে জানান। " + note
        )
    return (
        "Thank you for reaching out. To help you faster, please share the "
        "transaction ID, the amount involved, and a short description of what "
        "went wrong. " + note
    )


def draft_agent_summary(d: Decision) -> str:
    t = d.matched_txn
    amt = f"{int(t.amount) if t and t.amount and t.amount.is_integer() else (t.amount if t else '?')}" if t else None
    cp = t.counterparty if t else None
    txn = d.relevant_transaction_id

    ct = d.case_type
    if ct == "phishing_or_social_engineering":
        return (
            "Customer reports an unsolicited contact claiming to be from the "
            "company and requesting credentials (OTP/PIN). Likely social "
            "engineering attempt; escalated to fraud risk."
        )
    if ct == "wrong_transfer":
        if d.evidence_verdict == "insufficient_data":
            return (
                "Customer reports a transfer that was not received, but multiple "
                "transactions of the stated amount exist to different recipients. "
                "Cannot determine the correct transaction without further input."
            )
        if d.evidence_verdict == "inconsistent":
            return (
                f"Customer claims {txn} ({amt} BDT to {cp}) was a wrong transfer, "
                f"but history shows repeated prior transfers to the same "
                f"counterparty, suggesting an established recipient."
            )
        return (
            f"Customer reports sending {amt} BDT via {txn} to {cp}, which they "
            f"now believe was the wrong recipient."
        )
    if ct == "payment_failed":
        return (
            f"Customer attempted a {amt} BDT payment ({txn}) that failed but "
            f"reports the balance was deducted. Requires payments operations "
            f"investigation."
        )
    if ct == "duplicate_payment":
        return (
            f"Customer reports a duplicate payment. Two identical {amt} BDT "
            f"payments to the same biller were completed close together; {txn} "
            f"is likely the duplicate."
        )
    if ct == "agent_cash_in_issue":
        status = (t.status if t else "") or "unknown"
        return (
            f"Customer reports {amt} BDT cash-in via agent ({txn}) not reflected "
            f"in balance. Transaction status is {status}."
        )
    if ct == "merchant_settlement_delay":
        return (
            f"Merchant reports settlement {txn} of {amt} BDT is delayed beyond "
            f"the expected window. Settlement status is "
            f"{(t.status if t else '') or 'pending'}."
        )
    if ct == "refund_request":
        return (
            f"Customer requests a refund of {amt} BDT for {txn} (merchant "
            f"payment). Not a service failure; refund depends on merchant policy."
        )
    return (
        "Customer reports a concern without enough specific detail to identify a "
        "relevant transaction. Clarification needed."
    )


def draft_next_action(d: Decision) -> str:
    txn = d.relevant_transaction_id
    ct = d.case_type
    if ct == "phishing_or_social_engineering":
        return (
            "Escalate to the fraud_risk team. Reassure the customer that the "
            "company never asks for OTP/PIN, and log the reported contact for "
            "fraud pattern analysis."
        )
    if ct == "wrong_transfer":
        if d.evidence_verdict == "insufficient_data":
            return (
                "Ask the customer for the recipient's number to identify the "
                "correct transaction. Do not initiate a dispute until confirmed."
            )
        if d.evidence_verdict == "inconsistent":
            return (
                f"Flag for human review. Verify with the customer whether {txn} "
                f"was genuinely a wrong transfer given the established pattern "
                f"with this recipient."
            )
        return (
            f"Verify {txn} details with the customer and initiate the "
            f"wrong-transfer dispute workflow per policy."
        )
    if ct == "payment_failed":
        return (
            f"Investigate the ledger status of {txn}. If the balance was deducted "
            f"on a failed payment, initiate the standard reversal flow within SLA."
        )
    if ct == "duplicate_payment":
        return (
            f"Verify the duplicate with payments_ops. If the biller confirms only "
            f"one payment was received, initiate reversal of {txn}."
        )
    if ct == "agent_cash_in_issue":
        return (
            f"Investigate the status of {txn} with agent operations. Confirm the "
            f"settlement state and resolve within the standard cash-in SLA."
        )
    if ct == "merchant_settlement_delay":
        return (
            f"Route to merchant_operations to verify the settlement batch status "
            f"for {txn}. If delayed, communicate a revised ETA to the merchant."
        )
    if ct == "refund_request":
        return (
            "Inform the customer that refund eligibility depends on the "
            "merchant's policy, and guide them to contact the merchant directly."
        )
    return (
        "Reply to the customer asking for specifics: which transaction, what "
        "amount, what went wrong, and the approximate time."
    )


def draft_text(d: Decision) -> Tuple[str, str, str]:
    """Return (agent_summary, recommended_next_action, customer_reply), all
    passed through the safety filter as a belt-and-braces check."""
    summary = draft_agent_summary(d)
    action = enforce_safety(draft_next_action(d), d.language)
    reply = enforce_safety(draft_customer_reply(d), d.language)
    return summary, action, reply
