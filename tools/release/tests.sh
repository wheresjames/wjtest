#!/bin/sh
# wjtest's lint and test suite, as the release workflow's tests job runs them (it calls this
# script), and as tools/release-check runs them on a VM made like GitHub's ubuntu-latest runner
# (wjtest.toml's release-tests). Run from the repository's top folder.
set -eu
cd "$(dirname "$0")/../.."
command -v uv >/dev/null 2>&1 || { echo "tests.sh: needs uv (https://docs.astral.sh/uv)" >&2; exit 1; }

echo "== ruff"
uvx ruff check src tests tools

echo "== tests ($(uname -sr); $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME"); $(id -un))"
uv run --no-project --with pytest --with aiohttp --with cryptography --with-editable . \
    python -m pytest -q -p no:cacheprovider "$@"
