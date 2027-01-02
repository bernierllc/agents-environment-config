"""The ignored-.env guard in scripts/prune-merged-worktrees.sh must fail closed.

Two shipped defects (see plans/2026-11-16-prune-env-guard-fail-open.md):

A. Fail-open. The guard was `ls-files | grep | while ... echo | grep -q .` under `pipefail`: `grep -q`
   exits on the first hit, the loop takes SIGPIPE on its next echo, the pipeline reports failure and the
   `if` read "no unique .env", so a worktree with two or more unique ignored .env files was removed.
   A failing `git ls-files` also read as "nothing to keep".
B. Symlink exemption. Every `.env*` symlink was exempt without looking at its target, so
   `.env -> only-copy` (an ignored file that exists only in the worktree) was deleted with the worktree.

These tests run the real script against a real git repo with a stub `gh`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune-merged-worktrees.sh"
BRANCH = "feat/x"


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


class Fixture:
    def __init__(self, root: Path, repo: Path, wt: Path, sha: str, bindir: Path) -> None:
        self.root, self.repo, self.wt, self.sha, self.bindir = root, repo, wt, sha, bindir

    def run(self, dry: bool = True) -> str:
        env = {
            **os.environ,
            "PATH": f"{self.bindir}{os.pathsep}{os.environ['PATH']}",
            "PROJECTS_ROOT": str(self.root),
            "DRY_RUN": "1" if dry else "0",
            "GH_MERGED": f"{BRANCH} {self.sha}",
        }
        proc = subprocess.run(
            ["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=120
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return proc.stdout

    def verdict(self, dry: bool = True) -> str:
        """The first word printed for the worktree: keep | would | removed."""
        for line in self.run(dry).splitlines():
            if str(self.wt) in line:
                return line.split()[0]
        raise AssertionError("script printed nothing for the worktree")


@pytest.fixture
def fx(tmp_path: Path) -> Fixture:
    base = tmp_path.resolve()  # git prints realpaths; /var is a symlink to /private/var on macOS
    root = base / "projects"
    repo = root / "proj"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".env*\nonly-copy\n")
    (repo / ".env.example").write_text("EXAMPLE=1\n")
    # .env.example is tracked despite the ignore pattern
    _git(repo, "add", "-f", ".gitignore", ".env.example")
    _git(repo, "commit", "-q", "-m", "init")
    wt = base / "wt"
    _git(repo, "worktree", "add", "-q", "-b", BRANCH, str(wt))
    # a merged PR implies the branch had commits of its own
    _git(wt, "commit", "-q", "--allow-empty", "-m", "work")
    sha = _git(wt, "rev-parse", "HEAD")

    bindir = base / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text('#!/bin/bash\ncase "$*" in *"api rate_limit"*) echo "5000 2000-01-01T00:00:00Z";; *"--state merged"*) echo "$GH_MERGED";; *"repo view"*) echo main;; esac\nexit 0\n')
    gh.chmod(0o755)
    return Fixture(root, repo, wt, sha, bindir)


def _unique_envs(wt: Path, n: int) -> None:
    for i in range(n):
        (wt / f".env.unique{i}").write_text(f"SECRET={i}\n")


@pytest.mark.parametrize("n", [1, 2, 50])
def test_unique_ignored_envs_keep_the_worktree(fx: Fixture, n: int) -> None:
    # n >= 2 hit the SIGPIPE race: grep -q closed the pipe early and the guard read "nothing unique"
    _unique_envs(fx.wt, n)
    assert fx.verdict() == "keep"
    assert "holds ignored .env files" in fx.run()


def test_non_ascii_env_name_is_not_c_quoted_away(fx: Fixture) -> None:
    # without ls-files -z git prints ".env.\303\251" in quotes, which names no file, so the guard saw nothing to keep
    (fx.wt / ".env.é").write_text("SECRET=only-copy\n")
    assert fx.verdict() == "keep"
    assert "holds ignored .env files" in fx.run()


def test_env_identical_to_primary_copy_is_removable(fx: Fixture) -> None:
    (fx.repo / ".env").write_text("SAME=1\n")
    (fx.wt / ".env").write_text("SAME=1\n")
    assert fx.verdict() == "would"


def test_primary_env_linking_back_into_the_worktree_is_not_an_independent_copy(fx: Fixture) -> None:
    # cmp follows the link and compares the file with itself: removal would delete the only copy
    (fx.wt / ".env").write_text("PRECIOUS=1\n")
    (fx.repo / ".env").symlink_to(fx.wt / ".env")
    assert fx.verdict() == "keep"
    assert fx.verdict(dry=False) == "keep"
    assert (fx.wt / ".env").read_text() == "PRECIOUS=1\n"


def test_primary_directory_linking_back_into_the_worktree_is_not_an_independent_copy(fx: Fixture) -> None:
    (fx.wt / "sub").mkdir()
    (fx.wt / "sub" / ".env").write_text("PRECIOUS=1\n")
    (fx.repo / "sub").symlink_to(fx.wt / "sub")
    assert fx.verdict() == "keep"
    assert fx.verdict(dry=False) == "keep"
    assert (fx.wt / "sub" / ".env").read_text() == "PRECIOUS=1\n"


def test_primary_directory_linking_outside_the_primary_is_not_an_independent_copy(fx: Fixture) -> None:
    other = fx.root.parent / "elsewhere"
    (other / "sub").mkdir(parents=True)
    (other / "sub" / ".env").write_text("SAME=1\n")
    (fx.repo / "sub").symlink_to(other / "sub")
    (fx.wt / "sub").mkdir()
    (fx.wt / "sub" / ".env").write_text("SAME=1\n")
    assert fx.verdict() == "keep"


def test_primary_copy_inside_a_sibling_worktree_is_not_an_independent_copy(fx: Fixture) -> None:
    # two merged worktrees under primary/.worktrees; a's copy "lives" in b via a primary link, and b is pruned too
    (fx.repo / ".gitignore").write_text(".env*\nonly-copy\n.worktrees/\n")
    shas = {}
    for name in ("a", "b"):
        wt = fx.repo / ".worktrees" / name
        _git(fx.repo, "worktree", "add", "-q", "-b", f"br-{name}", str(wt))
        shas[name] = _git(wt, "rev-parse", "HEAD")
    a, b = fx.repo / ".worktrees" / "a", fx.repo / ".worktrees" / "b"
    (a / ".env.d").mkdir()
    (a / ".env.d" / "config").write_text("SAME=1\n")
    (b / "only-copy").mkdir()
    (b / "only-copy" / "config").write_text("SAME=1\n")
    (fx.repo / ".env.d").symlink_to(b / "only-copy")
    merged = "\\n".join(f"br-{n} {s}" for n, s in shas.items())
    env = {
        **os.environ,
        "PATH": f"{fx.bindir}{os.pathsep}{os.environ['PATH']}",
        "PROJECTS_ROOT": str(fx.root),
        "DRY_RUN": "0",
        "GH_MERGED": merged.replace("\\n", "\n"),
    }
    subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=120, check=True)
    assert (a / ".env.d" / "config").read_text() == "SAME=1\n"  # a survives: its only other copy was in b


def test_primary_env_that_is_the_same_file_is_not_an_independent_copy(fx: Fixture) -> None:
    # a hard link stands in for a bind mount: same device and inode, different paths, no symlink anywhere
    (fx.wt / ".env").write_text("PRECIOUS=1\n")
    os.link(fx.wt / ".env", fx.repo / ".env")
    assert fx.verdict() == "keep"


def test_primary_copy_inside_a_plain_nested_checkout_is_not_an_independent_copy(fx: Fixture) -> None:
    # no links at all: worktree b lives at primary/.env.d/wt, so a's "primary copy" is b's file, and b is pruned too
    shas = {}
    paths = {"a": fx.repo / ".aaa", "b": fx.repo / ".env.d" / "wt"}
    for name, wt in paths.items():
        _git(fx.repo, "worktree", "add", "-q", "-b", f"br-{name}", str(wt))
        shas[name] = _git(wt, "rev-parse", "HEAD")
    (paths["a"] / ".env.d" / "wt").mkdir(parents=True)
    (paths["a"] / ".env.d" / "wt" / "only-copy").write_text("SAME=1\n")
    (paths["b"] / "only-copy").write_text("SAME=1\n")
    env = {
        **os.environ,
        "PATH": f"{fx.bindir}{os.pathsep}{os.environ['PATH']}",
        "PROJECTS_ROOT": str(fx.root),
        "DRY_RUN": "0",
        "GH_MERGED": "\n".join(f"br-{n} {s}" for n, s in shas.items()),
    }
    subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=120, check=True)
    assert (paths["a"] / ".env.d" / "wt" / "only-copy").read_text() == "SAME=1\n"


def test_identical_primary_copy_still_counts_when_the_worktree_sits_inside_the_primary(fx: Fixture) -> None:
    inner = fx.repo / ".worktrees" / "inner"
    _git(fx.repo, "worktree", "add", "-q", "-b", "inner-branch", str(inner))
    _git(inner, "commit", "-q", "--allow-empty", "-m", "work")
    (fx.repo / ".env").write_text("SAME=1\n")
    (inner / ".env").write_text("SAME=1\n")
    env = {"GH_MERGED": f"inner-branch {_git(inner, 'rev-parse', 'HEAD')}"}
    out = subprocess.run(
        ["/bin/bash", str(SCRIPT)], capture_output=True, text=True, timeout=120,
        env={**os.environ, "PATH": f"{fx.bindir}{os.pathsep}{os.environ['PATH']}",
             "PROJECTS_ROOT": str(fx.root), "DRY_RUN": "1", **env},
    ).stdout
    assert any(str(inner) in line and line.startswith("would") for line in out.splitlines()), out


def test_one_differing_env_among_identical_ones_keeps(fx: Fixture) -> None:
    (fx.repo / ".env").write_text("SAME=1\n")
    (fx.wt / ".env").write_text("SAME=1\n")
    _unique_envs(fx.wt, 3)
    assert fx.verdict() == "keep"


def test_symlink_to_ignored_file_in_worktree_keeps_and_survives_a_real_run(fx: Fixture) -> None:
    (fx.wt / "only-copy").write_text("PRECIOUS=1\n")
    (fx.wt / ".env").symlink_to("only-copy")
    assert fx.verdict() == "keep"
    assert fx.verdict(dry=False) == "keep"
    assert (fx.wt / "only-copy").read_text() == "PRECIOUS=1\n"


def test_symlink_to_tracked_file_in_worktree_keeps(fx: Fixture) -> None:
    # links are never resolved (resolving them kept producing data-loss holes); a false keep only costs disk
    (fx.wt / ".env").symlink_to(".env.example")
    assert fx.verdict() == "keep"
    assert "holds a .env symlink" in fx.run()


def _commit_in_wt(fx: Fixture, *paths: str) -> None:
    _git(fx.wt, "add", "-f", *paths)
    _git(fx.wt, "commit", "-q", "-m", "track")
    fx.sha = _git(fx.wt, "rev-parse", "HEAD")


def _exclude(fx: Fixture, *patterns: str) -> None:
    # info/exclude is shared by the worktrees and leaves the tracked .gitignore (and so the clean status) alone
    with (fx.repo / ".git" / "info" / "exclude").open("a") as f:
        f.write("\n".join(patterns) + "\n")


def test_symlink_target_with_glob_chars_is_not_matched_as_a_pathspec(fx: Fixture) -> None:
    _exclude(fx, "only-copy*")
    (fx.wt / "only-copy1").write_text("tracked\n")
    _commit_in_wt(fx, "only-copy1")
    (fx.wt / "only-copy[1]").write_text("PRECIOUS=1\n")  # ignored; a glob would match the tracked only-copy1
    (fx.wt / ".env").symlink_to("only-copy[1]")
    assert fx.verdict() == "keep"


def test_symlink_to_directory_holding_ignored_files_keeps(fx: Fixture) -> None:
    _exclude(fx, "secrets/prod.txt")
    (fx.wt / "secrets").mkdir()
    (fx.wt / "secrets" / "README").write_text("tracked\n")
    _commit_in_wt(fx, "secrets/README")
    (fx.wt / "secrets" / "prod.txt").write_text("PRECIOUS=1\n")
    (fx.wt / ".env.d").symlink_to("secrets")
    assert fx.verdict() == "keep"


def test_symlink_to_target_outside_worktree_keeps(fx: Fixture) -> None:
    outside = fx.repo / ".env"
    outside.write_text("PRIMARY=1\n")
    (fx.wt / ".env").symlink_to(outside)
    assert fx.verdict() == "keep"


def test_tracked_env_symlink_to_an_ignored_target_keeps(fx: Fixture) -> None:
    # git's ignored-file inventory never lists a tracked link, so an inventory-based guard skipped it and its target
    (fx.wt / "only-copy").write_text("PRECIOUS=1\n")
    (fx.wt / ".env").symlink_to("only-copy")
    _commit_in_wt(fx, ".env")
    assert fx.verdict() == "keep"


def test_symlink_target_ending_in_a_newline_keeps(fx: Fixture) -> None:
    # command substitution strips a trailing newline, so a resolved target could name a different (tracked) file
    _exclude(fx, "safe?")
    (fx.wt / "safe").write_text("tracked\n")
    _commit_in_wt(fx, "safe")
    (fx.wt / "safe\n").write_text("PRECIOUS=1\n")
    (fx.wt / ".env").symlink_to("safe\n")
    assert fx.verdict() == "keep"


def test_unreadable_ignored_directory_keeps_the_worktree(fx: Fixture) -> None:
    # git ls-files exits 0 past a directory it cannot read; find does not
    _exclude(fx, "zzhidden/", "data-dir/")
    (fx.wt / "data-dir").mkdir()
    (fx.wt / "data-dir" / "data").write_text("PRECIOUS=1\n")
    hidden = fx.wt / "zzhidden"
    hidden.mkdir()
    (hidden / ".env").symlink_to("../data-dir/data")
    hidden.chmod(0)
    try:
        assert fx.verdict() == "keep"
    finally:
        hidden.chmod(0o755)


def test_dangling_symlink_keeps_the_worktree(fx: Fixture) -> None:
    # not provably dangling (see the unsearchable-directory test below), so it fails closed
    (fx.wt / ".env").symlink_to("does-not-exist")
    assert fx.verdict() == "keep"


def test_symlink_through_an_unsearchable_directory_back_into_the_worktree_keeps(fx: Fixture) -> None:
    (fx.wt / "only-copy").write_text("PRECIOUS=1\n")
    gate = fx.wt.parent / "ext" / "gate"
    gate.mkdir(parents=True)
    (gate / "target").symlink_to(fx.wt / "only-copy")
    (fx.wt / ".env").symlink_to(gate / "target")
    gate.chmod(0)  # `test -e` and realpath now fail although the data is live
    try:
        assert fx.verdict() == "keep"
    finally:
        gate.chmod(0o755)


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_tracked_env_with_hidden_changes_keeps_the_worktree(fx: Fixture, flag: str) -> None:
    # these index flags make `git status` read clean although the file holds unique contents
    (fx.wt / ".env.example").write_text("SECRET=only-copy\n")
    _git(fx.wt, "update-index", flag, ".env.example")
    assert _git(fx.wt, "status", "--porcelain") == ""
    assert fx.verdict() == "keep"
    assert fx.verdict(dry=False) == "keep"
    assert (fx.wt / ".env.example").read_text() == "SECRET=only-copy\n"


def _attributes(fx: Fixture, line: str) -> None:
    # info/attributes is shared by the worktrees and leaves the tracked tree (and its clean status) alone
    with (fx.repo / ".git" / "info" / "attributes").open("a") as f:
        f.write(line + "\n")


def test_clean_filter_cannot_make_different_bytes_look_committed(fx: Fixture) -> None:
    # hash-object applies clean filters: this one drops the SECRET line, so the filtered hash equals HEAD's blob
    _git(fx.repo, "config", "filter.redact.clean", "sed '/^SECRET=/d'")
    _attributes(fx, ".env.example filter=redact")
    (fx.wt / ".env.example").write_text("EXAMPLE=1\nSECRET=unique-local-only\n")
    _git(fx.wt, "update-index", "--skip-worktree", ".env.example")  # status trusts the index: reads clean
    assert _git(fx.wt, "status", "--porcelain") == ""
    assert fx.verdict() == "keep"
    assert fx.verdict(dry=False) == "keep"
    assert "SECRET=unique-local-only" in (fx.wt / ".env.example").read_text()


def test_eol_conversion_cannot_make_different_bytes_look_committed(fx: Fixture) -> None:
    _attributes(fx, ".env.example text")
    (fx.wt / ".env.example").write_bytes(b"EXAMPLE=1\r\n")  # normalizes to the committed LF blob
    _git(fx.wt, "update-index", "--skip-worktree", ".env.example")  # status trusts the index: reads clean
    assert _git(fx.wt, "status", "--porcelain") == ""
    assert fx.verdict() == "keep"


def _failing_env_scan(fx: Fixture, printed: str) -> None:
    """A `find` first on PATH that prints `printed` and exits 1 for the guard's -print0 scan only."""
    real_find = shutil.which("find")
    assert real_find
    shim = fx.bindir / "find"
    shim.write_text(
        "#!/bin/bash\n"
        f'for a in "$@"; do [ "$a" = -print0 ] && {{ printf "{printed}"; exit 1; }}; done\n'
        f'exec "{real_find}" "$@"\n'
    )
    shim.chmod(0o755)


def test_env_scan_failure_after_a_half_written_name_keeps_the_worktree(fx: Fixture) -> None:
    """The failure sentinel must not be swallowed as the end of an unfinished name."""
    _failing_env_scan(fx, "./.env.example")  # tracked, so only the sentinel can keep the tree
    out = fx.run()
    line = next(ln for ln in out.splitlines() if str(fx.wt) in ln)
    assert line.startswith("keep"), out
    assert "could not scan for .env files" in line, line


def test_env_scan_failure_with_no_output_keeps_the_worktree(fx: Fixture) -> None:
    _failing_env_scan(fx, "")
    out = fx.run()
    line = next(ln for ln in out.splitlines() if str(fx.wt) in ln)
    assert line.startswith("keep"), out
    assert "could not scan for .env files" in line, line
