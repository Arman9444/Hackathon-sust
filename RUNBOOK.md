# RUNBOOK — QueueStorm Investigator

A stranger should be able to bring up the service from scratch using only the
steps below. No secrets are required to run (pure rules mode).

## Option A — Run locally (Python 3.11+)
```bash
git clone <this-repo-url>
cd Hackathon-sust
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Verify:
```bash
curl http://localhost:8000/health         # -> {"status":"ok"}
```

## Option B — Docker
```bash
docker build -t queuestorm-team .
docker run -p 8000:8000 queuestorm-team
# (optional LLM polish) docker run -p 8000:8000 --env-file judging.env queuestorm-team
```
- Binds to `0.0.0.0`, reads `PORT` (default 8000).
- Image is CPU-only and < 500MB; no model weights baked in.

## Option C — Hosted PaaS (Render / Railway / Fly / EC2 / Poridhi Lab)
- **Build:** `pip install -r requirements.txt`
- **Start:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Expose the port publicly; ensure `/health` and `/analyze-ticket` need no login.

## Smoke test the analyzer
```bash
curl -X POST http://localhost:8000/analyze-ticket \
  -H 'Content-Type: application/json' \
  -d '{"ticket_id":"TKT-001","complaint":"I sent 5000 taka to a wrong number around 2pm today.","transaction_history":[{"transaction_id":"TXN-9101","timestamp":"2026-04-14T14:08:22Z","type":"transfer","amount":5000,"counterparty":"+8801719876543","status":"completed"}]}'
```
Expect `case_type=wrong_transfer`, `evidence_verdict=consistent`,
`department=dispute_resolution`, `relevant_transaction_id=TXN-9101`.

## Run the full sample-case test suite
```bash
pip install -r requirements.txt
python -m pytest -q
```

## Optional: enable the LLM polish layer
Set these env vars (never commit real keys):
```
USE_LLM=true
LLM_PROVIDER=gemini               # default; or anthropic / openai
LLM_MODEL=gemini-3.5-flash        # use a current Gemini Flash id if needed (e.g. gemini-2.5-flash)
GEMINI_API_KEY=...                # or ANTHROPIC_API_KEY / OPENAI_API_KEY for those providers
```
If the provider is unavailable, the service automatically falls back to the
deterministic templates — `/analyze-ticket` never fails because of the LLM.

## Troubleshooting
| Symptom | Fix |
|---|---|
| 404 on endpoints | Confirm exact paths `/health`, `/analyze-ticket` and the base URL. |
| Not reachable from outside | Bind `0.0.0.0`, expose the correct `PORT`, open the firewall/security group. |
| 400 on valid-looking body | Ensure `Content-Type: application/json` and that `ticket_id` + `complaint` are present. |
| Slow responses | Keep `USE_LLM=false` (default) for sub-second latency. |
