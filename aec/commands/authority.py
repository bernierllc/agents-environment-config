"""Authority policy: who may take an action without the human owner.

A policy is a YAML map keyed ``action.target.env`` (each segment lowercase
``[a-z0-9-]`` or ``*``). Each entry has:

  level     human | agent | agent+notify | veto-window:<hours>
            (``human`` means the human owner decides)
  owner     who maintains the entry
  source    the rule the entry comes from (required)
  actors    optional list of roles the level applies to
  requires  optional list of gates that must each pass

``aec authority compile`` validates the YAML and writes JSON.
``aec authority check`` answers one key for one actor and set of gate results.
It never calls the network. Anything it cannot prove answers ``human``.

A ``*.*.*`` entry, when present, must be ``human``: it catches every action no
other entry names, so anything else would make a missing rule fail open.

Lookup: the exact key first, then wildcards from most to least specific:
fewest wildcards first, and on a tie a wildcard further right beats one
further left (merge.main.* beats merge.*.prod beats *.main.prod).
"""

import argparse
import itertools
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

SEGMENT = re.compile(r"[a-z0-9-]+|\*")  # used with fullmatch: `$` would accept a trailing newline
LEVEL = re.compile(r"human|agent|agent\+notify|veto-window:[1-9][0-9]*")
FIELDS = {"level", "owner", "source", "actors", "requires"}
DEFAULT_POLICY = Path("~/.config/aec/authority.json")
MAX_POLICY_BYTES = 4 * 1024 * 1024  # real policies are a few KB; a bigger file is not a policy

EXIT_AGENT, EXIT_HUMAN, EXIT_VETO = 0, 1, 2


class PolicyError(Exception):
    pass


class _NoDuplicatesLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (PyYAML keeps the last one)."""


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):  # a list or mapping key is unhashable; any non-string key is invalid
            raise PolicyError(f"line {key_node.start_mark.line + 1}: key is not a string")
        if key in seen:
            raise PolicyError(f"duplicate key {key!r} (line {key_node.start_mark.line + 1})")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_NoDuplicatesLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def parse_key(key: str, query: bool = False) -> List[str]:
    parts = key.split(".") if isinstance(key, str) else []
    if len(parts) != 3 or not all(SEGMENT.fullmatch(p) for p in parts):
        raise PolicyError(f"bad key {key!r}: want action.target.env, each [a-z0-9-] or '*'")
    if query and "*" in parts:
        raise PolicyError(f"bad query {key!r}: name a concrete action, no '*'")
    return parts


def _names(value) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) and x for x in value)


def validate(policy) -> Dict[str, dict]:
    if not isinstance(policy, dict) or not policy:
        raise PolicyError("policy must be a non-empty map of action.target.env keys")
    for key, entry in policy.items():
        parse_key(key)
        if not isinstance(entry, dict):
            raise PolicyError(f"{key}: entry must be a map")
        extra = set(entry) - FIELDS
        if extra:
            raise PolicyError(f"{key}: unknown fields {sorted(extra)}")
        if not isinstance(entry.get("level"), str) or not LEVEL.fullmatch(entry["level"]):
            raise PolicyError(
                f"{key}: level must be human, agent, agent+notify or veto-window:<hours>; "
                f"got {entry.get('level')!r}"
            )
        for field in ("source", "owner"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise PolicyError(f"{key}: {field} is required")
        for field in ("actors", "requires"):
            if field in entry and not _names(entry[field]):
                raise PolicyError(f"{key}: {field} must be a list of names")
    fallback = policy.get("*.*.*")
    if fallback is not None and fallback["level"] != "human":
        raise PolicyError("'*.*.*' must have level human (fail closed)")
    return policy


def _read(path: Path) -> str:
    with open(path, "rb") as f:
        data = f.read(MAX_POLICY_BYTES + 1)
    if len(data) > MAX_POLICY_BYTES:
        raise PolicyError(f"{path}: larger than {MAX_POLICY_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise PolicyError(f"{path}: not UTF-8 text: {e}") from e


def _json_no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise PolicyError(f"duplicate key {key!r}")
        out[key] = value
    return out


def load_yaml(path: Path) -> Dict[str, dict]:
    try:
        data = yaml.load(_read(path), Loader=_NoDuplicatesLoader)
    except Exception as e:  # PyYAML constructors raise arbitrary types (AttributeError for !!timestamp garbage); any loader failure is a policy error
        raise PolicyError(f"{path}: not valid YAML: {type(e).__name__}: {str(e)[:200]}") from e
    return validate(data)


def load_json(path: Path) -> Dict[str, dict]:
    try:
        data = json.loads(_read(path), object_pairs_hook=_json_no_duplicates)
    except (ValueError, RecursionError) as e:  # ValueError covers JSONDecodeError and int-size limits
        raise PolicyError(f"{path}: not valid JSON: {e}") from e
    return validate(data)


def compile_policy(src: Path, out: Optional[Path] = None) -> Path:
    policy = load_yaml(src)
    out = Path(out) if out else Path(src).with_name("authority.json")
    if out.exists() and out.samefile(src):  # samefile also catches symlinks and hard links
        raise PolicyError(f"output {out} is the source file; pass a different --out")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(policy, indent=2, sort_keys=True) + "\n")
    return out


def _expand(raw: str, what: str) -> Path:
    if not raw:
        raise PolicyError(f"{what} is set but empty")
    try:
        return Path(raw).expanduser()
    except RuntimeError as e:  # ~user that does not exist
        raise PolicyError(f"{what}: {e}") from e


def policy_path(explicit: Optional[str]) -> Path:
    """The one policy file to read. The first one named wins, even if empty; no fallthrough."""
    if explicit is not None:
        return _expand(explicit, "--policy")
    env = os.environ.get("AEC_AUTHORITY_FILE")
    if env is not None:
        return _expand(env, "AEC_AUTHORITY_FILE")
    return _expand(str(DEFAULT_POLICY), "default policy path")


def candidates(key: str):
    parts = parse_key(key, query=True)
    masks = sorted(itertools.product((0, 1), repeat=3), key=lambda m: (sum(m), m))
    for mask in masks:
        yield ".".join("*" if w else p for p, w in zip(parts, mask))


def decide(policy: Dict[str, dict], key: str, actor: str, gates: Dict[str, str]) -> dict:
    """Answer one key. Returns level, matched key, source and reason."""
    for cand in candidates(key):
        if cand in policy:
            entry = policy[cand]
            break
    else:
        return {"level": "human", "matched": None, "source": None,
                "reason": f"no entry matches {key}"}
    out = {"matched": cand, "source": entry["source"]}
    actors = entry.get("actors")
    if actors is not None and actor not in actors:
        return {**out, "level": "human",
                "reason": f"actor {actor!r} is not listed ({', '.join(actors) or 'none'})"}
    for gate in entry.get("requires", []):
        state = gates.get(gate)
        if state != "pass":
            why = "not supplied" if state is None else state
            return {**out, "level": "human", "reason": f"gate {gate} {why}"}
    return {**out, "level": entry["level"], "reason": "entry matched; actor and gates satisfied"}


def exit_code(level: str) -> int:
    if level in ("agent", "agent+notify"):
        return EXIT_AGENT
    if level.startswith("veto-window:"):
        return EXIT_VETO
    return EXIT_HUMAN


def parse_gates(raw: List[str]) -> Dict[str, str]:
    gates = {}
    for item in raw:
        name, sep, state = item.partition("=")
        if not sep or not name or state not in ("pass", "fail"):
            raise PolicyError(f"bad --gate {item!r}: want <name>=pass|fail")
        if name in gates:
            raise PolicyError(f"--gate {name} given twice")
        gates[name] = state
    return gates


def run_compile(src: str, out: Optional[str]) -> int:
    from ..lib import Console

    try:
        written = compile_policy(Path(src).expanduser(), Path(out).expanduser() if out else None)
    except (PolicyError, OSError) as e:
        Console.error(f"authority compile: {e}")
        return 1
    Console.success(f"wrote {written}")
    return 0


class _CheckArgs(argparse.ArgumentParser):
    """Parses `check` itself so a usage error answers human instead of a bare exit 2 (2 means veto)."""

    def error(self, message):
        raise PolicyError(f"bad arguments: {message}")


class _Once(argparse.Action):
    """A singleton option given twice is ambiguous (`--policy "" --policy x` must not pick x)."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"{option_string} given more than once")
        setattr(namespace, self.dest, values)


def _check_parser() -> argparse.ArgumentParser:
    p = _CheckArgs(prog="aec authority check", add_help=False, allow_abbrev=False)
    p.add_argument("key")
    p.add_argument("--actor", default=None, action=_Once)
    p.add_argument("--gate", action="append", default=[])
    p.add_argument("--policy", default=None, action=_Once)
    p.add_argument("--json", dest="as_json", action="store_true")
    return p


def _routes_to_check(args: List[str]) -> bool:
    """True when `authority` appears before `check` anywhere in `args`.

    Deliberately not Click's routing: three review rounds found argv shapes (option values, `--`,
    unknown commands) where Click's resolution and the contract disagreed. Any non-canonical argv
    naming `authority` before `check` answers human, including an unrelated command whose arguments
    happen to contain both words; anything unproven answers human.
    """
    if "authority" not in args or "check" not in args:
        return False
    return args.index("authority") < len(args) - 1 - args[::-1].index("check")


def check_shortcut(argv: List[str]) -> Optional[int]:
    """Answer `aec authority check` before Click sees it. `argv` is what Click would receive.

    Click would turn a usage error into exit 2 (veto), `--help`/`--version` into exit 0 (agent),
    and strip `--` before a key that starts with `-`. So the only accepted form is
    `aec authority check ...`; any other argv naming `authority` before `check` answers human.
    Returns None for every other command.
    """
    rest = argv[1:]
    if rest[:2] == ["authority", "check"]:
        return run_check_argv(rest[2:])
    if _routes_to_check(rest):
        err = PolicyError("bad arguments: only `aec authority check ...` is accepted; this argv names `authority` before `check` in another form")
        return run_check(None, None, [], None, "--json" in rest, error=err)
    return None


def run_check_argv(argv: List[str]) -> int:
    """Entry point for the CLI: any argument it cannot parse answers human."""
    try:
        ns = _check_parser().parse_args(argv)
    except PolicyError as e:
        as_json = "--json" in argv
        return run_check(None, None, [], None, as_json, error=e)
    return run_check(ns.key, ns.actor, ns.gate, ns.policy, ns.as_json)


def _printable(result: dict, encoding: Optional[str]) -> bool:
    """True when every value is valid text (no lone surrogates) the terminal's encoding can print."""
    text = json.dumps(result, ensure_ascii=False)
    try:
        text.encode("utf-8")
        text.encode(encoding or "utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _ascii(value: Optional[str]) -> Optional[str]:
    return None if value is None else value.encode("ascii", "backslashreplace").decode("ascii")


def _diagnose(message: str) -> None:
    """Best-effort stderr note: escaped to ascii, and never raised, because a raise here prints no answer."""
    import sys

    if sys.stderr is None:  # stderr closed before start: print(file=None) would write to stdout
        return
    try:
        print(f"authority check: {_ascii(message)}; answering human", file=sys.stderr)
    except (OSError, ValueError):  # stderr closed or broken; the answer on stdout carries the reason
        pass


def run_check(key: Optional[str], actor: Optional[str], gate: List[str], policy: Optional[str],
              as_json: bool, error: Optional[PolicyError] = None) -> int:
    import sys

    path = None
    try:
        if error is not None:
            raise error
        path = policy_path(policy)
        gates = parse_gates(gate)
        parse_key(key, query=True)
        if not actor:
            raise PolicyError("--actor must name a role")
        result = decide(load_json(path), key, actor, gates)
    except (PolicyError, OSError) as e:
        _diagnose(str(e))
        result = {"level": "human", "matched": None, "source": None, "reason": str(e)}
    result = {"key": key, "actor": actor, "policy": str(path) if path else None, **result}
    if not _printable(result, sys.stdout.encoding):
        # An answer that cannot be printed is unproven: decide before printing anything, so no partial answer.
        _diagnose("policy or argument text cannot be printed")
        safe = {k: _ascii(result[k]) for k in ("key", "actor", "policy")}
        result = {**safe, "level": "human", "matched": None, "source": None,
                  "reason": "policy or argument text cannot be printed"}
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print(result["level"])
        print(f"  matched: {result['matched'] or '-'}")
        print(f"  source:  {result['source'] or '-'}")
        print(f"  reason:  {result['reason']}")
    return exit_code(result["level"])
