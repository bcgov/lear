# BN Retry

BN15 retry GCP job for firms created in LEAR.

## Overview

This job checks BN15 status for businesses firms:
- Queries businesses with identifiers not starting with 'FM0' that don't have a valid BN15 (FM0's are old, created in colin)
- Checks BN15 status via Colin API `/program_account/check-bn15s` endpoint
- Updates LEAR database with BN15 when received
- Sends email notification via BUSINESS_EMAILER_TOPIC
- Publishes business change event to BUSINESS_EVENTS_TOPIC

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
