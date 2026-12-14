# Multi-stage Dockerfile (same pattern as doc-api / search-api / bor-api)
#   - builder: installs the main poetry deps into /code/.venv
#   - migration: slim image with a shell, runs pre-hook-update-db.sh for the db migration job
#   - runtime (DEFAULT, last stage): distroless image for the service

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
  # pip:
  PIP_NO_CACHE_DIR=1 \
  PIP_DISABLE_PIP_VERSION_CHECK=1 \
  PIP_DEFAULT_TIMEOUT=100 \
  PIP_ROOT_USER_ACTION=ignore \
  # poetry (install into /code/.venv so it can be copied into the runtime stage):
  POETRY_VERSION=2.3.1 \
  POETRY_NO_INTERACTION=1 \
  POETRY_VIRTUALENVS_CREATE=true \
  POETRY_VIRTUALENVS_IN_PROJECT=true \
  POETRY_CACHE_DIR='/var/cache/pypoetry' \
  POETRY_HOME='/usr/local' \
  POETRY_INSTALLER_PARALLEL=false

SHELL ["/bin/bash", "-eo", "pipefail", "-c"]

# git is needed for the git dependencies.
RUN apt-get update && apt-get upgrade -y \
  && apt-get install --no-install-recommends -y \
    build-essential \
    ca-certificates \
    curl \
    git \
  && curl -sSL 'https://install.python-poetry.org' | python - \
  && poetry --version \
  # Cleaning cache:
  && apt-get purge -y --auto-remove -o APT::AutoRemove::RecommendsImportant=false \
  && apt-get clean -y && rm -rf /var/lib/apt/lists/*

WORKDIR /code

# Copy only requirements, to cache them in docker layer
COPY ./poetry.lock ./pyproject.toml ./README.md ./LICENSE /code/
COPY ./src /code/src

RUN --mount=type=cache,target="$POETRY_CACHE_DIR" \
  poetry install --only main --no-interaction --no-ansi # NOSONAR

COPY . /code

# Chown to UID/GID 65532, the 'nonroot' user baked into the distroless runtime image.
RUN chmod +x /code/pre-hook-update-db.sh \
  && chown -R 65532:65532 /code

# ---------------------------------------------------------------------------
# TARGET: migration
# The db migration job runs pre-hook-update-db.sh, which needs a shell.
# CD builds this as business-api-migration.
# ---------------------------------------------------------------------------
FROM python:3.13-slim-trixie AS migration

ARG VCS_REF="missing"
ARG BUILD_DATE="missing"

LABEL org.label-schema.vcs-ref=${VCS_REF} \
    org.label-schema.build-date=${BUILD_DATE}

ENV PYTHONFAULTHANDLER=1 \
  PYTHONUNBUFFERED=1 \
  PYTHONHASHSEED=random \
  PYTHONDONTWRITEBYTECODE=1 \
  PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python \
  PATH="/code/.venv/bin:$PATH"

WORKDIR /code

COPY --from=builder /code /code

USER 65532:65532

CMD ["/code/pre-hook-update-db.sh"]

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
  PYTHONDONTWRITEBYTECODE=1 \
  PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python

WORKDIR /code

COPY --from=builder /code /code

USER 65532:65532

ENTRYPOINT ["python", "-m", "gunicorn", "--config", "/code/gunicorn_config.py", "wsgi:application"]
