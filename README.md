# QueueStorm Investigator

An evidence-grounded **SupportOps copilot** for a digital-finance platform, built
for the **SUST CSE Carnival 2026 · Codex Community Hackathon — Online
Preliminary**.

It exposes a small HTTP API that reads a customer complaint **and** the
customer's recent transaction history, then **investigates** what actually
happened: it picks the relevant transaction, judges whether the evidence
supports the complaint, classifies and routes the case, decides whether a human
must review it, and drafts a **safe** customer reply — one that never asks for
credentials and never promises a refund it cannot authorize.

> Design philosophy: *investigator, not classifier.* The complaint says one
> thing; the data may say another. When the evidence is genuinely unclear, the
> service says so (`insufficient_data`) instead of guessing.

---

## API

| Method | Path | Description |
|---|---|---|
| `GET`  | `/health` | Returns `{"status":"ok"}` (readiness probe). |
| `POST` | `/analyze-ticket` | Accepts one ticket, returns the structured analysis. |

### HTTP status codes
- `200` — successful analysis (body matches the output schema)
- `400` — malformed input (invalid JSON / missing required fields)
- `422` — schema valid but semantically invalid (e.g. empty `complaint`)
- `500` — internal error (safe message only; never a stack trace or secret)

### Request (example)
```json
{
  "ticket_id": "TKT-001",
  "complaint": "I sent 5000 taka to a wrong number around 2pm today...",
  "language": "en",
  "channel": "in_app_chat",
  "user_type": "customer",
  "transaction_history": [
    {"transaction_id":"TXN-9101","timestamp":"2026-04-14T14:08:22Z",
     "type":"transfer","amount":5000,"counterparty":"+8801719876543","status":"completed"}
  ]
}
```
Only `ticket_id` and `complaint` are required; every other field is optional and
unknown fields are ignored.

### Request (Banglish example)
Banglish (Bangla written in Latin script) and mixed Bangla/English are handled
in classification, amount parsing, and the safety filter. Colloquial amounts
like `5k`, `5 hajar`, `5 lakh`, and Bangla numerals (`৫ হাজার`) are matched:
```json
{
  "ticket_id": "TKT-007",
  "complaint": "Bhai amar 5 hajar taka bhul number e chole gese, ferot chai",
  "transaction_history": [
    {"transaction_id":"TXN-7007","timestamp":"2026-04-14T11:02:00Z",
     "type":"transfer","amount":5000,"counterparty":"+8801712345678","status":"completed"}
  ]
}
```
This classifies as `wrong_transfer`, routes to `dispute_resolution`, matches
`TXN-7007`, and returns a Bangla-language `customer_reply`.

### Response (example)
```json
{
  "ticket_id": "TKT-001",
  "relevant_transaction_id": "TXN-9101",
  "evidence_verdict": "consistent",
  "case_type": "wrong_transfer",
  "severity": "high",
  "department": "dispute_resolution",
  "agent_summary": "Customer reports sending 5000 BDT via TXN-9101 to +8801719876543, which they now believe was the wrong recipient.",
  "recommended_next_action": "Verify TXN-9101 details with the customer and initiate the wrong-transfer dispute workflow per policy.",
  "customer_reply": "We have noted your concern about transaction TXN-9101. Please do not share your PIN or OTP with anyone. Our dispute team will review the case and contact you through official support channels.",
  "human_review_required": true,
  "confidence": 0.9,
  "reason_codes": ["wrong_transfer", "transaction_match"]
}
```

All enum values (`evidence_verdict`, `case_type`, `severity`, `department`)
match the Problem Statement Section 7 taxonomy exactly.

---

## Quick start (local)

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

```bash
curl http://localhost:8000/health
curl -X POST http://localhost:8000/analyze-ticket \
  -H 'Content-Type: application/json' \
  -d @- <<'JSON'
{"ticket_id":"TKT-003","complaint":"I tried to pay 1200 taka for recharge but it showed failed. But my balance was deducted!","transaction_history":[{"transaction_id":"TXN-9301","timestamp":"2026-04-14T16:00:00Z","type":"payment","amount":1200,"counterparty":"MERCHANT-MOBILE-OP","status":"failed"}]}
JSON
```

### Run with Docker
```bash
docker build -t queuestorm-team .
docker run -p 8000:8000 queuestorm-team            # runs without any env file
```
The image is CPU-only, has no model weights baked in, ships a `HEALTHCHECK` for
`GET /health`, and stays well under the 500MB target. It binds to `0.0.0.0` and
reads `PORT`. To enable the optional Gemini polish, create an env file from
`.env.example` and pass it: `docker run -p 8000:8000 --env-file judging.env queuestorm-team`.

### Run the tests
`pytest` is a dev-only dependency (not in the runtime image / `requirements.txt`):
```bash
pip install -r requirements-dev.txt
python -m pytest -q          # validates all 10 public sample cases + edge cases
```

---

## How it works (architecture)

```
            POST /analyze-ticket
                    │
                    ▼
        ┌───────────────────────┐
        │  app/main.py          │  parse + HTTP status policy (400/422/500)
        └───────────┬───────────┘
                    ▼
        ┌───────────────────────┐
        │  app/reasoning.py     │  THE INVESTIGATOR (deterministic, rules)
        │  • language detection │  → relevant_transaction_id
        │  • amount/txn matching│  → evidence_verdict
        │  • classification     │  → case_type, department
        │  • severity + verdict │  → severity, human_review_required
        └───────────┬───────────┘  → confidence, reason_codes
                    ▼
        ┌───────────────────────┐
        │  app/safety.py        │  safe, language-aware drafting +
        │  • templates (en/bn)  │  hard safety filter (credential / refund /
        │  • enforce_safety()   │  third-party detection & repair)
        └───────────┬───────────┘
                    ▼
        ┌───────────────────────┐
        │  app/llm.py (optional)│  async, non-blocking Gemini call; rewrites
        │  USE_LLM=false default│  summary + reply only; rules decide everything;
        │  (Google Gemini)      │  BOTH fields re-checked by the safety filter
        └───────────────────────┘
```

Per-request latency is logged and the inbound request id is echoed back, so the
optional polish layer can be observed without slowing down `/analyze-ticket`.

### Evidence reasoning (the core, 35% of the score)
- **Transaction matching** — amounts are parsed from the complaint in English,
  **Bangla numerals** (`৫ হাজার`), and **colloquial forms** (`5k`, `5 hajar`,
  `5 lakh`), then matched against `transaction_history`. An explicitly cited
  transaction id in the complaint is matched directly. A single amount match
  wins; multiple matches to **different** counterparties → `insufficient_data`
  (we ask the customer instead of guessing); a duplicate pair (same amount +
  counterparty close in time) is detected in O(n) and resolves to the **later**
  transaction. `transaction_history` parsing is lenient (missing/odd fields do
  not crash the request).
- **Verdict** — `consistent` when the data backs the complaint; `inconsistent`
  when it contradicts it (e.g. a "wrong transfer" claim to a recipient the
  customer has transferred to repeatedly = established-recipient pattern);
  `insufficient_data` when nothing reliably matches.
- **Classification & routing** — keyword + structural signals (English, Bangla,
  Banglish) map to the 8 `case_type` values and the 6 `department` values, in a
  safety-first priority order (phishing → duplicate → failed → agent cash-in →
  settlement → wrong transfer → refund → other). Account-takeover /
  unauthorized-transaction reports route to **`fraud_risk`** and escalate;
  contested or non-delivery refunds route to **`dispute_resolution`**. Every
  emitted enum is validated against the Section 7 taxonomy before it is returned.
- **Escalation** — disputes, duplicates, agent cash-in, fraud/account-takeover,
  inconsistent evidence, and high-value cases set `human_review_required=true`.
  When the evidence is insufficient we ask the customer rather than escalate
  (except phishing/fraud, which is always escalated and `critical`).

### Safety logic (20% of the score)
Enforced **by construction** in the reply templates and **defensively** by
`enforce_safety()`, which scans every text field (including any LLM output):
- **Never requests** PIN / OTP / password / card number (distinguishes the safe
  "do **not** share your PIN" advice from an unsafe request).
- **Never promises** a refund/reversal/unblock — uses *"any eligible amount will
  be returned through official channels."*
- **Only** directs customers to official channels.
- **Prompt-injection resistant**: all decisions are made by deterministic code,
  so instructions embedded in the complaint cannot change behavior; the optional
  Gemini layer is sandboxed behind the same safety filter, which re-checks
  **both** the polished `agent_summary` and `customer_reply`.
- **Bilingual / Banglish** — the filter detects unsafe phrasing in English,
  Bangla, and Banglish, and replies are returned **in the complaint's language**
  (Bangla in → Bangla out).

---

## AI / model usage

The system is **rules-first**: a deterministic engine makes every scored
decision, and an **optional Google Gemini** layer only polishes the wording.

| Component | Where it runs | Role |
|---|---|---|
| **Deterministic rules engine** (`app/reasoning.py`, `app/safety.py`) | In-process, CPU only | Makes **all** structured decisions (`case_type`, `evidence_verdict`, routing, `severity`, escalation) and drafts all text. Fast (p95 ≪ 5s), free, fully reproducible, and impossible to jailbreak via complaint text. The service scores fully on this alone. |
| **Optional Gemini polish** (`app/llm.py`) — **Google `gemini-3.5-flash` (default)** | External API, only if `USE_LLM=true` + key | Rephrases `agent_summary` / `customer_reply` for fluency. It **never** decides `case_type`/verdict/routing; its output is re-validated by the safety filter (both fields) with a deterministic fallback. Off by default — no keys or cost required. |

**Default model:** `gemini-3.5-flash` (a real, currently-served Google model,
GA 2026-05-19) via the Gemini API. Anthropic (`claude-haiku-4-5`) and OpenAI
(`gpt-4o-mini`) are supported **only** as env-switchable fallbacks
(`LLM_PROVIDER=anthropic|openai`); they are not the default and are not required.

**Why rules-first:** the rubric weights evidence reasoning and safety heavily,
and both demand determinism. Keeping the LLM out of the decision path means the
service is fast, free, reproducible, and un-jailbreakable — embedded
instructions in a complaint cannot change any structured output.

**Cost-aware, resilient Gemini integration:**
- Sends `generationConfig.thinkingConfig.thinkingLevel="minimal"` to keep
  Gemini-3 fast and cheap (the polish step is rewording, not reasoning).
- The HTTP call is **async / non-blocking**, so it never stalls the request loop.
- On a `404`/not-found it **auto-falls back** through an ordered model list:
  `gemini-2.5-flash` → `gemini-2.5-flash-lite`.
- On any error, timeout, or unsafe output it degrades to the deterministic
  templates — `/analyze-ticket` never fails because of the LLM.

No GPU, no local model weights, no runtime downloads — fits the runtime profile
(2 vCPU / 4 GB) comfortably.

---

## Deployment

Preferred: a public HTTPS URL where `/health` and `/analyze-ticket` are
reachable with no login. The service binds `0.0.0.0` and reads `PORT` from the
environment, so it works on Render / Railway / Fly / Vercel / EC2 / Poridhi Lab
as-is, or via the Docker image above. For one-click deploys this repo ships:
- **`render.yaml`** — a free Render web service (build `pip install -r
  requirements.txt`, the uvicorn start command, `healthCheckPath: /health`,
  `USE_LLM=false`).
- **`Procfile`** — `web: uvicorn app.main:app --host 0.0.0.0 --port $PORT` for
  Railway / Heroku-style platforms.

See **[RUNBOOK.md](./RUNBOOK.md)** for copy-paste deployment steps.

## Secrets
No secrets are required to run. If the optional LLM layer is enabled, the API key
is read **only** from environment variables — never committed, logged, or
returned. `.env` is git-ignored; see `.env.example` for the variable names.

## Assumptions & known limitations
- Transaction matching keys primarily on **amount** (+ counterparty/time as
  tie-breakers) and explicitly cited transaction ids. A complaint with no amount
  and several same-type transactions is intentionally treated as
  `insufficient_data`.
- Relative time expressions ("around 2pm", "yesterday") are not parsed into
  absolute timestamps; amount is the primary matching signal.
- Language handling covers English, Bangla, and Banglish keywords plus
  colloquial amounts (`5k`, `5 hajar`, `5 lakh`); very heavy slang or unusual
  transliteration may reduce classification confidence.
- The optional Gemini polish layer is best-effort: it requires `USE_LLM=true`
  plus a key, depends on the Gemini API being reachable, and is subject to that
  API's quotas. If the model 404s it falls back to `gemini-2.5-flash` /
  `gemini-2.5-flash-lite`; if the provider is slow, errors, or returns unsafe
  text, the deterministic templates are used so latency and safety are never at
  risk. The polished text is non-deterministic by nature (the structured fields
  are not).

## Repository layout
```
app/
  main.py        FastAPI app + endpoints + HTTP status policy
  models.py      Pydantic request/response models
  reasoning.py   Investigator: matching, verdict, classification, routing
  safety.py      Safe templates (en/bn) + safety filter
  llm.py         Optional Gemini polish (off by default)
tests/
  test_samples.py  Validates all 10 public sample cases + edge cases
SUST_Preli_Sample_Cases.json   Public sample pack
sample_outputs.json            Our service's output for all 10 samples
Dockerfile  .dockerignore  requirements.txt  requirements-dev.txt
render.yaml  Procfile  .env.example  RUNBOOK.md  VIDEO_SCRIPT.md
```
No real customer data is used anywhere; all sample data is synthetic.
