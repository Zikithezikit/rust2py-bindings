#!/usr/bin/env bash
# The gate that every commit must pass. To check each commit of a branch:
#   git rebase --exec scripts/check.sh dev
set -euo pipefail

uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest -q "$@"
