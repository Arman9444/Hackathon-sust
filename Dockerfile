# QueueStorm Investigator — slim, CPU-only image (well under the 500MB target)
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

WORKDIR /app

# Install ONLY the runtime deps, from the copied requirements.txt, for good
# layer caching. pytest lives in requirements-dev.txt and is intentionally
# NOT installed in the image.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

# Liveness/readiness probe: hit GET /health using the stdlib (no curl needed).
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os,urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8000')+'/health').status==200 else 1)" \
    || exit 1

# Bind to 0.0.0.0 so the judge harness can reach it (Team Manual §8); read PORT.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
