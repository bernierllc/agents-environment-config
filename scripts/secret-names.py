#!/usr/bin/env python3
"""List the NAMES of secrets in Doppler or Railway, never their values.

Why: `railway variable list --json|--kv` and `doppler secrets` print raw values, and
`doppler secrets set|delete` echo a table of values unless `--silent`. An agent that runs them
puts live secrets into a session transcript. This is the one sanctioned reader.

Usage:
  secret-names.py doppler -p <project> -c <config>
  secret-names.py railway -s <service> -e <environment>

Prints one name per line, sorted. Idempotent, read-only. Exit 0 ok, 1 CLI/parse failure,
2 bad arguments. The wrapped CLI's stdout is parsed in memory and never echoed; its stderr
is dropped because it can carry values.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys


def _run(argv: list[str]) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        sys.stderr.write(f"secret-names: {argv[0]} not found on PATH\n")
        raise SystemExit(1)
    if proc.returncode != 0:
        sys.stderr.write(f"secret-names: `{argv[0]}` exited {proc.returncode} (output withheld: it may hold values)\n")
        raise SystemExit(1)
    return proc.stdout


def doppler_names(project: str, config: str) -> list[str]:
    out = _run(["doppler", "secrets", "--only-names", "-p", project, "-c", config, "--json"])
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        sys.stderr.write("secret-names: doppler output was not JSON (output withheld)\n")
        raise SystemExit(1)
    # --only-names --json yields a list of names or an object keyed by name; keep keys/strings only.
    if isinstance(data, dict):
        return sorted(data)
    if isinstance(data, list) and all(isinstance(n, str) for n in data):
        return sorted(data)
    sys.stderr.write("secret-names: unexpected doppler JSON shape (output withheld)\n")
    raise SystemExit(1)


def railway_names(service: str, environment: str) -> list[str]:
    out = _run(["railway", "variable", "list", "-s", service, "-e", environment, "--json"])
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        sys.stderr.write("secret-names: railway output was not JSON (output withheld)\n")
        raise SystemExit(1)
    if not isinstance(data, dict):
        sys.stderr.write("secret-names: unexpected railway JSON shape (output withheld)\n")
        raise SystemExit(1)
    return sorted(data)  # keys only; values are dropped here


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="tool", required=True)
    d = sub.add_parser("doppler")
    d.add_argument("-p", "--project", required=True)
    d.add_argument("-c", "--config", required=True)
    r = sub.add_parser("railway")
    r.add_argument("-s", "--service", required=True)
    r.add_argument("-e", "--environment", required=True)
    args = ap.parse_args(argv)
    names = doppler_names(args.project, args.config) if args.tool == "doppler" else railway_names(args.service, args.environment)
    sys.stdout.write("".join(f"{n}\n" for n in names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
