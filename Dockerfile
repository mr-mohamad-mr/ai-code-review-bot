FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 REVIEWBOT_DB=/data/reviewbot.db
WORKDIR /app
COPY pyproject.toml README.md ./
COPY reviewbot ./reviewbot
RUN pip install --no-cache-dir . \
 && useradd --create-home --uid 10001 bot \
 && mkdir /data && chown bot /data
USER bot
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)" || exit 1
CMD ["python", "-m", "reviewbot", "serve", "--host", "0.0.0.0", "--port", "8000"]
