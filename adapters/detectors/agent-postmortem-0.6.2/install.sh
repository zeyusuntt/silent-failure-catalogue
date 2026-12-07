#!/bin/sh
# Install the pinned artifact into this adapter's own venv (SPEC.md section 8).
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
uv venv --quiet --python 3.13 "$here/.venv"
uv pip install --quiet --python "$here/.venv/bin/python" --require-hashes -r "$here/requirements.txt"
"$here/.venv/bin/agent-postmortem" --version
