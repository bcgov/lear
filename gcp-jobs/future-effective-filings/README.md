# Future Effective Filings Report

Generate future effective filings report

## Development Environment

Follow the instructions of the [Development Readme](https://github.com/bcgov/entity/blob/master/docs/development.md)
to setup your local development environment.

## Development Setup

1. Follow the [instructions](https://github.com/bcgov/entity/blob/master/docs/setup-forking-workflow.md) to checkout the project from GitHub.
2. Open the notebook-report directory in VS Code to treat it as a project (or WSL projec). To prevent version clashes, set up a virtual environment to install the Python packages used by this project.
3. Run `make setup` to set up the virtual environment and install libraries.

## Running Notebook Report

1. Run `. venv/bin/activate` to change to `venv` environment.
2. Run notebook with `python notebookreport.py`

## Running Unit Tests

1. Run `python -m pytest` or `pytest` command.

## NOTE ABOUT REQS
This job is on python 3.12 instead of 3.13 because spacy won't work as of the time of writing on python 3.13

## uv

This job is a member of the repository's uv workspace (see the repository README). From this directory:

```shell
uv sync
```

Run any command in that environment with `uv run`, for example `uv run pytest`.
