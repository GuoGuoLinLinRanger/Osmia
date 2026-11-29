# Osmia — one image, two modes.
#
#   demo (default): the research database is built into the image from the
#   bundled public prices, so the container starts instantly, needs no keys,
#   and the dashboard is read-only.
#       docker build -t osmia . && docker run -p 8000:8000 osmia
#
#   live: build with --build-arg OSMIA_DEMO=0 and run the scheduler and the
#   dashboard against a volume (see docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OSMIA_HOME=/data \
    OSMIA_DEMO_PRICES=/app/demo/prices_5m.csv.gz

WORKDIR /app
# Pinned dependencies first (requirements.lock: Linux/py3.12 wheels, see its header) so builds
# are reproducible and the layer caches; then the package itself.
COPY requirements.lock ./
RUN pip install --only-binary=:all: -r requirements.lock
COPY pyproject.toml README.md ./
COPY osmia ./osmia
RUN pip install --no-deps .
COPY demo ./demo

# Bake the demo database. If demo/llm_cache.sqlite was recorded with a real LLM,
# its answers are replayed (no API calls); otherwise the heuristic proposer runs.
ARG OSMIA_DEMO=1
ARG DEMO_CYCLES=3
RUN mkdir -p /data && \
    if [ "$OSMIA_DEMO" = "1" ]; then \
      if [ -f demo/llm_cache.sqlite ]; then \
        export OSMIA_LLM_CACHE=readonly OSMIA_LLM_CACHE_PATH=/app/demo/llm_cache.sqlite; \
      fi; \
      python -m osmia --demo-build --cycles "$DEMO_CYCLES"; \
    fi

RUN useradd --system --uid 10001 osmia && chown -R osmia /data
USER osmia

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:' + __import__('os').getenv('PORT', '8000') + '/api/health', timeout=4)"
CMD ["sh", "-c", "python -m osmia --serve --port ${PORT:-8000}"]
