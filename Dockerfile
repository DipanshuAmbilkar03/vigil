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
# curl is used to fetch the release weights at build time.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Vision (YOLO + CPU torch) is on by default so /analyze/image and the console
# work in the container. Slim reasoning-only image:
#   docker build --build-arg VIGIL_VISION=0 .
ARG VIGIL_VISION=1

# The fine-tuned weights are release artifacts, not repository files. Baking
# them into the image keeps managed-platform deploys self-contained; the
# checksums pin the exact artifacts.
ARG VIGIL_MODELS_BASE=https://github.com/DipanshuAmbilkar03/vigil/releases/download/v1.3.0
ARG VIGIL_MODEL_SHA256=eb8a96f341b673a2af4740ab26fa31e4355e91907a91d69bc460d813cc86de57
ARG VIGIL_LABEL_MAP_SHA256=b86a7146242f53d9bade0441632a197d4c98fc165a4133fd20af1bf52743ecba

RUN if [ "$VIGIL_VISION" = "1" ]; then \
        mkdir -p /app/models \
        && curl -fsSL "$VIGIL_MODELS_BASE/vigil-ppe-yolo11s.pt" \
            -o /app/models/vigil-ppe-yolo11s.pt \
        && echo "$VIGIL_MODEL_SHA256  /app/models/vigil-ppe-yolo11s.pt" | sha256sum -c - \
        && curl -fsSL "$VIGIL_MODELS_BASE/label_map.json" \
            -o /app/models/label_map.json \
        && echo "$VIGIL_LABEL_MAP_SHA256  /app/models/label_map.json" | sha256sum -c -; \
    fi

ENV VIGIL_YOLO_MODEL=/app/models/vigil-ppe-yolo11s.pt \
    VIGIL_YOLO_LABEL_MAP=/app/models/label_map.json

# Dependency layer first: code changes don't invalidate the install.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-install-package opencv-python

COPY src ./src
COPY data ./data
COPY evals ./evals
COPY docker-entrypoint.sh /usr/local/bin/vigil-entrypoint
RUN chmod +x /usr/local/bin/vigil-entrypoint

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

# 8000 for plain Docker; Hugging Face Spaces expects 7860 (build arg below).
ARG APP_PORT=8000
ENV APP_PORT=${APP_PORT}
EXPOSE ${APP_PORT}

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"APP_PORT\",\"8000\")}/ready', timeout=3)" || exit 1

ENTRYPOINT ["vigil-entrypoint"]
CMD ["sh", "-c", "exec uvicorn vigil.api.main:app --host 0.0.0.0 --port ${APP_PORT}"]
