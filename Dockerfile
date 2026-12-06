FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

RUN pip install --no-cache-dir uv

WORKDIR /app

# Dependency layer first: code changes don't invalidate the install.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY data ./data
COPY evals ./evals

# Vision (YOLO + CPU torch) is on by default so /analyze/image and the demo page
# work in the container. Slim reasoning-only image:
#   docker build --build-arg VIGIL_VISION=0 .
ARG VIGIL_VISION=1
RUN if [ "$VIGIL_VISION" = "1" ]; then \
        uv sync --frozen --no-dev --extra vision; \
    else \
        uv sync --frozen --no-dev; \
    fi

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

CMD ["uvicorn", "vigil.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
