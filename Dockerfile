FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    JOB_FINDER_HOST=0.0.0.0 \
    JOB_FINDER_ALLOW_REMOTE_BIND=1 \
    JOB_FINDER_PORT=8765 \
    JOB_FINDER_REFRESH_INTERVAL=3600

WORKDIR /app

COPY pyproject.toml README.md start.sh ./
COPY job_finder ./job_finder
COPY samples ./samples
COPY scripts ./scripts
COPY config/preferences.example.json config/settings.example.json ./config/

RUN pip install --no-cache-dir ".[all]" \
    && chmod +x /app/start.sh \
    && useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /app/resumes /app/data /app/reports /app/config /app/storage /app/storage/data /app/storage/reports /app/storage/config \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)"

CMD ["ai-job-finder", "serve"]
