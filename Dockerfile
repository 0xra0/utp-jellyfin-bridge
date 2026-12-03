FROM python:3.12-slim AS builder

# Install uv for fast dependency management
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install dependencies first (cached layer)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application code
COPY . .

# Install the project itself
RUN uv sync --frozen --no-dev

# --- Runtime stage ---
FROM python:3.12-slim AS runtime

# Install minimal runtime deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN useradd -r -u 1000 -g users appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/templates /app/templates
COPY --from=builder /app/*.py /app/
COPY --from=builder /app/pyproject.toml /app/

# State directory for persistent release detection state
RUN mkdir -p /data/utp-bridge-state && chown appuser:users /data/utp-bridge-state

# Activate venv
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Default config
ENV BRIDGE_HOST=0.0.0.0
ENV BRIDGE_PORT=8504

EXPOSE ${BRIDGE_PORT}

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -sf http://127.0.0.1:${BRIDGE_PORT}/health || exit 1

USER appuser

ENTRYPOINT ["tini", "--"]
# exec replaces the shell so SIGTERM reaches uvicorn directly (graceful shutdown)
CMD ["sh", "-c", "exec uvicorn server:app --host ${BRIDGE_HOST} --port ${BRIDGE_PORT} --timeout-graceful-shutdown 10"]
