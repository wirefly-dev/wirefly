# syntax=docker/dockerfile:1
# Wirefly — one image: Python runtime + built UI. Multi-arch (amd64, arm64 / Raspberry Pi).

# ---- 1. build the UI -------------------------------------------------------
# Built once, on the build machine's own platform: the UI is the same for every image, and npm under
# arm64 emulation (QEMU) is slow and can hang.
FROM --platform=$BUILDPLATFORM node:22-alpine AS ui
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. runtime ------------------------------------------------------------
FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/venv \
    PATH="/app/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    WIREFLY_UI_DIR=/app/ui
# WIREFLY_PORT (default 1890) is left unset here, so that a BLUENODE_PORT of a BlueNode setup still counts

WORKDIR /app/backend
# dependencies first (cached layer), then the project itself
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --frozen --no-dev

COPY --from=ui /src/dist /app/ui
COPY examples /app/examples
COPY docker/entrypoint.sh /usr/local/bin/wirefly-entrypoint

# git: the Manage palette installs and updates packs from git repositories, Version control pushes and pulls
# the project; openssh-client: remotes over SSH (git@host:…), with the project's deploy key
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 wirefly \
    && mkdir -p /data && chown wirefly:wirefly /data \
    && chmod +x /usr/local/bin/wirefly-entrypoint
USER wirefly
VOLUME /data
EXPOSE 1890

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"WIREFLY_PORT\") or os.environ.get(\"BLUENODE_PORT\") or 1890}/api/health', timeout=4)"

ENTRYPOINT ["wirefly-entrypoint"]
