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
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=100 \
    PIP_ROOT_USER_ACTION=ignore \
    POETRY_VERSION=2.1.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true \
    POETRY_CACHE_DIR='/var/cache/pypoetry' \
    POETRY_HOME='/usr/local'

SHELL ["/bin/bash", "-eo", "pipefail", "-c"]

# git is needed for the git-sourced deps
RUN apt-get update && apt-get upgrade -y \
    && apt-get install --no-install-recommends -y \
       build-essential \
       curl \
       git \
       libpq-dev \
    && apt-get clean -y && rm -rf /var/lib/apt/lists/*

RUN curl -sSL https://install.python-poetry.org | python3 - --version ${POETRY_VERSION} # NOSONAR

WORKDIR /code

COPY ./poetry.lock ./pyproject.toml /code/

# some deps are git or sdist only, so they have to build from source.
# everything is pinned in poetry.lock
RUN --mount=type=cache,target="$POETRY_CACHE_DIR" \
    poetry install --only main --no-root --no-interaction --no-ansi # NOSONAR

# install the app itself too, it reads its own version from the package metadata
COPY . /code
RUN poetry install --only main --no-interaction --no-ansi # NOSONAR

# --- Final Runner Stage ---
FROM python:3.13-slim-bookworm AS runner

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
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
