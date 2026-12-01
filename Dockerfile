FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHOWWISE_TIMEZONE=Australia/Sydney \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# A font for PDFs that can print accented and non-Latin names, and timezone data so the
# venue clock is right (SHOWWISE_TIMEZONE, default Australia/Sydney; see venue_time.py)
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core tzdata \
    && apt-get clean && find /var/lib/apt/lists -type f -delete

COPY requirements.txt ./
RUN python -m pip install --upgrade pip \
    && pip install -r requirements.txt

COPY . .

ENV PORT=5002
EXPOSE 5002

# Upgrade the database schema once (fails the start if it can't), then serve.
CMD ["sh", "-c", "python -m schema_migrations && exec gunicorn --bind 0.0.0.0:${PORT:-5002} --workers 2 --timeout 120 'app:create_app()'"]
