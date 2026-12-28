# Package
name ?= dualeai
python_version ?= 3.11
version_full ?= $(shell $(MAKE) --silent version-full)
version_small ?= $(shell $(MAKE) --silent version)

version:
	@bash ./cicd/version.sh -g . -c

version-full:
	@bash ./cicd/version.sh -g . -c -m

version-pypi:
	@bash ./cicd/version.sh -g .

install:
	uv venv --python $(python_version) --allow-existing
	$(MAKE) install-deps

install-deps:
	uv sync --extra dev

upgrade:
	uv lock --upgrade --refresh

test:
	$(MAKE) test-static
	$(MAKE) test-func

# Vulture leaves the tests alone: the parameters of a function that they declare are there for the model to read.
# `uv sync` writes uv.lock again when it no longer matches pyproject.toml. `uv lock --check` refuses instead.
test-static:
	uv lock --check
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check .
	uv run -m vulture src examples

test-func:
	uv run pytest

# Serial and without the options of the tests: they would sit inside what is measured.
test-bench:
	uv run pytest tests/benchmarks/ --codspeed -v --no-cov -p no:xdist -o "addopts="

lint:
	uv run ruff format .
	uv run ruff check --fix .
	uv run ty check .
	uv run -m vulture src examples
