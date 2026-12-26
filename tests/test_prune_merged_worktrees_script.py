"""scripts/prune-merged-worktrees.sh against real git repos: which worktrees go,
which stay, and when node_modules is stripped. `gh` is the only fake (third party).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune-merged-worktrees.sh"
NET = "https://example.invalid/"
OLD = time.time() - 10 * 86400  # 10 days ago: past both the remove and the strip thresholds


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def age(worktree: Path) -> None:
    """Make git's view of the worktree 10 days old (what idle_hours reads)."""
    gd = Path(git(worktree, "rev-parse", "--absolute-git-dir"))
    for f in (gd / "index", gd / "HEAD", gd / "logs" / "HEAD"):
        if f.exists():
            os.utime(f, (OLD, OLD))


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    # https://example.invalid/<x> reaches <tmp_path>/<x>: submodule remotes look like network remotes (a local path
    # never proves a push) while staying on disk. Set for the tests' own git calls and the script alike.
    cfg = tmp_path / "gitconfig"
    cfg.write_text(f'[url "file://{tmp_path}/"]\n\tinsteadOf = {NET}\n[protocol "file"]\n\tallow = always\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    root = tmp_path / "projects"
    remote = tmp_path / "remote.git"
    repo = root / "app"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text("node_modules/\n.env\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text(
        '#!/bin/bash\ncase "$*" in *"--state merged"*) cat "$FAKE_GH_MERGED";; *"--state open"*) cat "$FAKE_GH_OPEN";; esac\n'
    )
    (bindir / "gh").chmod(0o755)
    merged, open_ = tmp_path / "merged.txt", tmp_path / "open.txt"
    merged.write_text("")
    open_.write_text("")
    run_env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "PROJECTS_ROOT": str(root),
        "FAKE_GH_MERGED": str(merged),
        "FAKE_GH_OPEN": str(open_),
        "PRUNE_QUARANTINE_DIR": str(tmp_path / "quarantine"),
        "LOW_DISK_GB": "0",  # never take the low-disk path (it would run cleanup and notify)
    }
    return {"repo": repo, "merged": merged, "open": open_, "env": run_env}


def add_worktree(repo: Path, name: str, *, push: bool, commit: bool = True, detach: bool = False) -> Path:
    wt = repo / ".worktrees" / name
    git(repo, "worktree", "add", "-q", *(["--detach"] if detach else ["-b", name]), str(wt), "main")
    if commit:
        (wt / f"{name}.txt").write_text(name)
        git(wt, "add", ".")
        git(wt, "commit", "-qm", name)
    if push:
        git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
        git(repo, "fetch", "-q", "origin")
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("x")
    return wt


def run(env: dict, **extra: str) -> str:
    # /bin/bash: the bash macOS ships (3.2) is the one the script must run under
    r = subprocess.run(["/bin/bash", str(SCRIPT)], env={**env["env"], **extra}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_pushed_idle_clean_worktree_is_removed_with_its_branch(env):
    wt = add_worktree(env["repo"], "review-x", push=True)
    age(wt)
    out = run(env)
    assert not wt.exists(), out
    assert "review-x" not in git(env["repo"], "branch", "--list", "review-x")


def test_pushed_detached_worktree_is_removed(env):
    wt = add_worktree(env["repo"], "det", push=True, detach=True)
    age(wt)
    run(env)
    assert not wt.exists()


def test_recently_touched_pushed_worktree_is_kept(env):
    wt = add_worktree(env["repo"], "fresh", push=True)
    out = run(env)
    assert wt.exists() and (wt / "node_modules").exists(), out


def test_unpushed_commits_keep_the_worktree_but_strip_node_modules(env):
    wt = add_worktree(env["repo"], "local", push=False)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert not (wt / "node_modules").exists()
    assert "stripped" in out


def test_open_pr_branch_is_kept_and_stripped(env):
    wt = add_worktree(env["repo"], "feat-open", push=True)
    env["open"].write_text(f"feat-open {git(wt, 'rev-parse', 'HEAD')}\n")
    age(wt)
    run(env)
    assert wt.exists() and not (wt / "node_modules").exists()


def test_dirty_worktree_is_kept(env):
    wt = add_worktree(env["repo"], "dirty", push=True)
    (wt / "dirty.txt").write_text("edited")
    age(wt)
    run(env)
    assert (wt / "dirty.txt").read_text() == "edited"


def test_own_env_file_keeps_the_worktree(env):
    wt = add_worktree(env["repo"], "envy", push=True)
    (wt / ".env").write_text("SECRET=1\n")
    age(wt)
    out = run(env)
    assert wt.exists() and "holds ignored .env" in out


def test_merged_exact_head_is_removed_even_when_recent(env):
    wt = add_worktree(env["repo"], "done", push=True)
    env["merged"].write_text(f"done {git(wt, 'rev-parse', 'HEAD')}\n")
    run(env)
    assert not wt.exists()


def test_worktree_with_a_process_inside_is_left_alone(env):
    wt = add_worktree(env["repo"], "busy", push=True)
    age(wt)
    proc = subprocess.Popen(["sleep", "30"], cwd=wt)
    try:
        out = run(env)
    finally:
        proc.kill()
    assert wt.exists() and (wt / "node_modules").exists(), out
    assert "a process is running inside it" in out


def test_dry_run_changes_nothing(env):
    wt = add_worktree(env["repo"], "dry", push=True)
    age(wt)
    out = run(env, DRY_RUN="1")
    assert wt.exists() and (wt / "node_modules").exists()
    assert "would" in out


def test_status_check_does_not_reset_idleness(env):
    """git status would rewrite the index and make every worktree look fresh."""
    wt = add_worktree(env["repo"], "stale", push=False)
    age(wt)
    gd = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    run(env, STRIP_IDLE_DAYS="99")
    assert (gd / "index").stat().st_mtime == pytest.approx(OLD, abs=2)


# Tools the script needs; a PATH holding only these simulates a machine without gh, lsof or osascript.
BASE_TOOLS = (
    "bash git awk sed sort df date stat du cut find rm wc id grep cmp dirname readlink tail cat ls"
).split()


def minimal_path(tmp: Path, *extra: str) -> str:
    import shutil

    d = tmp / "minbin"
    d.mkdir(exist_ok=True)
    for tool in (*BASE_TOOLS, *extra):
        src = shutil.which(tool)
        if src and not (d / tool).exists():
            (d / tool).symlink_to(src)
    return str(d)


def test_without_gh_nothing_is_removed_but_idle_node_modules_are_stripped(env, tmp_path):
    wt = add_worktree(env["repo"], "nogh", push=True)
    age(wt)
    out = run(env, PATH=minimal_path(tmp_path, "lsof"))
    assert wt.exists() and not (wt / "node_modules").exists(), out
    assert "gh not found" in out


@pytest.mark.skipif(Path("/proc/self").exists(), reason="/proc is the fallback when lsof is missing")
def test_without_lsof_or_proc_nothing_is_touched(env, tmp_path):
    wt = add_worktree(env["repo"], "blind", push=True)
    age(wt)
    out = run(env, PATH=f"{env['env']['PATH'].split(':')[0]}:{minimal_path(tmp_path)}")
    assert wt.exists() and (wt / "node_modules").exists(), out
    assert "cannot tell which worktrees are in use" in out


def test_low_disk_runs_cleanup_only_when_opted_in(env, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "prune-merged-worktrees.sh").write_text(SCRIPT.read_text())
    marker = tmp_path / "cleanup-ran"
    (scripts / "cleanup-hung-processes.sh").write_text(f"#!/bin/bash\n: > {marker}\n")
    (scripts / "cleanup-hung-processes.sh").chmod(0o755)
    path = f"{env['env']['PATH'].split(':')[0]}:{minimal_path(tmp_path, 'lsof')}"  # fake gh, no osascript
    for opt_in, expect in (("0", False), ("1", True)):
        r = subprocess.run(
            ["bash", str(scripts / "prune-merged-worktrees.sh")],
            env={**env["env"], "PATH": path, "LOW_DISK_GB": "999999999", "LOW_DISK_CLEANUP": opt_in},
            capture_output=True, text=True, timeout=60,
        )
        assert r.returncode == 0, r.stderr
        assert marker.exists() is expect, r.stdout
    (scripts / "cleanup-hung-processes.sh").write_text("#!/bin/bash\nexit 3\n")
    r = subprocess.run(
        ["bash", str(scripts / "prune-merged-worktrees.sh")],
        env={**env["env"], "PATH": path, "LOW_DISK_GB": "999999999", "LOW_DISK_CLEANUP": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 3, r.stdout


def test_tracked_files_inside_node_modules_are_never_stripped(env):
    wt = add_worktree(env["repo"], "vendored", push=False)
    (wt / "node_modules" / "patched.js").write_text("ours")
    git(wt, "add", "-f", "node_modules/patched.js")
    git(wt, "commit", "-qm", "vendor a patched module")
    (wt / "node_modules" / "patched.js").write_text("uncommitted edit")
    age(wt)
    out = run(env)
    assert (wt / "node_modules" / "patched.js").read_text() == "uncommitted edit", out


def test_worktree_holding_a_nested_checkout_is_kept(env):
    outer = add_worktree(env["repo"], "outer", push=True)
    git(env["repo"], "worktree", "add", "-q", "-b", "inner", str(outer / "nested"), "main")
    (outer / "nested" / "wip.txt").write_text("uncommitted")
    (outer / ".gitignore").write_text("node_modules/\n.env\nnested/\n")
    git(outer, "add", ".gitignore")
    git(outer, "commit", "-qm", "ignore nested")
    git(outer, "push", "-q", "origin", "HEAD:refs/heads/outer")
    git(env["repo"], "fetch", "-q", "origin")
    age(outer)
    out = run(env)
    assert (outer / "nested" / "wip.txt").read_text() == "uncommitted", out
    assert "nested worktree" in out


def with_submodule(env, tmp_path: Path, name: str) -> tuple[Path, Path]:
    """A worktree whose branch carries a pushed submodule `lib`, initialised: (worktree, its lib checkout)."""
    lib_remote, lib = tmp_path / "lib.git", tmp_path / "lib-src"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(lib_remote)], check=True)
    lib.mkdir()
    git(lib, "init", "-q", "-b", "main")
    git(lib, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "lib")
    git(lib, "push", "-q", str(lib_remote), "main")
    wt = add_worktree(env["repo"], name, push=False, commit=False)
    git(wt, "submodule", "add", "-q", NET + "lib.git", "lib")
    git(wt, "commit", "-qm", "add lib")
    git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
    git(env["repo"], "fetch", "-q", "origin")
    sub = wt / "lib"
    git(sub, "config", "user.email", "t@example.com")
    git(sub, "config", "user.name", "t")
    return wt, sub


def test_worktree_whose_submodules_are_clean_and_pushed_is_removed(env, tmp_path):
    wt, _ = with_submodule(env, tmp_path, "subclean")
    age(wt)
    out = run(env)
    assert not wt.exists(), out
    assert "removed" in out


def record_submodule(env, wt: Path, name: str) -> None:
    """The superproject records (and pushes) the submodule's current commit, so the outer worktree is clean again."""
    git(wt, "add", "lib")
    git(wt, "commit", "-qm", "bump lib")
    git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
    git(env["repo"], "fetch", "-q", "origin")


# Each state is invisible to the outer worktree's own status (or made so), so only the submodule check can keep it:
# a linked worktree's submodule repo lives in that worktree's git dir and `worktree remove --force` deletes all of it.
@pytest.mark.parametrize("state, reason", [
    ("moved", "submodule lib is not at the recorded commit"),
    ("unpushed", "submodule lib has a commit no live remote branch contains"),
    ("hidden_untracked", "submodule lib has uncommitted changes or untracked files"),
    ("stash", "submodule lib has a stash"),
    ("local_branch", "submodule lib has a commit no live remote branch contains"),
    ("stale_remote_ref", "submodule lib has a commit no live remote branch contains"),
    ("foreign_clone", "lib is a separate clone or worktree"),
    ("tag", "submodule lib has a commit no live remote branch contains"),
    ("linked_worktree", "submodule lib has other worktrees"),
    ("local_remote", "submodule lib has a commit no live remote branch contains"),
    ("deinit", "submodule repo old has a commit no live remote branch contains"),
])
def test_worktree_with_an_unsafe_submodule_is_kept(env, tmp_path, state, reason):
    name = f"sub{state.replace('_', '')}"
    wt, sub = with_submodule(env, tmp_path, name)
    lib_remote = tmp_path / "lib.git"
    if state == "moved":  # ignore=all hides the moved gitlink from the outer status
        git(wt, "config", "submodule.lib.ignore", "all")
        git(sub, "commit", "-q", "--allow-empty", "-m", "local only")
    elif state == "unpushed":
        git(sub, "commit", "-q", "--allow-empty", "-m", "local only")
        record_submodule(env, wt, name)
    elif state == "hidden_untracked":  # ignore=all hides it from the outer status, showUntrackedFiles=no from a plain one
        git(wt, "config", "submodule.lib.ignore", "all")
        git(sub, "config", "status.showUntrackedFiles", "no")
        (sub / "notes.txt").write_text("uncommitted")
    elif state == "stash":
        (sub / "f.txt").write_text("work")
        git(sub, "add", "f.txt")
        git(sub, "stash", "-q")
    elif state == "local_branch":
        git(sub, "checkout", "-qb", "side")
        git(sub, "commit", "-q", "--allow-empty", "-m", "side only")
        git(sub, "checkout", "-q", "-")
    elif state == "stale_remote_ref":  # pushed, recorded, then the branch is deleted remotely (a squash-merge cleanup)
        git(sub, "commit", "-q", "--allow-empty", "-m", "feat")
        git(sub, "push", "-q", "origin", "HEAD:refs/heads/feat")
        record_submodule(env, wt, name)
        subprocess.run(["git", "-C", str(lib_remote), "update-ref", "-d", "refs/heads/feat"], check=True)
        assert git(sub, "branch", "-r", "--contains", "HEAD")  # the stale origin/feat still claims it
    elif state == "foreign_clone":  # a plain clone at the submodule path, at the recorded commit
        head = git(sub, "rev-parse", "HEAD")
        shutil.rmtree(sub)
        subprocess.run(["git", "clone", "-q", str(lib_remote), str(sub)], check=True)
        git(sub, "checkout", "-q", head)
    elif state == "tag":  # an annotated tag is the only ref left on an unpushed commit
        git(sub, "commit", "-q", "--allow-empty", "-m", "tagged only")
        git(sub, "tag", "-a", "v9", "-m", "v9")
        git(sub, "reset", "-q", "--hard", "HEAD~1")
    elif state == "linked_worktree":  # its HEAD lives in modules/lib/worktrees/, invisible to the submodule checkout
        git(sub, "worktree", "add", "-q", "--detach", str(tmp_path / "elsewhere"))
        git(tmp_path / "elsewhere", "commit", "-q", "--allow-empty", "-m", "elsewhere only")
    elif state == "local_remote":  # a local path remote proves nothing, even one that really holds the commit
        subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "mirror.git")], check=True)
        git(sub, "remote", "add", "mirror", str(tmp_path / "mirror.git"))
        git(sub, "checkout", "-qb", "side")
        git(sub, "commit", "-q", "--allow-empty", "-m", "side only")
        git(sub, "push", "-q", "mirror", "side")
        git(sub, "checkout", "-q", "-")
    elif state == "deinit":  # a second submodule with an unpushed branch, deinitialised: its repo stays in modules/
        git(wt, "submodule", "add", "-q", NET + "lib.git", "old")
        git(wt / "old", "config", "user.email", "t@example.com")
        git(wt / "old", "config", "user.name", "t")
        git(wt / "old", "checkout", "-q", "-b", "mywork")
        git(wt / "old", "commit", "-q", "--allow-empty", "-m", "unpushed")
        git(wt, "add", "old")
        git(wt, "commit", "-q", "-m", "add old")
        git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
        git(env["repo"], "fetch", "-q", "origin")
        git(wt, "submodule", "deinit", "-q", "-f", "old")
    age(wt)
    out = run(env)
    assert wt.exists() and (sub / ".git").exists(), out
    assert reason in out, out


def test_a_submodule_branch_behind_a_live_tip_is_removed(env, tmp_path):
    """The recorded commit need not be a tip: reachable from one the remote advertises is pushed."""
    wt, sub = with_submodule(env, tmp_path, "subbehind")
    lib = tmp_path / "lib-src"
    git(lib, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "later")
    git(lib, "push", "-q", str(tmp_path / "lib.git"), "main")
    git(sub, "fetch", "-q", "origin")
    age(wt)
    out = run(env)
    assert not wt.exists(), out


def test_a_submodule_commit_pushed_elsewhere_and_built_on_is_removed_without_a_prior_fetch(env, tmp_path):
    """The remote's tip is not in the submodule repo yet: the script fetches it before deciding."""
    wt, sub = with_submodule(env, tmp_path, "submoved")
    git(sub, "commit", "-q", "--allow-empty", "-m", "mine")
    record_submodule(env, wt, "submoved")
    lib = tmp_path / "lib-src"
    git(lib, "fetch", "-q", str(sub), "HEAD")
    git(lib, "merge", "-q", "--ff-only", "FETCH_HEAD")
    git(lib, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "later")
    git(lib, "push", "-q", str(tmp_path / "lib.git"), "main")
    age(wt)
    out = run(env)
    assert not wt.exists(), out


@pytest.mark.parametrize("setup", ["first_url_is_self", "set_url_add"])
def test_a_remote_with_a_local_url_among_several_proves_nothing(env, tmp_path, setup):
    """git reads a remote's first URL; `config --get` returns the last. Any local URL disqualifies the remote."""
    name = "submulti" + setup.replace("_", "")
    wt, sub = with_submodule(env, tmp_path, name)
    gd = git(sub, "rev-parse", "--absolute-git-dir")
    if setup == "first_url_is_self":
        git(sub, "config", "--unset-all", "remote.origin.url")
        git(sub, "config", "--add", "remote.origin.url", gd)
        git(sub, "config", "--add", "remote.origin.url", NET + "lib.git")
    else:  # created on a local path, then a network URL added: a usual push-to-several setup
        git(sub, "remote", "add", "backup", gd)
        git(sub, "remote", "set-url", "--add", "backup", NET + "lib.git")
        git(sub, "remote", "remove", "origin")
    git(sub, "commit", "-q", "--allow-empty", "-m", "recorded but never pushed")
    record_submodule(env, wt, name)
    age(wt)
    out = run(env)
    assert wt.exists() and (sub / ".git").exists(), out
    assert "submodule lib has a commit no live remote branch contains" in out, out


def test_a_submodule_branch_named_config_is_not_taken_for_a_module_repo(env, tmp_path):
    wt, sub = with_submodule(env, tmp_path, "subcfg")
    git(sub, "branch", "config")  # refs/heads/config: a file named config inside modules/lib
    age(wt)
    out = run(env)
    assert not wt.exists(), out


def test_main_checkout_is_never_stripped_through_a_symlinked_root(env, tmp_path):
    (env["repo"] / "node_modules" / "pkg").mkdir(parents=True)
    wt = add_worktree(env["repo"], "linked", push=False)
    age(wt)
    gd = env["repo"] / ".git"
    for f in (gd / "index", gd / "HEAD", gd / "logs" / "HEAD"):
        if f.exists():
            os.utime(f, (OLD, OLD))
    link = tmp_path / "projects-link"
    link.symlink_to(env["repo"].parent)
    out = run(env, PROJECTS_ROOT=str(link))
    assert (env["repo"] / "node_modules" / "pkg").exists(), out


def test_failed_process_listing_touches_nothing(env, tmp_path):
    wt = add_worktree(env["repo"], "unseen", push=True)
    age(wt)
    bindir = Path(env["env"]["PATH"].split(":")[0])
    (bindir / "lsof").write_text("#!/bin/bash\nexit 1\n")
    (bindir / "lsof").chmod(0o755)
    out = run(env)
    assert wt.exists() and (wt / "node_modules").exists(), out
    assert "cannot tell which worktrees are in use" in out


def test_node_modules_holding_a_git_checkout_is_not_stripped(env):
    wt = add_worktree(env["repo"], "gitdep", push=False)
    dep = wt / "node_modules" / "dep"
    dep.mkdir()
    git(dep, "init", "-q")
    (dep / "wip.txt").write_text("uncommitted")
    age(wt)
    out = run(env)
    assert (dep / "wip.txt").exists(), out
    assert "holds a git checkout" in out


def test_git_checkout_in_nested_node_modules_keeps_the_worktree(env):
    wt = add_worktree(env["repo"], "mono", push=True)
    dep = wt / "packages" / "foo" / "node_modules" / "dep"
    dep.mkdir(parents=True)
    git(dep, "init", "-q")
    (dep / "wip.txt").write_text("uncommitted")
    (wt / ".gitignore").write_text("node_modules/\n.env\n")
    age(wt)
    out = run(env)
    assert (dep / "wip.txt").exists(), out


def test_merged_worktree_with_untracked_files_is_kept_even_when_git_hides_them(env):
    """status.showUntrackedFiles=no makes plain `git status --porcelain` read clean."""
    wt = add_worktree(env["repo"], "untracked", push=True)
    env["merged"].write_text(f"untracked {git(wt, 'rev-parse', 'HEAD')}\n")
    git(wt, "config", "status.showUntrackedFiles", "no")
    (wt / "new-work.txt").write_text("not committed")
    out = run(env)
    assert (wt / "new-work.txt").read_text() == "not committed", out


def test_failing_git_status_keeps_the_worktree(env):
    wt = add_worktree(env["repo"], "corrupt", push=True)
    env["merged"].write_text(f"corrupt {git(wt, 'rev-parse', 'HEAD')}\n")
    gd = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    (gd / "index").write_bytes(b"not an index")
    out = run(env)
    assert wt.exists(), out


def test_pushed_proof_comes_from_live_remote_refs_so_a_deleted_remote_branch_is_not_trusted(env, tmp_path):
    wt = add_worktree(env["repo"], "gone", push=True)
    age(wt)
    # the server-side branch disappears; origin/gone stays in the clone until a fetch --prune
    subprocess.run(["git", "--git-dir", str(tmp_path / "remote.git"), "update-ref", "-d", "refs/heads/gone"], check=True)
    assert "origin/gone" in git(env["repo"], "branch", "-r")
    out = run(env)
    assert wt.exists(), out


def test_pushed_proof_ignores_stale_refs_when_the_remote_skips_fetch_all(env, tmp_path):
    # `git fetch --all` exits 0 without touching a remote marked skipFetchAll, leaving its refs stale
    wt = add_worktree(env["repo"], "skipped", push=True)
    age(wt)
    git(env["repo"], "config", "remote.origin.skipFetchAll", "true")
    subprocess.run(["git", "--git-dir", str(tmp_path / "remote.git"), "update-ref", "-d", "refs/heads/skipped"], check=True)
    assert "origin/skipped" in git(env["repo"], "branch", "-r")
    out = run(env)
    assert wt.exists(), out


def test_pushed_proof_ignores_stale_refs_when_the_fetch_refspec_is_narrowed(env, tmp_path):
    # a fetch of origin succeeds but never prunes the feature ref outside the narrowed refspec
    wt = add_worktree(env["repo"], "narrow", push=True)
    age(wt)
    git(env["repo"], "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
    subprocess.run(["git", "--git-dir", str(tmp_path / "remote.git"), "update-ref", "-d", "refs/heads/narrow"], check=True)
    assert "origin/narrow" in git(env["repo"], "branch", "-r")
    out = run(env)
    assert wt.exists(), out


def test_pushed_proof_works_for_a_remote_named_like_an_option(env, tmp_path):
    # a remote called --all must not turn into a flag; with the branch gone remotely nothing proves it pushed
    wt = add_worktree(env["repo"], "optname", push=True)
    age(wt)
    sha = git(wt, "rev-parse", "HEAD")
    git(env["repo"], "config", "remote.--all.url", str(tmp_path / "remote.git"))
    git(env["repo"], "config", "remote.--all.skipFetchAll", "true")
    git(env["repo"], "update-ref", "refs/remotes/--all/optname", sha)  # stale ref only this remote holds
    subprocess.run(["git", "--git-dir", str(tmp_path / "remote.git"), "update-ref", "-d", "refs/heads/optname"], check=True)
    out = run(env)
    assert wt.exists(), out


def test_a_remote_that_accepts_and_never_answers_does_not_block_the_run(env):
    import socket
    import threading

    held = []  # accepted sockets stay open and silent until the test ends
    stop = threading.Event()
    srv = socket.socket()
    thread = None

    def accept_and_stay_silent():
        while not stop.is_set():
            try:
                held.append(srv.accept()[0])
            except socket.timeout:  # poll the stop flag; closing a listener from another thread does not wake accept()
                continue

    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        srv.settimeout(0.2)
        thread = threading.Thread(target=accept_and_stay_silent, daemon=True)
        thread.start()
        wt = add_worktree(env["repo"], "stalled", push=True)
        age(wt)
        git(env["repo"], "remote", "set-url", "origin", f"http://127.0.0.1:{srv.getsockname()[1]}/r.git")
        start = time.time()
        out = run(env, PRUNE_REMOTE_TIMEOUT="2")
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=5)
        for conn in held:
            conn.close()
        srv.close()
    assert time.time() - start < 30
    assert wt.exists(), out
    assert "could not read live refs of remote origin" in out


def test_a_remote_query_cannot_consume_the_remaining_remote_names(env, tmp_path):
    # ls-remote (ssh in particular) reads stdin; the loop over `git remote` must not lose the next remote to it
    import shutil

    real = shutil.which("git")
    wrapper = tmp_path / "bin" / "git"
    wrapper.write_text(f'#!/bin/bash\ncase "$*" in *ls-remote*) cat >/dev/null; exit 1;; esac\nexec {real} "$@"\n')
    wrapper.chmod(0o755)
    git(env["repo"], "remote", "add", "backup", str(tmp_path / "remote.git"))
    wt = add_worktree(env["repo"], "stdin", push=True)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert "could not read live refs of remote origin" in out
    assert "could not read live refs of remote backup" in out


def test_pushed_proof_is_not_trusted_when_the_remote_cannot_be_refreshed(env, tmp_path):
    wt = add_worktree(env["repo"], "offline", push=True)
    age(wt)
    (tmp_path / "remote.git").rename(tmp_path / "remote-moved.git")
    out = run(env)
    assert wt.exists(), out
    assert "could not read live refs of remote origin" in out


def test_low_disk_prune_does_not_run_cleanup_when_it_is_already_running_under_it(env, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "prune-merged-worktrees.sh").write_text(SCRIPT.read_text())
    marker = tmp_path / "cleanup-runs"
    (scripts / "cleanup-hung-processes.sh").write_text(f'#!/bin/bash\necho "guard=$AEC_RECLAIM_ACTIVE" >> {marker}\n')
    (scripts / "cleanup-hung-processes.sh").chmod(0o755)
    base = {**env["env"], "PATH": f"{env['env']['PATH'].split(':')[0]}:{minimal_path(tmp_path, 'lsof')}",
            "LOW_DISK_GB": "999999999", "LOW_DISK_CLEANUP": "1"}
    for extra in ({}, {"AEC_RECLAIM_ACTIVE": "1"}):
        r = subprocess.run(["bash", str(scripts / "prune-merged-worktrees.sh")], env={**base, **extra},
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
    assert marker.read_text() == "guard=1\n"  # run once (not under the guard), marked for the nested call


def test_env_file_inside_node_modules_is_not_stripped(env):
    wt = add_worktree(env["repo"], "envdep", push=False)
    (wt / "node_modules" / "pkg" / ".env").write_text("TOKEN=only-copy\n")
    age(wt)
    out = run(env)
    assert (wt / "node_modules" / "pkg" / ".env").read_text() == "TOKEN=only-copy\n", out
    assert "holds a .env entry" in out


def test_env_file_with_a_newline_in_its_name_is_not_stripped(env):
    wt = add_worktree(env["repo"], "envnl", push=False)
    odd = wt / "node_modules" / "pkg" / ".env\nlocal"
    odd.write_text("TOKEN=only-copy\n")
    age(wt)
    out = run(env)
    assert odd.read_text() == "TOKEN=only-copy\n", out


@pytest.mark.parametrize("target", ["node_modules/pkg/secrets.txt", "node_modules/pkg", "node_modules"])
@pytest.mark.parametrize("git_state", ["ignored", "untracked", "tracked"])
def test_env_symlink_into_node_modules_keeps_its_target(env, target, git_state):
    """Whatever git thinks of the link (ignored, untracked, tracked) and however deep it points."""
    wt = add_worktree(env["repo"], f"envlink-{git_state}-{target.replace('/', '_')}", push=False)
    (wt / "node_modules" / "pkg" / "secrets.txt").write_text("TOKEN=only-copy\n")
    (wt / ".env").symlink_to(wt / target)
    if git_state != "ignored":  # the fixture's .gitignore lists .env; drop that rule so git sees the link
        (wt / ".gitignore").write_text("node_modules/\n")
    if git_state == "tracked":
        git(wt, "add", ".env", ".gitignore")
        git(wt, "commit", "-qm", "track the env link")
    age(wt)
    out = run(env)
    assert (wt / "node_modules" / "pkg" / "secrets.txt").read_text() == "TOKEN=only-copy\n", out
    assert "a .env link exists" in out


def test_stripping_one_directory_does_not_unprotect_another(env):
    """packages/a's link is the only reference to packages/b's data; neither may be deleted."""
    wt = add_worktree(env["repo"], "siblings", push=False)
    for name in ("a", "b"):
        (wt / "packages" / name / "node_modules").mkdir(parents=True)
    (wt / "packages" / "b" / "node_modules" / "data").write_text("TOKEN=only-copy\n")
    (wt / "packages" / "a" / "node_modules" / ".env").symlink_to("../../b/node_modules/data")
    age(wt)
    out = run(env)
    assert (wt / "packages" / "b" / "node_modules" / "data").read_text() == "TOKEN=only-copy\n", out


def test_dangling_env_symlink_keeps_node_modules(env):
    """`test -e` is false for a target behind an unsearchable directory, so dangling is not provable."""
    wt = add_worktree(env["repo"], "envdangle", push=False)
    (wt / ".env").symlink_to(wt / "nowhere")
    age(wt)
    out = run(env)
    assert (wt / "node_modules" / "pkg" / "index.js").exists(), out
    assert "a .env link exists" in out


def test_env_link_through_an_unsearchable_directory_keeps_its_target(env, tmp_path):
    wt = add_worktree(env["repo"], "envgate", push=False)
    data = wt / "node_modules" / "pkg" / "data"
    data.write_text("TOKEN=only-copy\n")
    gate = tmp_path / "ext" / "gate"
    gate.mkdir(parents=True)
    (gate / "target").symlink_to(data)
    (wt / ".env").symlink_to(gate / "target")
    age(wt)
    gate.chmod(0)
    try:
        out = run(env)
    finally:
        gate.chmod(0o755)
    assert data.read_text() == "TOKEN=only-copy\n", out


def test_any_env_link_keeps_every_node_modules(env):
    """Links are not resolved: any one keeps node_modules even when it points elsewhere (a false keep costs disk)."""
    wt = add_worktree(env["repo"], "envout", push=False)
    (wt / "real.env").write_text("TOKEN=x\n")
    (wt / ".env").symlink_to(wt / "real.env")
    age(wt)
    out = run(env)
    assert (wt / "node_modules" / "pkg" / "index.js").exists() and (wt / "real.env").exists(), out
    assert "a .env link exists" in out


def failing_git(env: dict) -> None:
    """Put a `git` first on PATH that exits 1 for every ls-files call."""
    bindir = Path(env["env"]["PATH"].split(":")[0])
    real = subprocess.run(["which", "git"], check=True, capture_output=True, text=True).stdout.strip()
    (bindir / "git").write_text(
        f'#!/bin/bash\nfor a in "$@"; do [ "$a" = ls-files ] && exit 1; done\nexec {real} "$@"\n'
    )
    (bindir / "git").chmod(0o755)


def test_a_failed_tracked_file_probe_never_authorizes_the_strip(env):
    wt = add_worktree(env["repo"], "probe", push=False)
    age(wt)
    failing_git(env)
    out = run(env)
    assert (wt / "node_modules" / "pkg" / "index.js").exists(), out
    assert "could not list tracked files" in out


def test_failing_realpath_and_readlink_cannot_unprotect_a_live_env_link(env):
    """The strip pass resolves nothing, so a broken resolver cannot read as "points elsewhere"."""
    wt = add_worktree(env["repo"], "noresolve", push=False)
    data = wt / "node_modules" / "pkg" / "data"
    data.write_text("TOKEN=only-copy\n")
    (wt / ".env").symlink_to(data)
    age(wt)
    bindir = Path(env["env"]["PATH"].split(":")[0])
    for tool in ("realpath", "readlink"):
        (bindir / tool).write_text("#!/bin/bash\nexit 1\n")
        (bindir / tool).chmod(0o755)
    out = run(env)
    assert data.read_text() == "TOKEN=only-copy\n", out
    assert "a .env link exists" in out


# --- PRUNE_HOLD_FILE and the submodule scan (plans/2026-11-30-local-security-gate-and-prune-holds.md, Step 2) ---


def hold_file(tmp_path: Path, *lines: str) -> Path:
    f = tmp_path / "holds.txt"
    f.write_text("\n".join(lines) + "\n")
    return f


def merged_worktree(env, name: str) -> Path:
    """A worktree the script removes without a hold: merged PR, HEAD is the merged commit, recent."""
    wt = add_worktree(env["repo"], name, push=True)
    with env["merged"].open("a") as f:
        f.write(f"{name} {git(wt, 'rev-parse', 'HEAD')}\n")
    return wt


def run_raw(env: dict, **extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT)], env={**env["env"], **extra}, capture_output=True, text=True, timeout=60)


def test_hold_naming_a_worktree_path_keeps_a_merged_worktree_with_its_branch_and_dependencies(env, tmp_path):
    held = merged_worktree(env, "held-path")
    loose = merged_worktree(env, "loose")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "# live check-in", "", str(held))))
    assert held.exists() and (held / "node_modules").exists(), out
    assert "held-path" in git(env["repo"], "branch", "--list", "held-path")
    assert f"keep    {held}  (held: listed in the hold file)" in out
    assert not loose.exists(), out  # the hold is per entry, not a global off switch


def test_hold_naming_a_branch_keeps_its_merged_worktree_and_its_branch(env, tmp_path):
    held = merged_worktree(env, "held-branch")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "held-branch")))
    assert held.exists() and (held / "node_modules").exists(), out
    assert "held-branch" in git(env["repo"], "branch", "--list", "held-branch")
    assert f"keep    {held}  (held: listed in the hold file)" in out


def test_hold_naming_a_branch_keeps_a_worktree_less_merged_branch(env, tmp_path):
    repo = env["repo"]
    gh = tmp_path / "bin" / "gh"
    gh.write_text(gh.read_text().replace("esac", '*"repo view"*) echo main;; esac'))
    sha = git(repo, "rev-parse", "HEAD")
    for name in ("kept-orphan", "gone-orphan"):
        git(repo, "branch", name, sha)
    env["merged"].write_text(f"kept-orphan {sha}\ngone-orphan {sha}\n")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "kept-orphan")))
    branches = git(repo, "branch", "--list")
    assert "kept-orphan" in branches and "gone-orphan" not in branches, out
    assert "keep    branch kept-orphan  (held: listed in the hold file)" in out


@pytest.mark.parametrize("low_disk", [False, True], ids=["normal", "low-disk"])
def test_held_idle_worktree_keeps_its_dependencies(env, tmp_path, low_disk):
    # the contrast is test_open_pr_branch_is_kept_and_stripped: same idle worktree, no hold, node_modules is stripped
    wt = add_worktree(env["repo"], "held-idle", push=False)
    age(wt)
    extra = {"PRUNE_HOLD_FILE": str(hold_file(tmp_path, str(wt)))}
    if low_disk:
        extra |= {"LOW_DISK_GB": "999999999", "PATH": f"{env['env']['PATH'].split(':')[0]}:{minimal_path(tmp_path, 'lsof')}"}
    out = run(env, **extra)
    assert wt.exists() and (wt / "node_modules" / "pkg" / "index.js").exists(), out
    assert "stripped" not in out


def test_hold_on_a_submodule_checkout_keeps_its_parent_worktree(env, tmp_path):
    # contrast: test_worktree_whose_submodules_are_clean_and_pushed_is_removed, same fixture with no hold
    wt, sub = with_submodule(env, tmp_path, "subheld")
    age(wt)
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(sub))))
    assert wt.exists() and sub.exists(), out
    assert "is held" in out, out


def test_hold_by_real_path_matches_when_the_scan_root_is_a_symlink(env, tmp_path):
    held = merged_worktree(env, "via-root-link")
    root_link = tmp_path / "root-link"
    root_link.symlink_to(tmp_path / "projects")
    out = run(env, PROJECTS_ROOT=str(root_link), PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(held))))
    assert held.exists() and "via-root-link" in git(env["repo"], "branch", "--list", "via-root-link"), out


def test_missing_hold_file_fails_closed(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    r = run_raw(env, PRUNE_HOLD_FILE=str(tmp_path / "no-such-file"))
    assert r.returncode == 2, r.stdout + r.stderr
    assert_intact(env, r, merged, idle)
    assert "missing or unreadable" in r.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_unreadable_hold_file_fails_closed(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    f = hold_file(tmp_path, "something")
    f.chmod(0)
    try:
        r = run_raw(env, PRUNE_HOLD_FILE=str(f))
    finally:
        f.chmod(0o600)
    assert r.returncode == 2, r.stdout + r.stderr
    assert_intact(env, r, merged, idle)


def test_hold_file_that_is_a_directory_fails_closed(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    r = run_raw(env, PRUNE_HOLD_FILE=str(tmp_path))
    assert r.returncode == 2, r.stdout + r.stderr
    assert_intact(env, r, merged, idle)


def test_unset_or_empty_hold_file_changes_nothing(env, tmp_path):
    wt = merged_worktree(env, "plain")
    run(env, PRUNE_HOLD_FILE="")
    assert not wt.exists()
    wt = merged_worktree(env, "plain2")
    run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "# only comments", "")))
    assert not wt.exists()


def two_removal_candidates(env):
    """A merged worktree the run would remove and an idle one whose node_modules it would strip, both unheld."""
    merged = merged_worktree(env, "would-go")
    idle = add_worktree(env["repo"], "would-strip", push=False)
    age(idle)
    return merged, idle


def assert_intact(env, r, merged: Path, idle: Path) -> None:
    """Both worktrees, both branches and both node_modules survived, and the run reported no removal."""
    branches = git(env["repo"], "branch", "--list")
    assert merged.exists() and idle.exists() and "would-go" in branches and "would-strip" in branches, r.stdout
    assert (idle / "node_modules").exists() and (merged / "node_modules").exists(), r.stdout
    assert "removed" not in r.stdout and "stripped" not in r.stdout and "deleted" not in r.stdout, r.stdout


def assert_rejected(env, r, merged: Path, idle: Path, *lines: int) -> None:
    """Exit 2, every named physical line on stderr, and nothing removed."""
    assert r.returncode == 2, r.stdout + r.stderr
    for n in lines:
        assert f"line {n}" in r.stderr, r.stderr
    assert_intact(env, r, merged, idle)


def assert_rejected_before_any_removal(env, tmp_path: Path, entry: str | bytes, **extra: str) -> subprocess.CompletedProcess:
    """A hold line the script cannot read as exactly one supported entry must stop the run: exit 2 naming its line
    (line 2: line 1 is a comment), no worktree removed, both branches intact, nothing stripped, nothing deleted."""
    merged, idle = two_removal_candidates(env)
    f = tmp_path / "holds.txt"
    f.write_bytes(b"# a comment\n" + (entry if isinstance(entry, bytes) else entry.encode()) + b"\n")
    r = run_raw(env, PRUNE_HOLD_FILE=str(f), **extra)
    assert_rejected(env, r, merged, idle, 2)
    return r


def test_relative_path_to_an_existing_merged_worktree_is_rejected_not_ignored(env, tmp_path):
    # the P1: this entry used to read as "not held" and the worktree it meant was removed
    r = assert_rejected_before_any_removal(env, tmp_path, "app/.worktrees/would-go")
    assert "app/.worktrees/would-go" in r.stderr


def test_relative_path_is_rejected_even_when_it_resolves_from_the_working_directory(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    held = merged_worktree(env, "relative-held")
    r = subprocess.run(
        ["bash", str(SCRIPT)],
        env={**env["env"], "PRUNE_HOLD_FILE": str(hold_file(tmp_path, ".worktrees/relative-held"))},
        cwd=env["repo"], capture_output=True, text=True, timeout=60,
    )
    assert_rejected(env, r, merged, idle, 1)
    assert held.exists() and ".worktrees/relative-held" in r.stderr


def test_unknown_variable_root_is_rejected(env, tmp_path):
    r = assert_rejected_before_any_removal(env, tmp_path, "${UNKNOWN_HOLD_ROOT}/.worktrees/would-go")
    assert "${UNKNOWN_HOLD_ROOT}/.worktrees/would-go" in r.stderr


def test_command_substitution_in_an_entry_is_rejected_and_never_run(env, tmp_path):
    marker = tmp_path / "evaluated"
    assert_rejected_before_any_removal(env, tmp_path, f"$(touch {marker})/x")
    assert not marker.exists()


def test_unresolved_symlink_path_is_rejected(env, tmp_path):
    dangling = tmp_path / "dangling-link"
    dangling.symlink_to(tmp_path / "gone")
    assert_rejected_before_any_removal(env, tmp_path, str(dangling))


def test_absolute_path_that_does_not_exist_is_rejected(env, tmp_path):
    assert_rejected_before_any_removal(env, tmp_path, str(tmp_path / "no-such-worktree"))


def test_branch_that_no_scanned_repo_has_is_rejected(env, tmp_path):
    assert_rejected_before_any_removal(env, tmp_path, "no-such-branch")


def test_tilde_path_is_rejected_because_nothing_expands_it(env, tmp_path):
    assert_rejected_before_any_removal(env, tmp_path, "~/my-checkout/app/.worktrees/would-go")


def test_existing_directory_that_is_not_a_worktree_root_is_rejected(env, tmp_path):
    plain = tmp_path / "plain-dir"
    plain.mkdir()
    assert_rejected_before_any_removal(env, tmp_path, str(plain))


def test_directory_inside_a_checkout_is_not_a_worktree_root_and_is_rejected(env, tmp_path):
    assert_rejected_before_any_removal(env, tmp_path, str(env["repo"] / ".worktrees"))


def test_a_symlink_to_a_worktree_is_rejected_because_only_the_real_path_is_an_entry(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    held = merged_worktree(env, "linked")
    link = tmp_path / "link-to-linked"
    link.symlink_to(held)
    r = run_raw(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(link))))
    assert_rejected(env, r, merged, idle, 1)
    assert held.exists() and "linked" in git(env["repo"], "branch", "--list", "linked")


def test_a_symlink_inside_a_worktree_the_run_would_remove_is_rejected_before_anything_goes(env, tmp_path):
    # the alias used to be resolved late: the worktree holding it was removed first and the one it named read as unheld
    merged, idle = two_removal_candidates(env)
    removable = add_worktree(env["repo"], "a-removable", push=False)
    held = merged_worktree(env, "z-held")
    (removable / "hold-link").symlink_to(held)
    git(removable, "add", ".")
    git(removable, "commit", "-qm", "alias")
    with env["merged"].open("a") as f:
        f.write(f"a-removable {git(removable, 'rev-parse', 'HEAD')}\n")
    r = run_raw(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(removable / "hold-link"))))
    assert_rejected(env, r, merged, idle, 1)
    assert removable.exists() and held.exists() and (held / "node_modules").exists(), r.stdout
    assert "a-removable" in git(env["repo"], "branch", "--list", "a-removable") and "z-held" in git(env["repo"], "branch", "--list", "z-held")


@pytest.mark.parametrize(
    "spell",
    [
        lambda p: f"{p}/",
        lambda p: f"{p}/.",
        lambda p: f"{p}/../{p.name}",
        lambda p: str(p).replace("/.worktrees/", "//.worktrees/"),
        lambda p: f"{p} ",
        lambda p: f" {p}",
        lambda p: f"{p}\t",
        lambda p: f"{p}\r",
        lambda p: f"{p}  # reason",
        lambda p: f"{p}\t# reason",
    ],
    ids=["trailing-slash", "dot", "dotdot", "double-slash", "trailing-blank", "leading-blank", "trailing-tab", "trailing-cr", "inline-reason", "tab-reason"],
)
def test_only_the_exact_spelling_of_a_real_path_is_an_entry(env, tmp_path, spell):
    # no trimming, no splitting at a "#": every other spelling of a worktree path stops the run
    target = merged_worktree(env, "spelled")
    assert_rejected_before_any_removal(env, tmp_path, spell(target))
    assert target.exists()


def test_a_branch_entry_with_an_inline_reason_or_blank_is_rejected(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    reasoned = merged_worktree(env, "reasoned")
    for entry in ("reasoned # why", "reasoned ", " reasoned", "reasoned\r"):
        f = tmp_path / "holds.txt"
        f.write_bytes(entry.encode() + b"\n")
        r = run_raw(env, PRUNE_HOLD_FILE=str(f))
        assert_rejected(env, r, merged, idle, 1)
        assert reasoned.exists() and "reasoned" in git(env["repo"], "branch", "--list", "reasoned"), entry


def test_a_differently_cased_path_is_rejected_not_matched_loosely(env, tmp_path):
    # case-exact on purpose: on a case-insensitive volume (APFS default) the folded spelling exists but is not the real path
    held = merged_worktree(env, "Case-Held")
    r = assert_rejected_before_any_removal(env, tmp_path, str(held).replace("Case-Held", "CASE-HELD"))
    assert held.exists() and "Case-Held" in git(env["repo"], "branch", "--list", "Case-Held"), r.stdout


@pytest.mark.parametrize("dry", ["0", "1"], ids=["real", "dry-run"])
def test_a_nul_byte_is_rejected_before_it_can_turn_one_name_into_another(env, tmp_path, dry):
    # `ma<NUL>in` reads as the branch `main` once a shell drops the NUL; it must stop the run instead, naming its physical line
    merged, idle = two_removal_candidates(env)
    f = tmp_path / "holds.txt"
    f.write_bytes(b"# header\n\nma\x00in\n")
    r = run_raw(env, PRUNE_HOLD_FILE=str(f), DRY_RUN=dry)
    assert_rejected(env, r, merged, idle, 3)
    assert "NUL" in r.stderr, r.stderr
    assert "main" in git(env["repo"], "branch", "--list", "main")
    assert "would " not in r.stdout, r.stdout  # nothing planned either


def test_a_nul_byte_without_a_trailing_newline_is_rejected(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    f = tmp_path / "holds.txt"
    f.write_bytes(b"ok-line\nma\x00in")
    r = run_raw(env, PRUNE_HOLD_FILE=str(f))
    assert_rejected(env, r, merged, idle, 2)


def test_a_failing_branch_listing_rejects_branch_entries_instead_of_ignoring_them(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    held = merged_worktree(env, "listing-fail")
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True, check=True).stdout.strip()
    bin_dir = tmp_path / "failing-git"
    bin_dir.mkdir()
    (bin_dir / "git").write_text(f'#!/bin/bash\ncase "$*" in *for-each-ref*) exit 2;; esac\nexec {real_git} "$@"\n')
    (bin_dir / "git").chmod(0o755)
    r = run_raw(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "listing-fail")), PATH=f"{bin_dir}:{env['env']['PATH']}")
    assert_rejected(env, r, merged, idle, 1)
    assert held.exists() and "listing-fail" in git(env["repo"], "branch", "--list", "listing-fail")


def test_one_bad_line_rejects_the_whole_file_even_beside_good_ones(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    good = merged_worktree(env, "good-hold")
    r = run_raw(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(good), "good-hold", "${UNKNOWN_HOLD_ROOT}/x")))
    assert_rejected(env, r, merged, idle, 3)
    assert good.exists() and "good-hold" in git(env["repo"], "branch", "--list", "good-hold")
    assert "${UNKNOWN_HOLD_ROOT}/x" in r.stderr
    assert "line 1" not in r.stderr and "line 2" not in r.stderr


def test_every_bad_line_is_named(env, tmp_path):
    merged, idle = two_removal_candidates(env)
    r = run_raw(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "nope-one", "# c", "nope-two")))
    assert_rejected(env, r, merged, idle, 1, 3)
    assert "line 2" not in r.stderr, r.stderr


def test_every_supported_entry_form_resolves(env, tmp_path):
    # exact real path, branch name, comment and blank lines, a last line without a newline: none may be rejected
    held = [merged_worktree(env, n) for n in ("form-path", "form-branch", "form-last")]
    f = tmp_path / "holds.txt"
    f.write_text(f"# header\n\n{held[0]}\nform-branch\n{held[2]}")
    out = run(env, PRUNE_HOLD_FILE=str(f))
    assert all(wt.exists() for wt in held), out


@pytest.mark.parametrize("entry,rejected", [("held-fd", False), ("no-such-branch", True)], ids=["valid-entry", "bad-entry"])
def test_a_descriptor_backed_hold_file_is_read_once_not_consumed_by_the_nul_check(env, tmp_path, entry, rejected):
    # /dev/fd/N passes -f and -r and shares one offset across opens: a second read saw EOF, validated an empty list and
    # let a held worktree and branch go (exit 0). The file must be read exactly once.
    merged, idle = two_removal_candidates(env)
    held = merged_worktree(env, "held-fd")
    f = tmp_path / "holds.txt"
    f.write_text(f"# a comment\n{entry}\n")
    with f.open("rb") as fh:
        r = subprocess.run(
            ["bash", str(SCRIPT)],
            env={**env["env"], "PRUNE_HOLD_FILE": f"/dev/fd/{fh.fileno()}"},
            pass_fds=(fh.fileno(),), capture_output=True, text=True, timeout=60,
        )
    assert held.exists() and "held-fd" in git(env["repo"], "branch", "--list", "held-fd"), r.stdout + r.stderr
    if rejected:
        assert_rejected(env, r, merged, idle, 2)
    else:
        assert r.returncode == 0 and "held-fd" in r.stdout and "listed in the hold file" in r.stdout, r.stdout + r.stderr


def add_submodule(env, tmp_path: Path, path: str) -> Path:
    """A real, initialised submodule of the app repo at `path`; gh stub also names the default branch."""
    repo = env["repo"]
    skills = tmp_path / "skills-remote"
    skills.mkdir()
    git(skills, "init", "-q", "-b", "main")
    git(skills, "config", "user.email", "t@example.com")
    git(skills, "config", "user.name", "t")
    (skills / ".gitignore").write_text("node_modules/\n")
    git(skills, "add", ".")
    git(skills, "commit", "-qm", "init")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(skills), path)
    git(repo, "commit", "-qm", "add skills submodule")
    sub = repo / path
    git(sub, "config", "user.email", "t@example.com")
    git(sub, "config", "user.name", "t")
    gh = tmp_path / "bin" / "gh"
    gh.write_text(gh.read_text().replace("esac", '*"repo view"*) echo main;; esac'))
    return sub


@pytest.fixture
def submodule_env(env, tmp_path):
    return {**env, "sub": add_submodule(env, tmp_path, ".claude/skills")}


def sub_worktree(sub: Path, name: str) -> Path:
    wt = sub / ".worktrees" / name
    git(sub, "worktree", "add", "-q", "-b", name, str(wt), "main")
    (wt / f"{name}.txt").write_text(name)
    git(wt, "add", ".")
    git(wt, "commit", "-qm", name)
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("x")
    return wt


def merged(env, wt: Path, name: str) -> None:
    with env["merged"].open("a") as f:
        f.write(f"{name} {git(wt, 'rev-parse', 'HEAD')}\n")


def test_merged_submodule_worktree_is_pruned_and_a_dirty_one_is_kept(submodule_env, tmp_path):
    env = submodule_env
    clean = sub_worktree(env["sub"], "sub-clean")
    dirty = sub_worktree(env["sub"], "sub-dirty")
    (dirty / "wip.txt").write_text("uncommitted")
    merged(env, clean, "sub-clean")
    merged(env, dirty, "sub-dirty")
    out = run(env)
    assert not clean.exists(), out
    assert "sub-clean" not in git(env["sub"], "branch", "--list", "sub-clean")
    assert dirty.exists() and (dirty / "wip.txt").read_text() == "uncommitted", out


def test_held_submodule_worktree_survives_the_submodule_pass_with_dependencies(submodule_env, tmp_path):
    env = submodule_env
    held = sub_worktree(env["sub"], "sub-held")
    loose = sub_worktree(env["sub"], "sub-loose")
    merged(env, held, "sub-held")
    merged(env, loose, "sub-loose")
    age(held)
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(held))))
    assert held.exists() and (held / "node_modules" / "pkg" / "index.js").exists(), out
    assert "sub-held" in git(env["sub"], "branch", "--list", "sub-held")
    assert not loose.exists(), out


def test_uninitialised_submodule_is_reported_not_skipped_silently(submodule_env):
    env = submodule_env
    git(env["repo"], "submodule", "deinit", "-q", "-f", ".claude/skills")
    out = run(env)
    assert "submodule is not initialised" in out and ".claude/skills" in out


def test_submodule_one_level_deep_is_scanned_once(env, tmp_path):
    # a submodule at app/skills is also found by the ROOT/*/*/.git glob: its worktree must be handled once, not twice
    sub = add_submodule(env, tmp_path, "skills")
    wt = sub_worktree(sub, "once")
    merged(env, wt, "once")
    out = run(env, DRY_RUN="1")
    assert out.count(f"would   {wt}") == 1, out


# --- review round 1 (PR #210): nested checkouts, parser failure, trailing blanks ---


@pytest.mark.parametrize("by", ["path", "branch"])
def test_hold_on_a_nested_worktree_survives_the_outer_worktrees_strip(env, tmp_path, by):
    outer = add_worktree(env["repo"], "outer", push=False)
    nested = outer / "nested"
    git(env["repo"], "worktree", "add", "-q", "-b", "inner", str(nested), "main")
    (nested / "node_modules" / "pkg").mkdir(parents=True)
    (nested / "node_modules" / "pkg" / "index.js").write_text("x")
    age(outer)
    age(nested)
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(nested) if by == "path" else "inner")))
    assert (nested / "node_modules" / "pkg" / "index.js").exists(), out
    assert not (outer / "node_modules").exists(), out  # the outer worktree itself is not held: its own strip still runs


def test_hold_matches_a_worktree_directory_that_ends_in_a_space(env, tmp_path):
    repo = env["repo"]
    wt = repo / ".worktrees" / "spaced "
    git(repo, "worktree", "add", "-q", "-b", "spaced", str(wt), "main")
    (wt / "spaced.txt").write_text("x")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "spaced")
    git(wt, "push", "-q", "origin", "HEAD:refs/heads/spaced")
    git(repo, "fetch", "-q", "origin")
    env["merged"].write_text(f"spaced {git(wt, 'rev-parse', 'HEAD')}\n")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(wt))))
    assert wt.exists() and "spaced" in git(repo, "branch", "--list", "spaced"), out


def _pushed_worktree(env, rel: str, branch: str) -> Path:
    repo = env["repo"]
    wt = repo / ".worktrees" / rel
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "main")
    (wt / f"{branch}.txt").write_text("x")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", branch)
    git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    git(repo, "fetch", "-q", "origin")
    with env["merged"].open("a") as f:
        f.write(f"{branch} {git(wt, 'rev-parse', 'HEAD')}\n")
    return wt


def test_hold_matches_a_worktree_directory_that_ends_in_a_carriage_return(env, tmp_path):
    wt = _pushed_worktree(env, "cr\r", "crlf")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, f"{wt}")))
    assert wt.exists() and "crlf" in git(env["repo"], "branch", "--list", "crlf"), out


def test_a_crlf_hold_file_is_rejected_not_half_read(env, tmp_path):
    # the CR is part of the line: it is neither trimmed (a path may end in one) nor guessed at
    merged, idle = two_removal_candidates(env)
    wt = _pushed_worktree(env, "plain", "plain")
    f = tmp_path / "crlf-holds.txt"
    f.write_bytes(f"# header\r\n{wt}\r\n".encode())
    r = run_raw(env, PRUNE_HOLD_FILE=str(f))
    assert_rejected(env, r, merged, idle, 2)
    assert wt.exists() and "plain" in git(env["repo"], "branch", "--list", "plain")


def test_a_worktree_path_with_newlines_cannot_forge_a_second_pass_over_a_held_branch(env, tmp_path):
    # `git worktree list --porcelain` lines would split this path into a decoy record naming the victim's path
    victim = _pushed_worktree(env, "victim", "victim")
    decoy = _pushed_worktree(env, "victim\n\nextra", "decoy")
    # aged, so a forged record for the victim's path with no branch would pass the idle-pushed removal proof
    age(victim)
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "victim")))
    assert victim.exists() and "victim" in git(env["repo"], "branch", "--list", "victim"), out
    assert not decoy.exists(), out  # the newline path is itself a normal, removable worktree


def test_a_worktree_whose_path_has_a_newline_is_held_by_its_branch(env, tmp_path):
    # a path with a newline cannot be one line of the hold file, so the branch name is how it is held
    wt = _pushed_worktree(env, "keep\nme", "keep-me")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, "keep-me")))
    assert wt.exists() and "keep-me" in git(env["repo"], "branch", "--list", "keep-me"), out


def test_a_worktree_directory_whose_name_contains_a_tab_is_pruned_without_a_hold(env):
    # control for the hold tests below: the script must see such a worktree at all, or they pass for nothing
    repo = env["repo"]
    wt = repo / ".worktrees" / "tab\tdir"
    git(repo, "worktree", "add", "-q", "-b", "tabbed", str(wt), "main")
    (wt / "tabbed.txt").write_text("x")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "tabbed")
    git(wt, "push", "-q", "origin", "HEAD:refs/heads/tabbed")
    git(repo, "fetch", "-q", "origin")
    env["merged"].write_text(f"tabbed {git(wt, 'rev-parse', 'HEAD')}\n")
    out = run(env)
    assert not wt.exists() and "tabbed" not in git(repo, "branch", "--list", "tabbed"), out


def test_hold_matches_a_worktree_directory_whose_name_contains_a_tab(env, tmp_path):
    repo = env["repo"]
    wt = repo / ".worktrees" / "tab\tdir"
    git(repo, "worktree", "add", "-q", "-b", "tabbed", str(wt), "main")
    (wt / "tabbed.txt").write_text("x")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "tabbed")
    git(wt, "push", "-q", "origin", "HEAD:refs/heads/tabbed")
    git(repo, "fetch", "-q", "origin")
    env["merged"].write_text(f"tabbed {git(wt, 'rev-parse', 'HEAD')}\n")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(wt))))
    assert wt.exists() and "tabbed" in git(repo, "branch", "--list", "tabbed"), out


def test_hold_matches_a_worktree_directory_whose_name_contains_a_hash(env, tmp_path):
    repo = env["repo"]
    wt = repo / ".worktrees" / "literal #hash"
    git(repo, "worktree", "add", "-q", "-b", "literal-hash", str(wt), "main")
    (wt / "literal.txt").write_text("x")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "literal")
    git(wt, "push", "-q", "origin", "HEAD:refs/heads/literal-hash")
    git(repo, "fetch", "-q", "origin")
    env["merged"].write_text(f"literal-hash {git(wt, 'rev-parse', 'HEAD')}\n")
    out = run(env, PRUNE_HOLD_FILE=str(hold_file(tmp_path, str(wt))))
    assert wt.exists() and "literal-hash" in git(repo, "branch", "--list", "literal-hash"), out


def test_an_idle_worktree_whose_name_has_a_newline_is_stripped_without_hanging(env):
    # find output is NUL-delimited: a newline in the path once split it into a fragment that spun the ancestor walk forever
    wt = env["repo"] / ".worktrees" / "old\nfragment"
    git(env["repo"], "worktree", "add", "-q", "-b", "oldfrag", str(wt), "main")
    (env["repo"] / ".gitignore").write_text("node_modules\n")
    (wt / ".gitignore").write_text("node_modules\n")
    (wt / "node_modules").mkdir()
    (wt / "node_modules" / "pkg.js").write_text("x")
    age(wt)
    env["open"].write_text(f"oldfrag {git(wt, 'rev-parse', 'HEAD')}\n")  # an open PR keeps the worktree, so only the strip pass touches it
    out = run(env)  # a regression hangs here until run_raw's 60s timeout raises
    assert wt.exists() and not (wt / "node_modules").exists(), out


# --- defects found in the 2026-12-09 thread sweep ---------------------------------------------------------------


def run_args(env: dict, *args: str, **extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT), *args], env={**env["env"], **extra}, capture_output=True, text=True, timeout=60)


def test_help_prints_usage_and_cleans_nothing(env):
    wt = add_worktree(env["repo"], "done", push=True)
    env["merged"].write_text(f"done {git(wt, 'rev-parse', 'HEAD')}\n")
    r = run_args(env, "--help", DRY_RUN="0")
    assert r.returncode == 0 and "Usage:" in r.stdout
    assert wt.exists(), "--help must not run a cleanup"


def test_unknown_argument_is_refused_before_any_cleanup(env):
    wt = add_worktree(env["repo"], "done", push=True)
    env["merged"].write_text(f"done {git(wt, 'rev-parse', 'HEAD')}\n")
    r = run_args(env, "--bogus")
    assert r.returncode == 2 and "unknown argument" in r.stderr
    assert wt.exists()


def test_projects_root_that_is_not_a_directory_fails_loudly(env, tmp_path):
    r = run_args(env, PROJECTS_ROOT=str(tmp_path / "missing"))
    assert r.returncode == 2 and "not a directory" in r.stderr


def test_projects_root_without_repositories_fails_loudly(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = run_args(env, PROJECTS_ROOT=str(empty))
    assert r.returncode == 2 and "no repository found" in r.stderr


def test_every_kept_worktree_says_why(env):
    dirty = add_worktree(env["repo"], "dirty", push=True)
    (dirty / "dirty.txt").write_text("edited")
    unmerged = add_worktree(env["repo"], "unmerged", push=False)
    for wt in (dirty, unmerged):
        age(wt)
    out = run(env)
    assert f"keep    {dirty}" in out and "uncommitted" in out
    assert f"keep    {unmerged}" in out and "no merged PR" in out


def test_branch_is_reported_removed_only_when_it_is_gone(env, tmp_path):
    repo = env["repo"]
    wt = add_worktree(repo, "done", push=True)
    tip = git(wt, "rev-parse", "HEAD")
    env["merged"].write_text(f"done {tip}\n")
    # a second worktree on the same commit (detached) does not hold the branch; make git refuse the delete instead
    # by pointing the branch's ref file at a read-only path is brittle, so use a wrapper that makes `branch -D` fail
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "git").write_text(
        f'#!/bin/bash\n[ "$1" = update-ref ] || [ "$3" = update-ref ] && exit 1\nexec {real_git} "$@"\n'
    )
    (shim / "git").chmod(0o755)
    out = run(env, PATH=f"{shim}:{env['env']['PATH']}")
    assert not wt.exists(), out
    assert "removed branch done" not in out, out
    assert "keep    branch done" in out and "not deleted" in out
    assert git(repo, "branch", "--list", "done")


def _plain_run(*args, root, **extra):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                          env={**os.environ, "PROJECTS_ROOT": str(root), **extra})


def test_help_with_extra_argument_and_empty_argument_exit_2(tmp_path):
    (tmp_path / "proj").mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path / "proj")], check=True)  # a root that scans fine
    for args in (["--help", "--bogus"], [""]):
        r = _plain_run(*args, root=tmp_path, DRY_RUN="1")
        assert r.returncode == 2, (args, r.stdout, r.stderr)


def test_invalid_git_dir_inside_a_checkout_is_not_counted_as_scanned(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # git resolves broken/.git to this checkout
    (tmp_path / "broken" / ".git").mkdir(parents=True)
    r = _plain_run(root=tmp_path, DRY_RUN="1")
    assert "scanned 0 repositories" in r.stdout and r.returncode == 2, (r.stdout, r.stderr)


def test_ref_lookup_error_is_not_reported_as_branch_removed(env, tmp_path):
    repo = env["repo"]
    wt = add_worktree(repo, "lookup", push=True)
    env["merged"].write_text(f"lookup {git(wt, 'rev-parse', 'HEAD')}\n")
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "shim"
    shim.mkdir()
    # show-ref --exists exits 1 (lookup error), not 2 (missing)
    (shim / "git").write_text(
        f'#!/bin/bash\nfor a in "$@"; do [ "$a" = "--exists" ] && exit 1; done\nexec {real_git} "$@"\n')
    (shim / "git").chmod(0o755)
    out = run(env, PATH=f"{shim}:{env['env']['PATH']}")
    assert "removed branch lookup" not in out, out
    assert "git refused" not in out and "unverified" in out, out


def test_dry_run_keeps_stale_worktree_registrations(env, tmp_path):
    repo = env["repo"]
    wt = add_worktree(repo, "gone", push=True)
    admin = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    wt.rename(tmp_path / "moved")
    run(env, DRY_RUN="1")
    assert admin.exists()


def test_scan_root_through_symlinked_parent_and_bare_dot_git(tmp_path):
    slot = tmp_path / "external" / "slot"
    (tmp_path / "external" / "projects" / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_path / "external" / "projects" / "app")], check=True)
    slot.mkdir(parents=True)
    (tmp_path / "jump").symlink_to(slot)
    r = _plain_run(root=f"{tmp_path}/jump/../projects", DRY_RUN="1")
    assert r.returncode == 0 and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)
    bare = tmp_path / "root2" / "app" / ".git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    r = _plain_run(root=tmp_path / "root2", DRY_RUN="1")
    assert r.returncode == 0 and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)


def test_relative_root_with_cdpath_is_scanned_once_and_resolved_physically(tmp_path):
    (tmp_path / "a" / "projects" / "app").mkdir(parents=True)
    (tmp_path / "b" / "projects" / "app").mkdir(parents=True)
    for d in ("a", "b"):
        subprocess.run(["git", "init", "-q", str(tmp_path / d / "projects" / "app")], check=True)
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, cwd=tmp_path / "a",
                       env={**os.environ, "PROJECTS_ROOT": "projects", "CDPATH": f"{tmp_path / 'b'}:.", "DRY_RUN": "1"})
    assert r.returncode == 0 and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)
    assert f"under {(tmp_path / 'a' / 'projects').resolve()}" in r.stdout


def test_core_worktree_pointing_outside_the_root_is_not_scanned(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    app = tmp_path / "root" / "app"
    app.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    subprocess.run(["git", "-C", str(app), "config", "core.worktree", str(outside)], check=True)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "scanned 0 repositories" in r.stdout and r.returncode == 2, (r.stdout, r.stderr)


def test_recreated_branch_after_delete_is_reported_as_still_existing(env, tmp_path):
    repo = env["repo"]
    wt = add_worktree(repo, "again", push=True)
    tip = git(wt, "rev-parse", "HEAD")
    env["merged"].write_text(f"again {tip}\n")
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "shim"
    shim.mkdir()
    # status 0 from show-ref --exists: the ref is present again after branch -D
    (shim / "git").write_text(
        f'#!/bin/bash\nfor a in "$@"; do [ "$a" = "--exists" ] && exit 0; done\nexec {real_git} "$@"\n')
    (shim / "git").chmod(0o755)
    out = run(env, PATH=f"{shim}:{env['env']['PATH']}")
    assert "removed branch again" not in out and "still exists after the delete" in out, out


def test_root_named_dash_or_with_trailing_newline_never_widens_the_scan(tmp_path):
    (tmp_path / "-").mkdir()
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, cwd=tmp_path,
                       env={**os.environ, "PROJECTS_ROOT": "-", "DRY_RUN": "1"})
    assert "under /\n" not in r.stdout and "ROOT=/," not in r.stdout, (r.stdout, r.stderr)
    sib = tmp_path / "sib"
    (sib / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(sib / "app")], check=True)
    (tmp_path / "sib\n").mkdir()
    r = _plain_run(root=f"{tmp_path}/sib\n", DRY_RUN="1")
    assert r.returncode == 2 and "scanned 0 repositories" in r.stdout, (r.stdout, r.stderr)


def test_gitfile_with_core_worktree_outside_the_root_is_not_scanned(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    app = tmp_path / "root" / "app"
    app.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--separate-git-dir", str(tmp_path / "gd"), str(app)], check=True)
    subprocess.run(["git", "--git-dir", str(tmp_path / "gd"), "config", "core.worktree", str(outside)], check=True)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "scanned 0 repositories" in r.stdout and r.returncode == 2, (r.stdout, r.stderr)


def test_symlink_alias_of_a_checkout_is_counted_once(tmp_path):
    app = tmp_path / "root" / "app"
    app.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    (tmp_path / "root" / "alias").symlink_to(app)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)


def test_child_symlink_leaving_the_root_is_skipped(tmp_path):
    out_repo = tmp_path / "elsewhere" / "app"
    out_repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(out_repo)], check=True)
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "alias").symlink_to(out_repo)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "resolves outside" in r.stdout and "scanned 0 repositories" in r.stdout, (r.stdout, r.stderr)


def test_inherited_git_dir_does_not_redirect_the_scan(tmp_path):
    for n in ("root/app", "other"):
        (tmp_path / n).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(tmp_path / n)], check=True)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1", GIT_DIR=str(tmp_path / "other" / ".git"),
                   GIT_WORK_TREE=str(tmp_path / "other"))
    assert "scanned 1 repositories" in r.stdout and "other" not in r.stdout.split("scanned")[0], (r.stdout, r.stderr)


def test_checkout_path_with_trailing_newline_is_refused(tmp_path):
    for n in ("root/app", "root/app\n"):
        (tmp_path / n).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(tmp_path / n)], check=True)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "contains a newline" in r.stdout and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)


def test_relative_root_named_dash_resolves_to_that_directory(tmp_path):
    (tmp_path / "-" / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_path / "-" / "app")], check=True)
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, cwd=tmp_path,
                       env={**os.environ, "PROJECTS_ROOT": "-", "DRY_RUN": "1"})
    assert r.returncode == 0 and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)


def _commit_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.email=t@example.com", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)


def test_hold_branch_seen_only_through_an_outside_alias_is_rejected(tmp_path):
    (tmp_path / "root" / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tmp_path / "root" / "app")], check=True)
    outside = tmp_path / "elsewhere" / "app"
    _commit_repo(outside)
    subprocess.run(["git", "-C", str(outside), "branch", "outside-only"], check=True)
    (tmp_path / "root" / "alias").symlink_to(outside)
    holds = tmp_path / "holds.txt"
    holds.write_text("outside-only\n")
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1", PRUNE_HOLD_FILE=str(holds))
    assert r.returncode == 2 and "scanned" not in r.stdout, (r.stdout, r.stderr)


def test_root_ending_in_a_newline_still_scans_its_checkouts(tmp_path):
    root = tmp_path / "root\n"
    (root / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root / "app")], check=True)
    r = _plain_run(root=root, DRY_RUN="1")
    assert r.returncode == 0 and "scanned 1 repositories" in r.stdout, (r.stdout, r.stderr)


def test_a_linked_checkout_alone_is_not_a_scanned_repository(tmp_path):
    main = tmp_path / "elsewhere" / "main"
    _commit_repo(main)
    (tmp_path / "root").mkdir()
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", "wt", str(tmp_path / "root" / "wt")], check=True)
    r = _plain_run(root=tmp_path / "root", DRY_RUN="1")
    assert "scanned 0 repositories" in r.stdout and r.returncode == 2, (r.stdout, r.stderr)


def test_hold_branch_in_a_submodule_the_scan_rejects_stops_the_run(submodule_env, tmp_path):
    env, sub = submodule_env, submodule_env["sub"]
    git(sub, "branch", "sub-only")
    holds = hold_file(tmp_path, "sub-only")
    ok = run_raw(env, DRY_RUN="1", PRUNE_HOLD_FILE=str(holds))
    assert ok.returncode == 0, (ok.stdout, ok.stderr)  # a visited submodule's branch is a valid hold
    moved = tmp_path / "moved-checkout"
    moved.mkdir()
    gitdir = git(sub, "rev-parse", "--absolute-git-dir")
    subprocess.run(["git", f"--git-dir={gitdir}", "config", "core.worktree", str(moved)], check=True)
    r = run_raw(env, DRY_RUN="1", PRUNE_HOLD_FILE=str(holds))
    assert r.returncode == 2, (r.stdout, r.stderr)  # the scan rejects it, so the hold must not validate against it


def leftover_module(env, tmp_path: Path, name: str, *, branch: str | None = None) -> tuple[Path, Path]:
    """A worktree whose submodule `old` was deinitialised: only its module repo is left under .git/worktrees/<wt>/modules."""
    wt, sub = with_submodule(env, tmp_path, name)
    git(wt, "submodule", "add", "-q", NET + "lib.git", "old")
    old = wt / "old"
    git(old, "config", "user.email", "t@example.com")
    git(old, "config", "user.name", "t")
    if branch:
        git(old, "checkout", "-q", "-b", branch)
        git(old, "commit", "-q", "--allow-empty", "-m", "unpushed")
    git(wt, "add", "old")
    git(wt, "commit", "-qm", "add old")
    git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
    git(env["repo"], "fetch", "-q", "origin")
    git(wt, "submodule", "deinit", "-q", "-f", "old")
    modules = Path(git(wt, "rev-parse", "--absolute-git-dir")) / "modules" / "old"
    assert (modules / "objects").is_dir() and not (wt / "old" / ".git").exists()
    return wt, modules


def test_a_leftover_module_repo_with_nothing_ahead_of_a_live_branch_is_removed(env, tmp_path):
    wt, _ = leftover_module(env, tmp_path, "leftsafe")
    age(wt)
    out = run(env)
    assert not wt.exists(), out


@pytest.mark.parametrize("state, reason", [
    ("unpushed_branch", "submodule repo old has a commit no live remote branch contains"),
    ("non_commit_ref", "submodule repo old has a commit no live remote branch contains"),
    ("unreadable_remote", "could not read live refs of submodule repo old's remote origin"),
    ("no_network_remote", "submodule repo old has a commit no live remote branch contains"),
    ("unreadable_repo", "submodule repo old has staged changes in its index (or the index could not be read)"),
    ("linked_worktree", "submodule repo old has other worktrees"),
    ("stash", "submodule repo old has a stash"),
    ("unreadable_ref", "submodule repo old has no readable refs"),
    ("symlinked_worktrees", "submodule repo old has other worktrees"),
])
def test_a_leftover_module_repo_that_may_hold_unique_work_keeps_the_worktree(env, tmp_path, state, reason):
    wt, mod = leftover_module(env, tmp_path, f"left{state.replace('_', '')}", branch="mywork" if state == "unpushed_branch" else None)
    g = ["git", f"--git-dir={mod}", "-c", "user.email=t@example.com", "-c", "user.name=t"]
    if state == "non_commit_ref":  # a tag of a tree is never an ancestor of a tip
        tree = subprocess.run([*g, "rev-parse", "HEAD^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run([*g, "update-ref", "refs/tags/t", tree], check=True)
    elif state == "unreadable_remote":
        subprocess.run([*g, "config", "remote.origin.url", NET + "missing.git"], check=True)
    elif state == "no_network_remote":
        subprocess.run([*g, "remote", "remove", "origin"], check=True)
    elif state == "unreadable_repo":  # git cannot read the repo, so no refs enumerate
        (mod / "HEAD").write_text("garbage\n")
    elif state == "linked_worktree":
        subprocess.run([*g, "worktree", "add", "-q", "--detach", str(tmp_path / "elsewhere")], check=True)
    elif state == "stash":
        subprocess.run([*g, "update-ref", "refs/stash", "HEAD"], check=True)
    elif state == "unreadable_ref":  # git warns and skips an unreadable loose ref yet exits 0
        subprocess.run([*g, "update-ref", "refs/heads/side", "HEAD"], check=True)
        (mod / "refs" / "heads" / "side").chmod(0)
    elif state == "symlinked_worktrees":  # find does not follow the link; git still lists the linked checkout
        subprocess.run([*g, "worktree", "add", "-q", "--detach", str(tmp_path / "elsewhere")], check=True)
        (mod / "worktrees").rename(tmp_path / "registry")
        (mod / "worktrees").symlink_to(tmp_path / "registry")
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert reason in out, out


def test_a_checked_out_submodule_with_an_unreadable_ref_keeps_the_worktree(env, tmp_path):
    wt, sub = with_submodule(env, tmp_path, "subunreadable")
    mod = Path(git(sub, "rev-parse", "--absolute-git-dir"))
    git(sub, "update-ref", "refs/heads/side", "HEAD")
    (mod / "refs" / "heads" / "side").chmod(0)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert "submodule lib has no readable refs" in out, out


def test_a_leftover_module_repo_with_a_staged_blob_keeps_the_worktree(env, tmp_path):
    """`submodule deinit -f` leaves the module's index, which can hold the only copy of a staged file."""
    wt, mod = leftover_module(env, tmp_path, "leftstaged")
    (tmp_path / "notes.txt").write_text("only copy")
    subprocess.run(["git", f"--git-dir={mod}", f"--work-tree={tmp_path}", "add", "notes.txt"], check=True)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert "submodule repo old has staged changes in its index" in out, out


def test_a_graft_cannot_make_an_unpushed_commit_look_published(env, tmp_path):
    wt, mod = leftover_module(env, tmp_path, "leftgraft")
    g = ["git", f"--git-dir={mod}", "-c", "user.email=t@example.com", "-c", "user.name=t"]
    tip = subprocess.run([*g, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree = subprocess.run([*g, "rev-parse", "HEAD^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
    local = subprocess.run([*g, "commit-tree", tree, "-m", "local only"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*g, "update-ref", "refs/heads/mywork", local], check=True)
    (mod / "info").mkdir(exist_ok=True)
    (mod / "info" / "grafts").write_text(f"{tip} {local}\n")  # the published tip now "descends" from the local commit
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert "has info/grafts" in out, out


@pytest.mark.parametrize("race, reason", [
    ("linked_checkout", "submodule repo old has other worktrees"),
    ("new_branch", "submodule repo old has a commit no live remote branch contains"),
    ("parent_moves", "the branch moved off the proven head"),
])
def test_state_that_changes_during_the_remote_query_keeps_the_worktree(env, tmp_path, race, reason):
    """A real upload-pack wrapper changes the repos while the script waits on the remote."""
    wt, mod = leftover_module(env, tmp_path, f"race{race.replace('_', '')}")
    g = f"git --git-dir={mod} -c user.email=t@example.com -c user.name=t"
    changes = {
        "linked_checkout": f"{g} worktree add -q --detach {tmp_path}/racewt && git -C {tmp_path}/racewt -c user.email=t@example.com -c user.name=t commit -q --allow-empty -m unique",
        "new_branch": f"{g} update-ref refs/heads/race $({g} commit-tree $({g} rev-parse 'HEAD^{{tree}}') -m local)",
        "parent_moves": f"git -C {wt} -c user.email=t@example.com -c user.name=t commit -q --allow-empty -m moved",
    }
    hook = tmp_path / "slow-upload-pack.sh"
    hook.write_text(f"#!/bin/sh\nunset GIT_DIR GIT_WORK_TREE\n{changes[race]} >/dev/null 2>&1\nexec git upload-pack \"$@\"\n")
    hook.chmod(0o755)
    subprocess.run(["git", f"--git-dir={mod}", "config", "remote.origin.uploadpack", str(hook)], check=True)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert reason in out, out


def quarantined(tmp_path: Path, *parts: str) -> list[Path]:
    """Every quarantine entry holding <parts> under <date>/<name>-<time>-<pid>/."""
    return sorted((tmp_path / "quarantine").glob("*/*/" + "/".join(parts)))


def race_shim(tmp_path: Path, cmd: str) -> dict:
    """A git wrapper that runs `cmd` once, just before the first merge-base: after every check but before the move."""
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "raceshim"
    shim.mkdir(exist_ok=True)
    (shim / "git").write_text(
        '#!/bin/bash\nfor a in "$@"; do\n'
        '  if [ "$a" = merge-base ] && [ ! -e "$RACE_MARK" ]; then : > "$RACE_MARK"; bash -c "$RACE_CMD" >/dev/null 2>&1; fi\n'
        f'done\nexec {real_git} "$@"\n'
    )
    (shim / "git").chmod(0o755)
    return {"REAL_GIT": real_git, "RACE_CMD": cmd, "RACE_MARK": str(tmp_path / "race.mark")}


def test_a_safe_leftover_module_repo_is_quarantined_whole_not_deleted(env, tmp_path):
    wt, mod = leftover_module(env, tmp_path, "leftmoved")
    age(wt)
    out = run(env)
    assert not wt.exists() and not mod.exists(), out
    assert "quarantined" in out, out
    assert (quarantined(tmp_path, "gitdir", "modules", "old", "objects") and quarantined(tmp_path, "tree", ".git")), out
    assert quarantined(tmp_path, "RESTORE.txt"), out
    assert "leftmoved" not in git(env["repo"], "branch", "--list", "leftmoved"), out
    assert not git(env["repo"], "worktree", "list").count("leftmoved")


@pytest.mark.parametrize("race", ["new_unpushed_ref", "cherry_pick_head", "untracked_in_checked_out_submodule"])
def test_work_that_appears_after_the_checks_is_recoverable_from_quarantine(env, tmp_path, race):
    """The state read before the slow remote call can be stale at the move; the move loses nothing."""
    if race == "untracked_in_checked_out_submodule":
        wt, sub = with_submodule(env, tmp_path, "racesub")
        mod = Path(git(sub, "rev-parse", "--absolute-git-dir"))
        cmd = f"echo late > {sub}/late.txt"
    else:
        wt, mod = leftover_module(env, tmp_path, f"race{race.replace('_', '')}")
        g = f'"$REAL_GIT" --git-dir={mod}'
        cmd = {
            "new_unpushed_ref": f'{g} update-ref refs/heads/late $({g} -c user.email=t@example.com -c user.name=t commit-tree "HEAD^{{tree}}" -m late)',
            "cherry_pick_head": f"{g} rev-parse HEAD > {mod}/CHERRY_PICK_HEAD",
        }[race]
    age(wt)
    shim = race_shim(tmp_path, cmd)
    out = run(env, PATH=f"{tmp_path / 'raceshim'}:{env['env']['PATH']}", **shim)
    assert (tmp_path / "race.mark").exists(), "the race never fired: " + out
    if race == "untracked_in_checked_out_submodule":
        found = [wt / "lib" / "late.txt"] if wt.exists() else quarantined(tmp_path, "tree", "lib", "late.txt")
    elif race == "cherry_pick_head":
        found = [mod / "CHERRY_PICK_HEAD"] if mod.exists() else quarantined(tmp_path, "gitdir", "modules", "old", "CHERRY_PICK_HEAD")
    else:
        m = [mod] if mod.exists() else quarantined(tmp_path, "gitdir", "modules", "old")
        found = [d for d in m if subprocess.run(["git", f"--git-dir={d}", "rev-parse", "-q", "--verify", "refs/heads/late"],
                                                capture_output=True).returncode == 0]
    assert found, out
    if not wt.exists():
        assert quarantined(tmp_path, "RESTORE.txt"), out


def test_the_parent_branch_is_not_deleted_when_it_moves_just_before_the_delete(env, tmp_path):
    repo = env["repo"]
    wt = add_worktree(repo, "done", push=True)
    tip = git(wt, "rev-parse", "HEAD")
    env["merged"].write_text(f"done {tip}\n")
    age(wt)
    real_git = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim = tmp_path / "udshim"
    shim.mkdir()
    # the first ref delete is preceded by a commit landing on the branch: a real race between the last check and the delete
    (shim / "git").write_text(
        '#!/bin/bash\nfor a in "$@"; do\n'
        '  if [ "$a" = update-ref ] && [ ! -e "$RACE_MARK" ]; then : > "$RACE_MARK"\n'
        f'    new=$({real_git} -C "$REPO" -c user.email=t@example.com -c user.name=t commit-tree "refs/heads/done^{{tree}}" -p refs/heads/done -m late)\n'
        f'    {real_git} -C "$REPO" update-ref refs/heads/done "$new"\n'
        f'  fi\ndone\nexec {real_git} "$@"\n'
    )
    (shim / "git").chmod(0o755)
    out = run(env, PATH=f"{shim}:{env['env']['PATH']}", RACE_MARK=str(tmp_path / "ud.mark"), REPO=str(repo))
    assert (tmp_path / "ud.mark").exists(), out
    assert git(repo, "rev-parse", "refs/heads/done") != tip, "the late commit must survive"
    assert "keep    branch done" in out and "removed branch done" not in out, out


def test_an_unlistable_worktree_registry_is_not_read_as_empty(env, tmp_path):
    wt, mod = leftover_module(env, tmp_path, "leftnolist")
    (mod / "worktrees").mkdir()
    (mod / "worktrees" / "x").mkdir()
    (mod / "worktrees").chmod(0)  # ls fails: that must keep the tree, not pass as "no other worktrees"
    try:
        age(wt)
        out = run(env)
    finally:
        (mod / "worktrees").chmod(0o755)
    assert wt.exists(), out
    assert "has other worktrees (or they could not be listed)" in out, out
