# syntax=docker/dockerfile:1
#
#   docker build --target web  -t snow-web .     the hosted site's web tier: serves, never fetches (SNOW_ROLE=web)
#   docker build --target full -t snow .         the whole app, for running it yourself (see docker-compose.yml)
#
# Neither image contains any data: no archive, no radar frames, no .env (see .dockerignore).

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN useradd --create-home --uid 10001 snow


# ---- web: the small image (no GRIB / ecCodes stack: radar, HRRR and pattern are built by the ingest job) ----
FROM base AS web
COPY requirements-web.txt ./
RUN pip install -r requirements-web.txt
COPY app ./app
COPY static ./static
ENV SNOW_ROLE=web \
    PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8080'), timeout=4)"
# A volume mounted at SNOW_CACHE_DIR (the Fly disk that keeps the payload cache) is created owned by root, so the container starts as
# root only to hand that one folder to the app's user, then drops to it: the server itself never runs as root.
CMD ["sh", "-c", "if [ -n \"$SNOW_CACHE_DIR\" ]; then mkdir -p \"$SNOW_CACHE_DIR\" && chown snow:snow \"$SNOW_CACHE_DIR\"; fi; exec setpriv --reuid=10001 --regid=10001 --clear-groups python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]


# ---- full: web + background ingest in one process, with its data in volumes ----
FROM base AS full
COPY requirements.txt requirements-web.txt ./
RUN pip install -r requirements.txt
COPY app ./app
COPY static ./static
RUN mkdir -p /app/data /app/radar_cache && chown -R snow:snow /app/data /app/radar_cache
ENV PORT=8000
USER snow
EXPOSE 8000
VOLUME ["/app/data", "/app/radar_cache"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=4)"
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
