FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates git && \
    rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY examples ./examples

RUN uv sync --locked --no-dev && \
    uv run --locked playwright install --with-deps chromium

RUN useradd --create-home --shell /bin/bash testpilot && \
    mkdir -p /data/.testpilot && chown -R testpilot:testpilot /app /data

USER testpilot
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/health || exit 1

CMD ["uv", "run", "--locked", "testpilot", "serve", "--host", "0.0.0.0", "--port", "8080", "--data-dir", "/data/.testpilot"]
