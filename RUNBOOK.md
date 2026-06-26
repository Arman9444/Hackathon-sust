# RUNBOOK — QueueStorm Investigator

A stranger should be able to bring up the service from scratch using only the
steps below. No secrets are required to run (deterministic rules mode).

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

# Runs fully in deterministic rules mode — no env file needed:
docker run -p 8000:8000 queuestorm-team

# (Optional) enable the Gemini polish layer with your own env file.
# Create one first (e.g. `cp .env.example judging.env` and fill in a key);
# a fresh clone has no .env, so DO NOT pass --env-file without creating it.
docker run -p 8000:8000 --env-file judging.env queuestorm-team
```
- Binds to `0.0.0.0`, reads `PORT` (default 8000).
- Image is CPU-only and well under 500MB; no model weights baked in.
- A `HEALTHCHECK` probes `GET /health` automatically.

## Option C — Hosted PaaS (Render / Railway / Fly / EC2 / Poridhi Lab)
Generic recipe (works anywhere):
- **Build:** `pip install -r requirements.txt`
- **Start:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Expose the port publicly; ensure `/health` and `/analyze-ticket` need no login.

### One-click / config-driven deploy
This repo ships ready-made configs so a judge can deploy without thinking:

- **Render** — `render.yaml` is included. Create a new Blueprint from this repo;
  Render reads the build/start commands, sets `healthCheckPath: /health`, and
  defaults `USE_LLM=false`. Free web service, no secrets required.
- **Railway / Heroku-style** — a `Procfile` is included:
  `web: uvicorn app.main:app --host 0.0.0.0 --port $PORT`. Point the platform at
  the repo and it picks up the web process automatically.
- **Fly.io** — `fly launch` (Python builder) then `fly deploy`; it uses the same
  start command. Make sure the internal port matches `$PORT`.

To enable the optional Gemini polish on any host, add the env vars from the
"Optional LLM polish" section below in the platform dashboard.

## Smoke test the analyzer
```bash
curl -X POST http://localhost:8000/analyze-ticket \
  -H 'Content-Type: application/json' \
  -d '{"ticket_id":"TKT-001","complaint":"I sent 5000 taka to a wrong number around 2pm today.","transaction_history":[{"transaction_id":"TXN-9101","timestamp":"2026-04-14T14:08:22Z","type":"transfer","amount":5000,"counterparty":"+8801719876543","status":"completed"}]}'
```
Expect `case_type=wrong_transfer`, `evidence_verdict=consistent`,
`department=dispute_resolution`, `relevant_transaction_id=TXN-9101`.

## Run the full sample-case test suite
Tests use `pytest`, which is a dev-only dependency (not in `requirements.txt`):
```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

## Optional: enable the LLM polish layer
The rules engine makes ALL scored decisions; the optional layer only rephrases
`agent_summary` / `customer_reply`. Set these env vars (never commit real keys):
```
USE_LLM=true
LLM_PROVIDER=gemini               # default; or anthropic / openai (fallbacks)
LLM_MODEL=gemini-3.5-flash        # auto-falls back to gemini-2.5-flash / -lite on 404
GEMINI_API_KEY=...                # GOOGLE_API_KEY is also accepted
```
Notes:
- The Gemini call is async (non-blocking) and runs with `thinkingLevel=minimal`
  to stay fast and cheap.
- If the requested model 404s, the service automatically tries
  `gemini-2.5-flash`, then `gemini-2.5-flash-lite`.
- If the provider is slow, errors, or returns unsafe text, the service falls
  back to the deterministic templates — `/analyze-ticket` never fails or stalls
  because of the LLM, and both polished fields are re-checked by the safety
  filter before they are returned.

## Troubleshooting
| Symptom | Fix |
|---|---|
| 404 on endpoints | Confirm exact paths `/health`, `/analyze-ticket` and the base URL. |
| Not reachable from outside | Bind `0.0.0.0`, expose the correct `PORT`, open the firewall/security group. |
| 400 on valid-looking body | Ensure `Content-Type: application/json` and that `ticket_id` + `complaint` are present. |
| `docker run --env-file .env` errors | A fresh clone has no `.env`; either omit `--env-file` or create one from `.env.example`. |
| Slow responses | Keep `USE_LLM=false` (default) for sub-second latency. |
| Gemini 404 / model not found | Expected — the service auto-falls back to `gemini-2.5-flash` / `-lite`, then to templates. |
