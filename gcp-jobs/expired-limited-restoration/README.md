# Expired Limited Restoration

Expired Limited Restoration GCP Job

## Development Environment

Follow the instructions of the [Development Readme](https://github.com/bcgov/entity/blob/master/docs/development.md)
to setup your local development environment.

## Development Setup

1. Follow the [instructions](https://github.com/bcgov/entity/blob/master/docs/setup-forking-workflow.md) to checkout the
   project from GitHub.
2. Open the Expired Limited Restoration directory in VS Code to treat it as a project (or WSL projec). To prevent version
   clashes,
   set up a virtual environment to install the Python packages used by this project.

## uv

This job is a member of the repository's uv workspace (see the repository README). From this directory:

```shell
uv sync
```

Run any command in that environment with `uv run`, for example `uv run pytest`.

### Run the job

```bash
python run.py
```

### Run Linting

```bash
ruff check
```

### Run unit tests

```
pytest
```

