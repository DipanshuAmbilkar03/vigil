FROM python:3.12-slim

# Pin the resolver that produced uv.lock so builds are reproducible.
ARG UV_VERSION=0.13.6

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    VIGIL_ENV=prod \
    VIGIL_DATABASE_URL=sqlite:////app/data/vigil.db \
    VIGIL_MEMORY_STORE_PATH=/app/data/vector_store.json

RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# PyTorch CPU wheels link against the GNU OpenMP runtime; slim omits it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependency layer first: code changes don't invalidate the install.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-install-package opencv-python

COPY src ./src
COPY data ./data
COPY evals ./evals
COPY docker-entrypoint.sh /usr/local/bin/vigil-entrypoint
RUN chmod +x /usr/local/bin/vigil-entrypoint

# Vision (YOLO + CPU torch) is on by default so /analyze/image and the demo page
# work in the container. Slim reasoning-only image:
#   docker build --build-arg VIGIL_VISION=0 .
ARG VIGIL_VISION=1
RUN if [ "$VIGIL_VISION" = "1" ]; then \
        uv sync --frozen --no-dev --extra vision --no-install-package opencv-python; \
    else \
        uv sync --frozen --no-dev --no-install-package opencv-python; \
    fi \
    && mkdir -p /app/data \
    && useradd --create-home --uid 10001 vigil \
    && chown -R vigil:vigil /app

ENV PATH="/app/.venv/bin:$PATH"

USER vigil

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3)" || exit 1

ENTRYPOINT ["vigil-entrypoint"]
CMD ["uvicorn", "vigil.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
