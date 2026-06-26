# QueueStorm Investigator — slim, CPU-only image (well under the 500MB target)
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

WORKDIR /app

# Install deps first for better layer caching (drop pytest from the image)
COPY requirements.txt .
RUN pip install --no-cache-dir \
        fastapi==0.111.0 "uvicorn[standard]==0.30.1" pydantic==2.7.4 httpx==0.27.0

COPY app ./app

EXPOSE 8000

# Bind to 0.0.0.0 so the judge harness can reach it (Team Manual §8)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
