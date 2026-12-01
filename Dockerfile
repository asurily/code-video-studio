FROM python:3.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config libcairo2-dev libpango1.0-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml README.md ./
COPY app ./app
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --upgrade pip && \
    /opt/venv/bin/pip install '.[manim,observability]'

FROM python:3.13-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    CVS_DATA_DIR=/var/lib/code-video-studio/data \
    CVS_RENDERS_DIR=/var/lib/code-video-studio/renders \
    CVS_ASSETS_DIR=/var/lib/code-video-studio/assets

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg libcairo2 libpango-1.0-0 curl && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --system studio && useradd --system --gid studio --home /app studio && \
    mkdir -p /var/lib/code-video-studio && chown -R studio:studio /var/lib/code-video-studio

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY --chown=studio:studio app ./app

USER studio
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD curl --fail http://127.0.0.1:8000/health/ready || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
