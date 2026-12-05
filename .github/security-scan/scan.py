#!/usr/bin/env python3
"""Security Scan driver: gitleaks, osv-scanner, zizmor and semgrep over a PR's changed files.

Installed as `.github/security-scan/scan.py` and run by
`.github/workflows/review-gate-security-scan.yml` from a checkout of the DEFAULT branch, so
this file, its scanner configs and `exceptions.json` are part of the config tree whose git
sha the review-gate security lane checks. The PR head is checked out as data only: its
changed files are copied into a staging dir and scanned there. Nothing from the head is
executed, imported or used as scanner configuration; author-side scanner configs and ignore
files are renamed in the staging copy, so they are scanned as data but never loaded.

It prints exactly one annotation the lane reads:
    ::notice title=security-scan::outcome=<passed|not-applicable|findings|scanner-error|hosted-scan-refused> config-tree=<sha>
        pr=<n> head=<sha> base-ref=<ref> workflow=<blob sha> policy=<sha256> exceptions-until=<YYYY-MM-DD|none>
(one line). The fields after config-tree let the lane tell a stale scan from a current one: the PR and head
it scanned, the PR's base branch, the blob of the scan workflow it ran, review-gate's policy revision
(`check-security-scan.py --policy-revision`), and the earliest expiry among the exceptions that suppressed a
finding. Every field is read before anything PR-derived is printed; one that cannot be read means no notice,
so the lane fails closed. It wraps everything else it prints (file names and rule ids come from the PR) in
::stop-commands:: so PR content cannot emit a second one. Exit 0 for passed and
not-applicable, 1 otherwise, so the job conclusion matches the outcome.

Environment (set by the workflow): GITHUB_TOKEN, REPO, PR_NUMBER, HEAD_SHA, WORKFLOW_SHA, POLICY,
BASE_DIR, HEAD_DIR, WORK_DIR, BIN_DIR, SEMGREP_IMAGE (or SEMGREP_BIN for a local run),
GITHUB_STEP_SUMMARY (optional).
"""
import datetime as dt
import fnmatch
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path, PurePosixPath

CONFIG_REL = ".github/security-scan"
WORKFLOW_REL = ".github/workflows/review-gate-security-scan.yml"
SCANNERS = ("gitleaks", "osv-scanner", "zizmor", "semgrep")
TIMEOUT = 600  # seconds per scanner; a timeout is a scanner-error
MAX_PR_FILES = 3000  # the pulls files API stops listing here; a capped list is a scanner-error
# Author-side configs and ignore files a scanner would load from the scanned tree. They are
# renamed in staging (and still scanned as data); findings map back to the real path.
AUTHOR_CONFIGS = {
    ".gitleaksignore", ".gitleaks.toml", "gitleaks.toml", ".semgrepignore", ".semgrep.yml",
    ".semgrep.yaml", "osv-scanner.toml", "zizmor.yml", "zizmor.yaml", ".gitignore",
}
RENAMED = ".author-copy"
LOCKFILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock",
    "poetry.lock", "Pipfile.lock", "uv.lock", "pdm.lock", "Cargo.lock",
    "go.mod", "Gemfile.lock", "composer.lock", "pubspec.lock", "mix.lock", "gradle.lockfile",
    "packages.lock.json", "renv.lock",
}
# Only the languages semgrep.yml has rules for: semgrep skips any other target, which reads as target-skipped.
CODE_EXT = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}
# hosted-scan-refused is reserved: a hosted scanner that could not run for a vendor-side reason (quota, auth,
# outage). No scanner here emits it; the lane knows it so a future one cannot read as clean or as a crash.
OUTCOMES = ("passed", "not-applicable", "findings", "scanner-error", "hosted-scan-refused")
PASSING = ("passed", "not-applicable")
# Failing states, highest precedence first. Any per-scanner status outside OUTCOMES is a scanner-error.
FAILING_PRECEDENCE = ("scanner-error", "hosted-scan-refused", "findings")


class ScanError(Exception):
    """A scanner or input failure: the outcome is scanner-error, never a silent pass."""


# ---------------------------------------------------------------- changed files and staging

def safe_rel(name):
    """A PR file name as a relative POSIX path, or None when it could escape the staging dir."""
    if not name or "\x00" in name or name.startswith("/") or "\\" in name:
        return None
    parts = PurePosixPath(name).parts
    if any(p in ("", ".", "..") for p in parts) or parts[0] == ".git":
        return None
    return PurePosixPath(*parts).as_posix()


def list_changed(api, repo, pr, head_sha):
    """Changed paths (not removed) of PR `pr` at `head_sha`, via the pulls files API."""
    files, page = [], 1
    while True:
        batch = api(f"/repos/{repo}/pulls/{pr}/files?per_page=100&page={page}")
        if not isinstance(batch, list):
            raise ScanError("pulls files API returned a non-list")
        files += batch
        if len(batch) < 100:
            break
        page += 1
    if len(files) >= MAX_PR_FILES:
        raise ScanError(f"PR lists {len(files)} files, the API cap; not every file can be scanned")
    now = api(f"/repos/{repo}/pulls/{pr}").get("head", {}).get("sha")
    if now != head_sha:
        raise ScanError(f"PR head moved to {now} while listing files for {head_sha}; re-run")
    out = []
    for f in files:
        # a removed dependency file, or one renamed away, still changes what gets installed:
        # keep its path so it is not-covered (absent at the head, so never staged)
        names = [f.get("filename")] + ([f["previous_filename"]] if f.get("previous_filename") else [])
        for i, name in enumerate(names):
            rel = safe_rel(name)
            if rel is None:
                raise ScanError(f"unsafe file name in PR: {name!r}")
            if (i == 0 and f.get("status") != "removed") or is_dependency_file(rel):
                out.append(rel)
    return sorted(set(out))


def stage(head_dir, rels, stage_dir):
    """Copy each changed regular file from the head checkout into stage_dir.

    Returns (staged paths, notes). Symlinks and non-regular files are not copied (a scanner
    would follow them out of the PR); each one is a note in the job summary.
    """
    head = Path(head_dir).resolve()
    staged, notes = [], []
    # The suffix is reserved, so a renamed file never lands on another PR file and real_path's
    # strip only ever undoes a rename (else a sibling could inherit an exact-path exception).
    reserved = [rel for rel in rels if rel.endswith(RENAMED)]
    if reserved:
        raise ScanError(f"{reserved[0]!r} ends with {RENAMED}, a suffix the scan reserves; rename the file")
    for rel in rels:
        src = head / rel
        try:
            mode = os.lstat(src).st_mode
        except FileNotFoundError:
            notes.append(f"{rel}: listed by the API but absent at the head checkout")
            continue
        # realpath differs from the literal path when any component is a symlink
        if not stat.S_ISREG(mode) or os.path.realpath(src) != str(src):
            notes.append(f"{rel}: symlink or not a regular file, not scanned")
            continue
        name = PurePosixPath(rel).name
        dest_rel = rel + RENAMED if name in AUTHOR_CONFIGS else rel
        dest = Path(stage_dir) / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest, follow_symlinks=False)
        staged.append(rel)
    return staged, notes


def gitlinks(head_dir, head_sha, rels):
    """The changed paths that are submodule pointers (git mode 160000) at head_sha: a commit id, not content,
    so no file scanner applies. Only paths that are real directories at the head checkout are asked about (a
    gitlink checks out as a directory), and the answer is head_sha's own tree, read with `git ls-tree` from the
    head checkout's object store (data, nothing executed). A failed read raises, so a pointer is never assumed."""
    head = Path(head_dir).resolve()
    asks = [rel for rel in rels
            if (head / rel).is_dir() and not (head / rel).is_symlink() and os.path.realpath(head / rel) == str(head / rel)]
    if not asks:
        return []
    try:
        p = subprocess.run(["git", "-C", str(head), "--literal-pathspecs", "ls-tree", "-z", "--full-tree", head_sha,
                            "--", *asks], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ScanError(f"git ls-tree {head_sha} at the head checkout failed: {e}") from e
    if p.returncode:
        raise ScanError(f"git ls-tree {head_sha} at the head checkout failed: {p.stderr.decode(errors='replace').strip()}")
    modes = {}
    for rec in filter(None, p.stdout.split(b"\0")):
        meta, path = rec.split(b"\t", 1)
        modes[path.decode("utf-8", "surrogateescape")] = meta.split(b" ", 1)[0]
    return [rel for rel in asks if modes.get(rel) == b"160000"]


def real_path(p, stage_dir):
    """A scanner-reported path, relative to staging, with an author-config rename undone (stage reserves the suffix)."""
    p = str(p)
    root = str(Path(stage_dir).resolve())
    for prefix in (root + "/", str(stage_dir).rstrip("/") + "/", "/src/"):
        if p.startswith(prefix):
            p = p[len(prefix):]
            break
    if p.startswith("./"):
        p = p[2:]
    return p[: -len(RENAMED)] if p.endswith(RENAMED) else p


# ---------------------------------------------------------------- scanners

def run(argv, cwd=None, ok=(0,)):
    """Run one scanner with a minimal env; returns (exit code, stdout). Raises ScanError."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("WORK_DIR", "/tmp")}
    try:
        p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise ScanError(f"{Path(argv[0]).name} timed out after {TIMEOUT}s") from None
    except OSError as e:
        raise ScanError(f"{argv[0]} could not start: {e}") from None
    if p.returncode not in ok:
        raise ScanError(f"{Path(argv[0]).name} exited {p.returncode}: {p.stderr.strip()[-500:]}")
    return p.returncode, p.stdout


def is_requirements(p):
    """A name osv-scanner 2.7.0 reads as a pip requirements file (case-sensitive), e.g. requirements-dev.txt."""
    name = PurePosixPath(p).name
    return name.endswith(".txt") and "requirements" in name


def is_dependency_file(p):
    """A lockfile or requirements file: a file osv-scanner reads dependencies from."""
    return PurePosixPath(p).name in LOCKFILES or is_requirements(p)


def applicable(scanner, staged):
    """The staged paths a scanner applies to; empty means not-applicable for that scanner."""
    if scanner == "gitleaks":
        return list(staged)  # secrets in docs are still secrets
    if scanner == "osv-scanner":
        return [p for p in staged if is_dependency_file(p)]
    if scanner == "zizmor":
        return [p for p in staged
                if fnmatch.fnmatch(p, ".github/workflows/*.y*ml")
                or PurePosixPath(p).name in ("action.yml", "action.yaml")
                or p in (".github/dependabot.yml", ".github/dependabot.yaml")]
    if scanner == "semgrep":
        return [p for p in staged if PurePosixPath(p).suffix in CODE_EXT]
    raise ValueError(scanner)


def parse_gitleaks(report, stage_dir):
    return [{"scanner": "gitleaks", "rule": f["RuleID"], "path": real_path(f["File"], stage_dir)}
            for f in report]


def parse_osv(report, stage_dir):
    out = []
    for r in report.get("results", []):
        path = real_path(r.get("source", {}).get("path", ""), stage_dir)
        for p in r.get("packages", []):
            for v in p.get("vulnerabilities", []):
                out.append({"scanner": "osv-scanner", "rule": v["id"], "path": path})
    return out


def parse_zizmor(report, stage_dir):
    return [{"scanner": "zizmor", "rule": f["ident"],
             "path": real_path(f["locations"][0]["symbolic"]["key"]["Local"]["verbatim_path"], stage_dir)}
            for f in report]


def parse_semgrep(report, stage_dir, targets):
    """Findings; a target semgrep could not parse or skipped is a finding too (fail closed)."""
    # check_id is prefixed with the config file's path; the rule id is the last segment
    out = [{"scanner": "semgrep", "rule": r["check_id"].rsplit(".", 1)[-1],
            "path": real_path(r["path"], stage_dir)}
           for r in report.get("results", [])]
    for e in report.get("errors", []):
        if not e.get("path"):
            raise ScanError(f"semgrep error: {e.get('type')} {e.get('message', '')[:300]}")
        out.append({"scanner": "semgrep", "rule": "target-error",
                    "path": real_path(e["path"], stage_dir)})
    scanned = {real_path(p, stage_dir) for p in report.get("paths", {}).get("scanned", [])}
    errored = {f["path"] for f in out if f["rule"] == "target-error"}
    for t in targets:
        if real_path(t, stage_dir) not in scanned | errored:
            out.append({"scanner": "semgrep", "rule": "target-skipped", "path": real_path(t, stage_dir)})
    return out


def scan_one(scanner, targets, cfg, stage_dir, work):
    """Run one scanner on its targets (paths relative to stage_dir); returns findings."""
    bin_dir = Path(os.environ.get("BIN_DIR", work / "bin"))
    if scanner == "gitleaks":
        report, empty = work / "gitleaks.json", work / "no-gitleaksignore"
        empty.mkdir(exist_ok=True)
        run([str(bin_dir / "gitleaks"), "dir", str(stage_dir), "--config", str(cfg / "gitleaks.toml"),
             "--gitleaks-ignore-path", str(empty), "--ignore-gitleaks-allow", "--no-banner",
             "--redact", "--report-format", "json", "--report-path", str(report), "--exit-code", "1"],
            ok=(0, 1))
        return parse_gitleaks(json.loads(report.read_text() or "[]"), stage_dir)
    if scanner == "osv-scanner":
        # --all-packages: without it a lockfile with no vulnerabilities has no result entry at all
        argv = [str(bin_dir / "osv-scanner"), "scan", "source", "--config", str(cfg / "osv-scanner.toml"),
                "--all-packages", "--format", "json"]
        for t in targets:
            argv += ["-L", str(Path(stage_dir) / t)]
        code, out = run(argv, ok=(0, 1, 128))
        report = json.loads(out) if code != 128 else {}  # 128: no input yielded a package
        read = {real_path(r.get("source", {}).get("path", ""), stage_dir)
                for r in report.get("results", []) if r.get("packages")}
        # Each input must yield packages: one OSV could not read (a missing include, a broken file)
        # exits 0 when another input in the same run had packages, so per-input is the only check.
        # shortcut: osv-scanner's parsers read files differently from pip and yarn (includes, encodings,
        # line separators, environment variables, quoting, truncation), and a partial read still yields
        # packages, so no changed dependency file is proven fully read: each one is not-covered; upgrade
        # per format when plans/2026-11-22-security-scan-osv-include-resolution.md proves it.
        return parse_osv(report, stage_dir) + [
            {"scanner": "osv-scanner", "rule": "no-packages", "path": t} for t in targets if t not in read] + [
            {"scanner": "osv-scanner", "rule": "not-covered", "path": t} for t in targets]
    if scanner == "zizmor":
        _, out = run([str(bin_dir / "zizmor"), "--no-config", "--no-ignores", "--strict-collection",
                      "--no-exit-codes", "--offline", "--min-severity", "low", "--format", "json",
                      *targets], cwd=stage_dir)
        return parse_zizmor(json.loads(out), stage_dir)
    if scanner == "semgrep":
        flags = ["scan", "--config", "/cfg/semgrep.yml", "--metrics=off", "--disable-nosem",
                 "--json", "--quiet", "--max-target-bytes", "0"]
        image = os.environ.get("SEMGREP_IMAGE")
        if image:
            argv = ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp",
                    "-e", "HOME=/tmp", "-v", f"{Path(stage_dir).resolve()}:/src:ro",
                    "-v", f"{cfg.resolve()}:/cfg:ro", "-w", "/src", image, "semgrep", *flags, *targets]
            _, out = run(argv)
        else:  # local run: SEMGREP_BIN, config read from the real path
            flags[2] = str(cfg / "semgrep.yml")
            _, out = run([os.environ["SEMGREP_BIN"], *flags, *targets], cwd=stage_dir)
        return parse_semgrep(json.loads(out), stage_dir, targets)
    raise ValueError(scanner)


# ---------------------------------------------------------------- exceptions and outcome

def load_exceptions(path, today):
    """Validated exceptions: (active, expired). A malformed file is a ScanError."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ScanError(f"exceptions.json unreadable: {e}") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("exceptions"), list):
        raise ScanError('exceptions.json must be {"version": 1, "exceptions": [...]}')
    active, expired = [], []
    for i, e in enumerate(data["exceptions"]):
        keys = ("scanner", "rule", "path", "owner", "expires", "reason")
        if not isinstance(e, dict) or set(e) != set(keys) or not all(
                isinstance(e[k], str) and e[k].strip() for k in keys):
            raise ScanError(f"exceptions[{i}] needs exactly {', '.join(keys)} as non-empty strings")
        if e["scanner"] not in SCANNERS:
            raise ScanError(f"exceptions[{i}].scanner {e['scanner']!r} is not one of {SCANNERS}")
        try:
            expires = dt.date.fromisoformat(e["expires"])
        except ValueError:
            raise ScanError(f"exceptions[{i}].expires must be YYYY-MM-DD") from None
        (active if expires >= today else expired).append(e)
    return active, expired


def _key(x):
    return x["scanner"], x["rule"], x["path"]


def apply_exceptions(findings, active):
    """(kept, excepted). An exception matches scanner, rule and path exactly."""
    key = {_key(e) for e in active}
    kept = [f for f in findings if _key(f) not in key]
    return kept, [f for f in findings if f not in kept]


def exceptions_until(excepted, active):
    """The last day every exception that suppressed a finding still applies, or None when none did.

    A key listed twice holds until its later expiry, so per key the max; across keys the min.
    """
    last = {}
    for e in active:
        last[_key(e)] = max(last.get(_key(e), e["expires"]), e["expires"])
    return min((last[_key(f)] for f in excepted), default=None)


def outcome(results):
    """Overall outcome from per-scanner results {scanner: status}; fails closed on an unknown status."""
    statuses = set(results.values())
    if statuses - set(OUTCOMES):
        return "scanner-error"
    for failing in FAILING_PRECEDENCE:
        if failing in statuses:
            return failing
    return "passed" if "passed" in statuses else "not-applicable"


HEX40, HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
PR_RE = re.compile(r"[1-9][0-9]*")
REF_RE = re.compile(r"[^\s:]+")  # git forbids space and ':' in a ref, so a valid one never forms a command
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def notice(result, tree, pr, head, base_ref, workflow, policy, until):
    assert (result in OUTCOMES and HEX40.fullmatch(tree) and PR_RE.fullmatch(pr) and HEX40.fullmatch(head)
            and REF_RE.fullmatch(base_ref) and HEX40.fullmatch(workflow) and HEX64.fullmatch(policy)
            and (until is None or DATE_RE.fullmatch(until))), (result, tree, pr, head, workflow, policy, until)
    return (f"::notice title=security-scan::outcome={result} config-tree={tree} pr={pr} head={head} "
            f"base-ref={base_ref} workflow={workflow} policy={policy} exceptions-until={until or 'none'}")


def config_tree(base_dir):
    p = subprocess.run(["git", "-C", str(base_dir), "rev-parse", f"HEAD:{CONFIG_REL}"],
                       capture_output=True, text=True, check=False)
    sha = p.stdout.strip()
    if p.returncode or len(sha) != 40:
        raise ScanError(f"cannot read the {CONFIG_REL} tree sha: {p.stderr.strip()}")
    return sha


# ---------------------------------------------------------------- main

def github_api(token):
    def api(path):
        req = urllib.request.Request("https://api.github.com" + path, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    return api


def scan(staged, cfg, stage_dir, work, today, skipped=(), absent=()):
    """Per-scanner results, findings, summary lines and exceptions_until for the staged paths.

    skipped: changed paths stage() did not copy and that are not a gone dependency file: symlinks and
    non-regular files, and any file the API lists that the checkout lacks. Each one a scanner applies to is
    not-covered for that scanner, so a changed file never reads as clean.
    absent: dependency files list_changed kept although the head checkout no longer has them (deleted or
    renamed-away lockfiles). Only the dependency scanner sees them: nothing ships at that path, so no other
    scanner has a file to leave uncovered.
    """
    active, expired = load_exceptions(cfg / "exceptions.json", today)
    results, findings, lines, used = {}, [], [], []
    for scanner in SCANNERS:
        targets = applicable(scanner, staged)
        unstaged = [{"scanner": scanner, "rule": "not-covered", "path": p}
                    for p in applicable(scanner, [*skipped, *(absent if scanner == "osv-scanner" else ())])]
        if not targets and not unstaged:
            results[scanner] = "not-applicable"
            lines.append(f"- {scanner}: not-applicable (no matching changed files)")
            continue
        try:
            # no target is an AUTHOR_CONFIGS name
            found = (scan_one(scanner, targets, cfg, stage_dir, work) if targets else []) + unstaged
        except (ScanError, KeyError, ValueError, TypeError) as e:
            results[scanner] = "scanner-error"
            lines.append(f"- {scanner}: scanner-error: {e}")
            continue
        kept, excepted = apply_exceptions(found, active)
        results[scanner] = "findings" if kept else "passed"
        lines.append(f"- {scanner}: {results[scanner]} on {len(targets) + len(unstaged)} file(s), "
                     f"{len(kept)} finding(s), {len(excepted)} excepted")
        findings += kept
        used += excepted
    for e in expired:
        lines.append(f"- expired exception (no longer applied): {e['scanner']} {e['rule']} "
                     f"{e['path']}, owner {e['owner']}, expired {e['expires']}")
    return results, findings, lines, exceptions_until(used, active)


def identity(env, api):
    """The notice's fields that do not depend on the scan, read up front; SystemExit when one is invalid.

    Messages never echo a value: a value that failed validation could be a workflow command.
    """
    pr, head_sha, wf_sha, policy = (env.get(k, "") for k in ("PR_NUMBER", "HEAD_SHA", "WORKFLOW_SHA", "POLICY"))
    for name, value, pattern in (("PR_NUMBER", pr, PR_RE), ("HEAD_SHA", head_sha, HEX40),
                                 ("WORKFLOW_SHA", wf_sha, HEX40), ("POLICY", policy, HEX64)):
        if not pattern.fullmatch(value):
            raise SystemExit(f"security-scan: {name} is missing or malformed; no notice")
    base_ref = api(f"/repos/{env['REPO']}/pulls/{pr}").get("base", {}).get("ref")
    workflow = api(f"/repos/{env['REPO']}/contents/{WORKFLOW_REL}?ref={wf_sha}").get("sha")
    if not isinstance(base_ref, str) or not REF_RE.fullmatch(base_ref):
        raise SystemExit("security-scan: the PR's base ref is missing or malformed; no notice")
    if not isinstance(workflow, str) or not HEX40.fullmatch(workflow):
        raise SystemExit(f"security-scan: no blob sha for {WORKFLOW_REL} at WORKFLOW_SHA; no notice")
    return pr, head_sha, base_ref, workflow, policy


def main():
    env = os.environ
    work = Path(env["WORK_DIR"])
    base, head, stage_dir = Path(env["BASE_DIR"]), Path(env["HEAD_DIR"]), work / "stage"
    cfg = base / CONFIG_REL
    tree = config_tree(base)  # no tree, no notice: the lane then fails closed on a missing annotation
    api = github_api(env["GITHUB_TOKEN"])
    pr, head_sha, base_ref, workflow, policy = identity(env, api)
    until = None
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        stage_dir.mkdir(parents=True, exist_ok=False)
        rels = list_changed(api, env["REPO"], pr, head_sha)
        staged, notes = stage(head, rels, stage_dir)
        pointers = gitlinks(head, head_sha, [r for r in rels if r not in staged])
        notes = [n for n in notes if n not in {f"{r}: symlink or not a regular file, not scanned" for r in pointers}]
        notes += [f"{r}: submodule pointer (gitlink), a commit id and not content, not scanned" for r in pointers]
        unstaged = [r for r in rels if r not in staged and r not in pointers]
        # only a dependency file that is gone (deleted, renamed away) is absent: nothing ships at that path.
        # Any other unstaged file (a symlink, or one the API lists that the checkout lacks) is skipped, so
        # every scanner that applies to it reports not-covered.
        absent = [r for r in unstaged if is_dependency_file(r) and not os.path.lexists(head / r)]
        results, findings, lines, until = scan(staged, cfg, stage_dir, work,
                                               dt.datetime.now(dt.timezone.utc).date(),
                                               [r for r in unstaged if r not in absent], absent)
        lines += [f"- note: {n}" for n in notes]
        result = outcome(results)
    except (ScanError, OSError, ValueError, KeyError) as e:
        result, findings, lines = "scanner-error", [], [f"- scanner-error: {e}"]
    report = [f"## Security Scan: {result}", "", f"Config tree `{tree}`", "", *lines]
    if findings:
        report += ["", "| scanner | rule | path |", "|---|---|---|"]
        report += [f"| {f['scanner']} | {f['rule']} | {f['path']!r} |" for f in findings]
    print("\n".join(report), flush=True)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as s:
            s.write("\n".join(report) + "\n")
    print(f"::{token}::", flush=True)
    print(notice(result, tree, pr, head_sha, base_ref, workflow, policy, until), flush=True)
    return 0 if result in PASSING else 1


if __name__ == "__main__":
    sys.exit(main())
