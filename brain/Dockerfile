# Build context: the repository root.
FROM python:3.15-slim AS build
RUN pip install --no-cache-dir uv==0.11.32
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY contracts contracts
COPY brain brain
COPY gateway/pyproject.toml gateway/pyproject.toml
RUN mkdir -p gateway/src/gateway && uv sync --frozen --no-dev --no-editable --package brain

FROM python:3.15-slim
RUN useradd --uid 10001 --create-home --home-dir /home/brain brain \
 && mkdir -p /data && chown 10001:10001 /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001:10001
# The brain touches the file every 10 seconds while its main loop
# makes progress and it reaches the gateway.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s \
  CMD ["python", "-c", "import os, time; raise SystemExit(time.time() - os.stat('/tmp/brain-alive').st_mtime > 60)"]
CMD ["brain", "run"]
