.PHONY: license
.PHONY: setup
.PHONY: ci cd
.PHONY: run

MKFILE_PATH:=$(abspath $(lastword $(MAKEFILE_LIST)))
CURRENT_ABS_DIR:=$(patsubst %/,%,$(dir $(MKFILE_PATH)))
REPO_ROOT:=$(abspath $(CURRENT_ABS_DIR)/../..)

PROJECT_NAME:=business_filer
DOCKER_NAME:=business-filer

# TODO remove this when the conversion to the new queue is completed
# export PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python

#################################################################################
# COMMANDS -- Setup                                                             #
#################################################################################
setup: install install-dev ## Setup the project

clean: clean-build clean-pyc clean-test ## Clean the project

clean-build: ## Clean build files
	rm -fr build/
	rm -fr dist/
	rm -fr .eggs/
	find . -name '*.egg-info' -exec rm -fr {} +
	find . -name '*.egg' -exec rm -fr {} +

clean-pyc: ## Clean cache files
	find . -name '*.pyc' -exec rm -f {} +
	find . -name '*.pyo' -exec rm -f {} +
	find . -name '*~' -exec rm -f {} +
	find . -name '__pycache__' -exec rm -fr {} +

clean-test: ## clean test files
	find . -name '.pytest_cache' -exec rm -fr {} +
	rm -fr .tox/
	rm -f .coverage
	rm -fr htmlcov/

install: clean ## Install into the workspace virtual environment (<repo root>/.venv)
	uv sync

install-dev: ## Install local application
	uv sync

#################################################################################
# COMMANDS - CI                                                                 #
#################################################################################
ci: lint test ## CI flow

lint: ## Linting with ruff
	uv run ruff check

#################################################################################
# COMMANDS -   Build
#################################################################################

build: ## Build the docker container (context is the repository root)
	docker build $(REPO_ROOT) -t $(DOCKER_NAME) \
		-f Dockerfile \
		--platform linux/amd64 \
		--build-arg VCS_REF=$(shell git rev-parse --short HEAD) \
		--build-arg BUILD_DATE=$(shell date -u +"%Y-%m-%dT%H:%M:%SZ")

build-nc: ## Build the docker container without caching
	docker build --no-cache -t $(DOCKER_NAME) -f Dockerfile $(REPO_ROOT)

#################################################################################
# COMMANDS - Local                                                              #
#################################################################################

run: ## Run the project in local
	uv run flask

#################################################################################
# Self Documenting Commands                                                     #
#################################################################################
.PHONY: help

.DEFAULT_GOAL := help

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-30s\033[0m %s\n", $$1, $$2}'
