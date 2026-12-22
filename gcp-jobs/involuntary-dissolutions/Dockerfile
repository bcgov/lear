# Multi-stage Dockerfile for a Cloud Run job
# Build from the repository root (uv workspace): docker build -f gcp-jobs/involuntary-dissolutions/Dockerfile .
#   - manifests: the workspace pyproject.toml files + uv.lock, so the dependency layer only rebuilds when they change
#   - builder: installs the locked main deps, the shared libs and the job into /code/.venv
#   - runner (DEFAULT, last stage): slim image for the job

FROM python:3.13-slim-bookworm AS manifests

WORKDIR /src

COPY . .

RUN mkdir /manifests \
    && find . -name pyproject.toml -exec cp --parents {} /manifests \; \
    && cp uv.lock /manifests/

FROM python:3.13-slim-bookworm AS builder_base

USER root

ARG VCS_REF="missing"
ARG BUILD_DATE="missing"

LABEL org.label-schema.vcs-ref=${VCS_REF} \
      org.label-schema.build-date=${BUILD_DATE} \
      maintainer="bcros" \
      vendor="BCROS"

ENV PYTHONFAULTHANDLER=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    PYTHONDONTWRITEBYTECODE=1 \
    # uv (install into /code/.venv so it can be copied into the runner stage):
    UV_PROJECT_ENVIRONMENT=/code/.venv \
    UV_CACHE_DIR='/var/cache/uv' \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

SHELL ["/bin/bash", "-eo", "pipefail", "-c"]

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv

# git is needed for the git dependencies
RUN apt-get update && apt-get upgrade -y \
    && apt-get install --no-install-recommends -y \
       build-essential \
       ca-certificates \
       git \
       libpq-dev \
    && apt-get clean -y && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

# Third-party deps only, keyed on the manifests, to cache them in docker layer
COPY --from=manifests /manifests/ ./

RUN --mount=type=cache,target="$UV_CACHE_DIR" \
    uv sync --frozen --no-dev --no-install-workspace --package involuntary-dissolutions # NOSONAR

COPY ./python/common ./python/common
COPY ./gcp-jobs/involuntary-dissolutions ./gcp-jobs/involuntary-dissolutions

# Shared libs and the job, installed as wheels
RUN --mount=type=cache,target="$UV_CACHE_DIR" \
    uv sync --frozen --no-dev --no-editable --package involuntary-dissolutions # NOSONAR

RUN cp -a ./gcp-jobs/involuntary-dissolutions/. /code/

# --- Final Runner Stage ---
FROM python:3.13-slim-bookworm AS runner

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    PYTHONPATH="/code/src" \
    PATH="/code/.venv/bin:$PATH" \
    UID=1000 \
    GID=1000

RUN apt-get update && apt-get upgrade -y \
    && apt-get clean -y && rm -rf /var/lib/apt/lists/*

WORKDIR /code

RUN groupadd -g "${GID}" -r web \
    && useradd -d '/code' -g web -l -r -u "${UID}" web \
    && chown web:web /code

COPY --from=builder_base --chown=web:web /code /code

USER web

CMD [ "python", "/code/src/involuntary_dissolutions/involuntary_dissolutions.py" ]
