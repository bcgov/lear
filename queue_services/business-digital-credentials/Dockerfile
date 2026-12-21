# Multi-stage Dockerfile (same pattern as doc-api / search-api / bor-api)
# Build from the repository root (uv workspace): docker build -f queue_services/business-digital-credentials/Dockerfile .
#   - manifests: the workspace pyproject.toml files + uv.lock, so the dependency layer only rebuilds when they change
#   - builder: installs the locked main deps, the shared libs and the service into /code/.venv
#   - runtime (DEFAULT, last stage): distroless image for the service

FROM python:3.13-slim-trixie AS manifests

WORKDIR /src

COPY . .

RUN mkdir /manifests \
  && find . -name pyproject.toml -exec cp --parents {} /manifests \; \
  && cp uv.lock /manifests/

FROM python:3.13-slim-trixie AS builder

USER root

ARG VCS_REF="missing"
ARG BUILD_DATE="missing"

ENV VCS_REF=${VCS_REF}
ENV BUILD_DATE=${BUILD_DATE}

LABEL org.label-schema.vcs-ref=${VCS_REF} \
    org.label-schema.build-date=${BUILD_DATE}

ENV PYTHONFAULTHANDLER=1 \
  PYTHONUNBUFFERED=1 \
  PYTHONHASHSEED=random \
  PYTHONDONTWRITEBYTECODE=1 \
  # uv (install into /code/.venv so it can be copied into the runtime stage):
  UV_PROJECT_ENVIRONMENT=/code/.venv \
  UV_CACHE_DIR='/var/cache/uv' \
  UV_LINK_MODE=copy \
  UV_PYTHON_DOWNLOADS=never

SHELL ["/bin/bash", "-eo", "pipefail", "-c"]

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv

# git is needed for the git dependencies.
RUN apt-get update && apt-get upgrade -y \
  && apt-get install --no-install-recommends -y \
    build-essential \
    ca-certificates \
    git \
  # Cleaning cache:
  && apt-get purge -y --auto-remove -o APT::AutoRemove::RecommendsImportant=false \
  && apt-get clean -y && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

# Third-party deps only, keyed on the manifests, to cache them in docker layer
COPY --from=manifests /manifests/ ./

RUN --mount=type=cache,target="$UV_CACHE_DIR" \
  uv sync --frozen --no-dev --no-install-workspace --package business-digital-credentials # NOSONAR

COPY ./python/common ./python/common
COPY ./queue_services/business-digital-credentials ./queue_services/business-digital-credentials

# Shared libs and the service, installed as wheels
RUN --mount=type=cache,target="$UV_CACHE_DIR" \
  uv sync --frozen --no-dev --no-editable --package business-digital-credentials # NOSONAR

# Chown to UID/GID 65532, the 'nonroot' user baked into the distroless runtime image.
RUN cp -a ./queue_services/business-digital-credentials/. /code/ \
  && chown -R 65532:65532 /code

# ---------------------------------------------------------------------------
# TARGET: runtime  (DEFAULT, last stage)
# Distroless: no shell, no package manager, no pip. Runs as 'nonroot' (65532).
# gunicorn_config.py still reads GUNICORN_PROCESSES/THREADS/TIMEOUT from the env,
# and gunicorn binds to 0.0.0.0:$PORT when no --bind is given.
# ---------------------------------------------------------------------------
FROM gcr.io/distroless/python3-debian13:nonroot AS runtime

ARG VCS_REF="missing"
ARG BUILD_DATE="missing"

LABEL org.label-schema.vcs-ref=${VCS_REF} \
    org.label-schema.build-date=${BUILD_DATE}

ENV PORT=8080 \
  # Make the venv importable without its bin/python symlink
  # (distroless python lives at /usr/bin/python, not /usr/local/bin).
  PYTHONPATH="/code/src:/code/.venv/lib/python3.13/site-packages" \
  PYTHONFAULTHANDLER=1 \
  PYTHONUNBUFFERED=1 \
  PYTHONHASHSEED=random \
  PYTHONDONTWRITEBYTECODE=1

WORKDIR /code

COPY --from=builder /code /code

USER 65532:65532

ENTRYPOINT ["python", "-m", "gunicorn", "--config", "/code/gunicorn_config.py", "wsgi:app"]
