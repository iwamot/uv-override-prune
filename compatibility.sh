#!/bin/bash
set -euo pipefail

eval "$(mise activate bash)"
mise install aqua:astral-sh/uv

uv build --wheel --out-dir dist
uv run --isolated --no-project --with ./dist/*.whl uv-override-prune --version
uv run --isolated --no-project --with ./dist/*.whl uv-override-prune --fix

# CI (compatibility.yml) runs this once per supported Python version by setting
# UV_PYTHON. Locally: UV_PYTHON=3.11 ./compatibility.sh
export UV_PROJECT_ENVIRONMENT=".venv-compat/${UV_PYTHON:-default}"
uv sync
# The tests lock projects that ask for a Python of their own, which uv refuses
# while UV_PYTHON names an older one.
env -u UV_PYTHON uv run --no-sync pytest -n auto --dist worksteal
