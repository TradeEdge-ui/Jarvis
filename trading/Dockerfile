# syntax=docker/dockerfile:1.7
# ---- 1) build the web UI -------------------------------------------------------------
FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- 2) runtime ------------------------------------------------------------------------
FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    JARVIS_DATA_DIR=/data JARVIS_HOST=0.0.0.0 JARVIS_PORT=8000
RUN groupadd --system jarvis && useradd --system --gid jarvis --home-dir /app --shell /usr/sbin/nologin jarvis
WORKDIR /app
COPY pyproject.toml README.md ./
COPY jarvis/ ./jarvis/
COPY --from=web /web/dist/ ./jarvis/web_dist/
RUN pip install ".[llm]" && mkdir -p /data && chown -R jarvis:jarvis /data
USER jarvis
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"JARVIS_PORT\",\"8000\")}/api/health', timeout=4)" || exit 1
CMD ["jarvis", "serve"]
