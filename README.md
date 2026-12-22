[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=bcgov_lear&metric=alert_status)](https://sonarcloud.io/dashboard?id=bcgov_lear)
[![Lines of Code](https://sonarcloud.io/api/project_badges/measure?project=bcgov_lear&metric=ncloc)](https://sonarcloud.io/dashboard?id=bcgov_lear)
[![img](https://img.shields.io/badge/Lifecycle-Stable-97ca00)](https://github.com/bcgov/repomountie/blob/master/doc/lifecycle-badges.md)

# lear
Legal Entities and Asset Registry

## Python workspace (uv)

`legal-api`, the queue services under `queue_services/`, the jobs under `gcp-jobs/` except `furnishings`, and the shared libraries they use under `python/common/` are members of one [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/): the root `pyproject.toml` lists the members, `uv.lock` pins every dependency once, and the services use the shared libraries from source. `gcp-jobs/furnishings`, `colin-api` and the other Python projects in the repository still use Poetry and their own `poetry.lock`.

- Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then from a member directory: `uv sync` and `uv run pytest`. All members share one virtual environment at `<repo root>/.venv`; `uv sync --all-packages` installs every member.
- Lint from a member directory (each member has its own ruff config, so not from the repository root): `uv run ruff check` to report, `uv run ruff check --fix` to apply the safe fixes. `make lint` in `legal-api` and `queue_services/business-filer` runs the first.
- Run a service from its directory, with its `.env` in place: `uv run flask run -p 5000` in `legal-api` (also `make run`), `uv run flask run` in `queue_services/business-filer`. Flask picks the app up from the service's `wsgi.py`.
- A change to a shared library needs no change in the services that use it: there is nothing to relock.
- `uv.lock` only changes when a dependency or a member's `version` changes. Run `uv lock` after editing any member's `pyproject.toml`; CI fails on a stale lock.
- Lock conflicts: take either side and relock. Merging main: `git checkout --theirs uv.lock && uv lock`. Rebasing: `git checkout --ours uv.lock && uv lock`.
- Images build from the repository root: `docker build -f legal-api/Dockerfile .`
