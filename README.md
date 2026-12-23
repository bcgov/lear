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
- A change to a shared library needs no relock in the services that use it, but it does need their versions bumped: see [Changing a shared library](#changing-a-shared-library).
- `uv.lock` only changes when a dependency or a member's `version` changes. Run `uv lock` after editing any member's `pyproject.toml`; CI fails on a stale lock.
- Lock conflicts: take either side and relock. Merging main: `git checkout --theirs uv.lock && uv lock`. Rebasing: `git checkout --ours uv.lock && uv lock`.
- Images build from the repository root: `docker build -f legal-api/Dockerfile .`
- The root `.python-version` is for Dependabot: without it, its `uv.lock` security updates run on the newest Python and fail the members' `requires-python`.

### Changing a shared library

A service deploys to dev only when something under its own directory changes. A pull request that changes a library under `python/common/` therefore also bumps the version of the library and of every service that should pick the change up:

```sh
uv version --frozen --package business-model --bump patch   # the library
uv version --frozen --package legal-api --bump patch        # each service that uses it
uv version --frozen --package business-filer --bump patch
uv lock
```

- The CI of every service that uses a library runs on the library's pull request, bumped or not.
- A service that is not bumped keeps running the old library code in dev until its next deploy.
- Changes to a library's tests or docs need no bumps.

Services that ship each library, directly or through another library (`uv tree --invert --package <library>` gives the current list; package names are the `name` in each `pyproject.toml`):

| Library (directory under `python/common/`) | Services |
|---|---|
| `business-model` (`business-registry-model`), `sql-versioning` (`sql-versioning-alt`) | `legal-api`, `business-bn`, `business-digital-credentials`, `business-emailer`, `business-filer`, `bn-retry`, `email-reminder`, `involuntary-dissolutions` |
| `business-registry-account` | `legal-api`, `business-bn`, `business-digital-credentials`, `business-emailer`, `business-filer`, `business-pay`, `email-reminder`, `filings-notebook-report`, `involuntary-dissolutions`, `update-colin-filings`, `update-legal-filings` |
| `business-registry-common` | `legal-api`, `business-bn`, `business-digital-credentials`, `business-emailer`, `business-filer`, `email-reminder`, `involuntary-dissolutions` |
| `business-registry-digital-credentials` | `legal-api`, `business-digital-credentials` |
| `business-registry-dissolution` | `legal-api`, `involuntary-dissolutions` |

A change to `business-model` or `sql-versioning` also reaches the services of `business-registry-digital-credentials` and `business-registry-dissolution`, which are already in its row. `filings-notebook-report` uses `business-model` in its tests only.
