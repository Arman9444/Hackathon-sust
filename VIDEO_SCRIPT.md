# VIDEO_SCRIPT — QueueStorm Investigator (90-second architecture overview)

A tight narration script for the demo video. Target length ~90 seconds.
Read at a calm pace; on-screen suggestions are in [brackets].

---

**[0:00–0:12] The problem — the complaint storm**
"A marketing campaign just went out, and support is buried. Thousands of
digital-finance complaints flood in at once — wrong transfers, failed payments,
duplicate charges, settlement delays, and phishing scams — in English, Bangla,
and Banglish. Triaging that by hand is slow, and one wrong reply can cost a
customer real money."
[On screen: a queue of tickets piling up.]

**[0:12–0:28] The twist — investigator, not classifier**
"QueueStorm Investigator isn't just a classifier. It reads the complaint AND the
customer's transaction history, then *investigates* what actually happened. It
picks the relevant transaction, and issues an evidence_verdict — consistent,
inconsistent, or insufficient_data. If the complaint says one thing but the data
says another, it says so, instead of guessing."
[On screen: a complaint + a transaction list → one highlighted transaction + a verdict.]

**[0:28–0:52] The engine — rules-first and deterministic**
"Every scored decision — case_type, verdict, routing, severity, and escalation —
is made by a deterministic rules engine. No model is in that path. That makes it
three things at once: safe, fast — sub-second with no API key needed — and
un-jailbreakable, because instructions hidden inside a complaint simply can't
change the logic. It matches amounts written as 5000, '5k', '5 hajar', or Bangla
numerals, detects duplicate pairs, and routes account-takeover straight to the
fraud team."
[On screen: the rules pipeline; a prompt-injection attempt bouncing off.]

**[0:52–1:12] The polish — optional Gemini, behind a safety filter**
"On top of the facts, an optional layer using Google's gemini-3.5-flash polishes
the agent summary and customer reply into natural language. It runs async, with
thinking set to minimal to stay cheap, and it never touches the decisions. Every
word it produces is re-checked by our safety filter — and if the model is slow,
errors, or goes off-script, we fall back to safe templates. It's off by default,
so the service is fully functional with zero keys."
[On screen: USE_LLM=false → templates; USE_LLM=true → Gemini → safety filter.]

**[1:12–1:30] The guarantees — safety first**
"And the safety guarantees are absolute. We never ask for a PIN, OTP, password,
or card number. We never promise a refund or reversal — only that any eligible
amount will be returned through official channels. We only point customers to
official channels, and we always reply in their own language. Evidence-grounded,
rules-first, safety-first. That's QueueStorm Investigator."
[On screen: the three pillars — Evidence · Rules-first · Safety — then the API:
POST /analyze-ticket, GET /health.]
