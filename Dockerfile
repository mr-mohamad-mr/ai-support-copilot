# AI Support Copilot — single-container image.
#
# Two stages: dependencies are installed into a virtualenv in the build
# stage and only that virtualenv is copied into the runtime stage, so the
# final image carries no pip cache, build files or requirements tooling.
# The SQLite database lives in /data (see docker-compose.yml), so the
# container is stateless apart from its volume.
#
# The base image is pinned by tag *and* digest (python:3.12.16-slim-trixie,
# multi-arch index digest looked up on Docker Hub on 2026-12-19), so a
# rebuild uses exactly the same base. Dependabot's docker ecosystem bumps it.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# --- build: install pinned dependencies into /opt/venv -----------------
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
RUN /opt/venv/bin/pip install --no-compile -r /tmp/requirements.txt

# --- runtime ------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="ai-support-copilot" \
      org.opencontainers.image.source="https://github.com/mr-mohamad-mr/ai-support-copilot" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    COPILOT_DB_PATH=/data/copilot.db

WORKDIR /app

# Fixed uid/gid so volume ownership is predictable across rebuilds.
RUN groupadd --system --gid 10001 copilot \
    && useradd --system --uid 10001 --gid copilot --no-create-home --shell /usr/sbin/nologin copilot \
    && mkdir -p /data \
    && chown copilot:copilot /data

COPY --from=build /opt/venv /opt/venv
COPY app ./app
COPY scripts ./scripts
COPY demo-data ./demo-data

USER copilot

VOLUME ["/data"]
EXPOSE 8000

# Healthcheck without extra packages: stdlib urllib against /health.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
