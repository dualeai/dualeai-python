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

# The roots of Duale AI that the package holds. Only this target writes them: `roots` is the folder with one
# *.public.pem file for each root.
roots_file = src/dualeai/resources/trusted_roots.pem
sync-roots:
	@test -n "$(roots)" || { echo 'Give the folder of the root public keys: make sync-roots roots=<folder>' >&2; exit 2; }
	cat "$(roots)"/*.public.pem > $(roots_file).tmp && mv $(roots_file).tmp $(roots_file) || { rm -f $(roots_file).tmp; exit 1; }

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
