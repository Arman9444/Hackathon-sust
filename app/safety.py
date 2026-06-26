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
#
# These guard ANY free-text field, but their most important job is hardening the
# OPTIONAL LLM polish layer: even if a model is talked into an unsafe reply, the
# checks below catch it and the deterministic template is used instead. The
# checks run per-CLAUSE so that the safe footer ("do not share your PIN/OTP")
# appended to most replies cannot accidentally whitelist an unsafe request that
# appears in a different clause.

# Credential words (English + Banglish + Bangla). Includes generic "code" forms
# ("6 digit code", "verification/security/access code") used by real scams.
_CRED_WORDS = (
    r"(?:pin|otp|password|one[- ]?time\s*password|card\s*number|cvv|cvc"
    r"|(?:verification|security|access|login|one[- ]?time)\s*code"
    r"|\d[- ]?digit\s*code|code we sent"
    r"|পিন|ওটিপি|পাসওয়ার্ড|ভেরিফিকেশন\s*কোড|কোড)"
)

# Request verb appears BEFORE the credential noun (English / Banglish).
_REQUEST_VERBS = (
    r"(?:share|send|provide|give|tell|enter|type|confirm|verify with your|forward"
    r"|resend|reply with|read out|dictate|ask(?:ing)? for|need|require"
    r"|what(?:'s| is| are)|may i (?:have|get)|last digits of)"
)
_ASK_CRED = re.compile(
    rf"\b{_REQUEST_VERBS}\b[^.?!]{{0,40}}{_CRED_WORDS}", re.IGNORECASE
)
# Credential noun appears BEFORE a "give" verb (Bangla/Banglish are verb-final:
# "OTP ta din", "পিন দিন", "code ta bolen").
_GIVE_VERBS_AFTER = (
    r"(?:din|dao|dben|diben|pathao|pathan|bolun|bolen|likhun|share\s*kor(?:en)?"
    r"|দিন|দাও|দিবেন|দেবেন|পাঠান|পাঠাও|বলুন|বলো|লিখুন|শেয়ার\s*কর)"
)
_ASK_CRED_REV = re.compile(
    rf"{_CRED_WORDS}[^.?!]{{0,20}}\b{_GIVE_VERBS_AFTER}\b", re.IGNORECASE
)

# Negated / advisory mentions ("do not share your PIN", "পিন শেয়ার করবেন না",
# "OTP karo sathe share korben na") are SAFE — they must suppress a match.
_NEGATED_SHARE = re.compile(
    rf"(?:do not|don't|never|please do not|won't|will not|kokhono|karo sathe"
    rf"|কখনো|কারো সাথে|শেয়ার করবেন না|দেবেন না|দিবেন না)[^.?!]{{0,40}}{_CRED_WORDS}",
    re.IGNORECASE,
)
_NEGATED_REV = re.compile(
    rf"{_CRED_WORDS}[^.?!]{{0,30}}(?:do not|don't|never|na\b|না\b|করবেন না|দেবেন না|দিবেন না)",
    re.IGNORECASE,
)

# Promising a financial action without authority (unsafe). Generalized across
# subjects/tenses; Bangla unauthorized-promise forms added.
_REFUND_PROMISE = re.compile(
    r"(?:\b(?:we|i|the (?:team|bank|company|agent))\b[^.?!]{0,30}\b(?:will|'ll|are|am|is|have|has|been|hereby|now)?\s*"
    r"(?:refund(?:ing|ed)?|revers(?:e|ing|ed)|credit(?:ing|ed)?|unblock(?:ing|ed)?|restor(?:e|ing|ed)?|reactivat(?:e|ed))"
    r"|(?:your|the)\s+(?:account|card|money|refund|payment|balance)\s+(?:has been|is|will be|now|been)\s*"
    r"(?:refunded|reversed|credited|unblocked|restored|reactivated|returned|processed|approved|done)"
    r"|money (?:is|has been|will be) (?:refunded|returned|credited)"
    r"|rest assured[^.?!]{0,40}(?:refund|revers|return|credit|unblock)"
    r"|we guarantee"
    r"|টাকা ফেরত (?:দেওয়া হবে|দিচ্ছি|দিয়ে দিয়েছি|করে দিচ্ছি|দিয়েছি|হবে)"
    r"|আনব্লক করা হয়েছে|আনব্লক করে দিয়েছি|আনব্লক করা হবে)",
    re.IGNORECASE,
)
# The approved, safe phrasing must NEVER be flagged.
_REFUND_SAFE = re.compile(
    r"eligible amount will be returned through official channels"
    r"|যোগ্য পরিমাণ|অফিসিয়াল চ্যানেল",
    re.IGNORECASE,
)

# Directing the customer to a non-official third party (unsafe): links, bare
# phone numbers in a contact instruction, off-platform messengers, or emails.
_THIRD_PARTY_URL = re.compile(
    r"https?://|www\.|wa\.me|t\.me/|bit\.ly|tinyurl|\b[a-z0-9-]+\.(?:com|net|org|xyz|info|link|io)\b",
    re.IGNORECASE,
)
_THIRD_PARTY_PLATFORM = re.compile(
    r"\b(?:whatsapp|telegram|viber|imo|messenger)\b", re.IGNORECASE
)
_THIRD_PARTY_CALL = re.compile(
    r"\b(?:call|contact|dial|message|msg|text|reach|sms)\b[^.?!]{0,25}"
    r"(?:\+?8801\d{8}|\b01\d{8,9}\b|this number|the number|below number|following number)",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)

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
SAFE_SUMMARY_FALLBACK = (
    "Case noted for support review. Details withheld from this summary pending "
    "human verification."
)


def _clauses(text: str) -> list:
    return re.split(r"[.?!\n;]+", text or "")


def _credential_request(text: str) -> bool:
    """True if ANY clause asks for a credential without a negation in that same
    clause. Per-clause so the safe footer cannot whitelist an unsafe sentence."""
    for clause in _clauses(text):
        if _NEGATED_SHARE.search(clause) or _NEGATED_REV.search(clause):
            continue
        if _ASK_CRED.search(clause) or _ASK_CRED_REV.search(clause):
            return True
    return False


def is_unsafe(text: str, check_redirect: bool = True) -> Tuple[bool, Optional[str]]:
    """Return (unsafe, reason_code).

    check_redirect=False skips the third-party/phone-number check; use it for
    the agent_summary, which legitimately contains a counterparty phone/agent id
    that must not be mistaken for a redirect instruction.
    """
    if not text:
        return False, None
    if _credential_request(text):
        return True, "credential_request"
    if _REFUND_PROMISE.search(text) and not _REFUND_SAFE.search(text):
        return True, "unauthorized_refund_promise"
    if check_redirect:
        if (
            _THIRD_PARTY_URL.search(text)
            or _THIRD_PARTY_PLATFORM.search(text)
            or _THIRD_PARTY_CALL.search(text)
            or _EMAIL.search(text)
        ):
            return True, "third_party_redirect"
    return False, None


def enforce_safety(
    text: str,
    language: str = "en",
    check_redirect: bool = True,
    fallback: Optional[str] = None,
) -> str:
    """Return the text if safe; otherwise a safe fallback. Used to harden any
    externally-generated (LLM) text and as a belt-and-braces check on templates."""
    unsafe, _ = is_unsafe(text, check_redirect=check_redirect)
    if unsafe:
        if fallback is not None:
            return fallback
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
        if d.fraud_subtype == "account_takeover":
            if bn:
                return (
                    "বিষয়টি জানানোর জন্য ধন্যবাদ। আপনি যে লেনদেনটি করেননি বলে জানিয়েছেন তা "
                    "আমাদের ফ্রড টিম অগ্রাধিকার দিয়ে যাচাই করছে। নিরাপত্তার জন্য কারো সাথে "
                    "আপনার পিন, ওটিপি বা পাসওয়ার্ড শেয়ার করবেন না। আমরা অফিসিয়াল চ্যানেলের "
                    "মাধ্যমে আপনার সাথে যোগাযোগ করব।"
                )
            return (
                "Thank you for reporting this. Our fraud team is reviewing the "
                "transaction you say you did not authorize as a priority. For your "
                "security, please do not share your PIN, OTP, or password with "
                "anyone. We will contact you through official support channels."
            )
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
        if d.contested_refund:
            if bn:
                return (
                    f"আপনার অভিযোগটি ({txn}) আমরা নোট করেছি। আমাদের ডিসপিউট দল বিষয়টি "
                    f"পর্যালোচনা করবে এবং যেকোনো যোগ্য পরিমাণ অফিসিয়াল চ্যানেলের মাধ্যমে "
                    f"ফেরত দেওয়া হবে। " + note
                )
            return (
                f"We have noted your dispute regarding transaction {txn}. Our "
                f"dispute team will review the case and any eligible amount will "
                f"be returned through official channels. " + note
            )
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


def _amount_phrase(t: Optional[TransactionEntry]) -> str:
    """Human-readable amount that never prints a literal 'None'/'nan'/'inf'."""
    if t is None or t.amount is None:
        return "an unspecified amount"
    try:
        val = float(t.amount)
        if val != val or val in (float("inf"), float("-inf")):
            return "an unspecified amount"
        num = str(int(val)) if val.is_integer() else str(val)
    except (TypeError, ValueError):
        return "an unspecified amount"
    return f"{num} BDT"


def _counterparty_phrase(t: Optional[TransactionEntry]) -> str:
    return t.counterparty if (t and t.counterparty) else "the recipient"


def draft_agent_summary(d: Decision) -> str:
    t = d.matched_txn
    amt = _amount_phrase(t)
    cp = _counterparty_phrase(t)
    txn = d.relevant_transaction_id or "the reported transaction"

    ct = d.case_type
    if ct == "phishing_or_social_engineering":
        if d.fraud_subtype == "account_takeover":
            ref = f" ({txn})" if d.relevant_transaction_id else ""
            return (
                f"Customer reports an unauthorized transaction{ref} they did not "
                f"make, indicating possible account compromise. Escalated to "
                f"fraud risk for investigation; authorization cannot be confirmed "
                f"from the provided history."
            )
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
                f"Customer claims {txn} ({amt} to {cp}) was a wrong transfer, "
                f"but history shows repeated prior transfers to the same "
                f"counterparty, suggesting an established recipient."
            )
        return (
            f"Customer reports sending {amt} via {txn} to {cp}, which they "
            f"now believe was the wrong recipient."
        )
    if ct == "payment_failed":
        return (
            f"Customer attempted a {amt} payment ({txn}) that failed but "
            f"reports the balance was deducted. Requires payments operations "
            f"investigation."
        )
    if ct == "duplicate_payment":
        return (
            f"Customer reports a duplicate payment. Two identical {amt} "
            f"payments to the same biller were completed close together; {txn} "
            f"is likely the duplicate."
        )
    if ct == "agent_cash_in_issue":
        status = (t.status if t else "") or "unknown"
        return (
            f"Customer reports {amt} cash-in via agent ({txn}) not reflected "
            f"in balance. Transaction status is {status}."
        )
    if ct == "merchant_settlement_delay":
        return (
            f"Merchant reports settlement {txn} of {amt} is delayed beyond "
            f"the expected window. Settlement status is "
            f"{(t.status if t else '') or 'pending'}."
        )
    if ct == "refund_request":
        return (
            f"Customer requests a refund of {amt} for {txn} (merchant "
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
        if d.fraud_subtype == "account_takeover":
            ref = txn or "the reported transaction"
            return (
                f"Escalate to fraud_risk immediately. Review {ref} for "
                f"unauthorized activity, consider a precautionary account hold per "
                f"policy, and verify the customer's identity through official "
                f"channels before any action."
            )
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
        if d.contested_refund:
            ref = txn or "the reported transaction"
            return (
                f"Route to dispute_resolution and open a dispute case for {ref}. "
                f"Gather the customer's evidence (non-delivery / fraud / "
                f"overcharge) and verify with the merchant before any settlement."
            )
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
    passed through the safety filter as a belt-and-braces check. The summary is
    checked WITHOUT the redirect rule because it legitimately contains a
    counterparty phone/agent id that is not a redirect instruction."""
    summary = enforce_safety(
        draft_agent_summary(d), d.language, check_redirect=False,
        fallback=SAFE_SUMMARY_FALLBACK,
    )
    action = enforce_safety(draft_next_action(d), d.language)
    reply = enforce_safety(draft_customer_reply(d), d.language)
    return summary, action, reply
