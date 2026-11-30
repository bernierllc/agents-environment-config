#!/usr/bin/env bash
# Regenerate the pinned dependency inputs the Security Scan lane audits.
#
# pyproject.toml declares ranges; the scan driver (osv-scanner) reads lockfiles and
# requirements*.txt, not pyproject.toml, so without these files the lane would report
# `not-applicable` and leave the real dependency set unaudited. One marker-free file per
# Python version CI tests: osv-scanner 2.7.0 misreads files that carry environment markers
# (it reported setuptools 84.2.1 as 9.1.0 beside setuptools-scm). CI installs with each file
# as a pip constraint (`pip install -c requirements-ci-py<ver>.txt -e ".[dev,org-configs]"`),
# so the audited set is the installed set.
#
# Idempotent: re-running with unchanged inputs and an unchanged index rewrites identical files.
# Exit non-zero on any failure, with the reason on stderr.
#
# Usage: scripts/pin-requirements.sh [--upgrade]
#   --upgrade  re-resolve every pin to the newest release (default keeps the existing pins)
set -euo pipefail

cd "$(dirname "$0")/.."

command -v uv >/dev/null 2>&1 || { echo "pin-requirements: uv is required (https://docs.astral.sh/uv/)" >&2; exit 1; }

upgrade=()
case "${1:-}" in
  "") ;;
  --upgrade) upgrade=(--upgrade) ;;
  *) echo "usage: scripts/pin-requirements.sh [--upgrade]" >&2; exit 2 ;;
esac

# Keep this list equal to the CI matrix in .github/workflows/ci.yml.
for py in 3.9 3.12; do
  out="requirements-ci-py${py}.txt"
  uv pip compile pyproject.toml --extra dev --extra org-configs \
    --python-version "$py" --no-annotate \
    --custom-compile-command "scripts/pin-requirements.sh" \
    ${upgrade[@]+"${upgrade[@]}"} --quiet -o "$out"
  echo "pin-requirements: wrote $out ($(grep -c '==' "$out") pins)"
done
