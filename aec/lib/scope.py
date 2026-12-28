"""Scope resolution for AEC commands.

Determines whether a command operates on the local repo or global scope.
Write commands default to local; read commands show all applicable scopes.

IMPORTANT: All paths are computed dynamically via Path.home() at call time,
not from precomputed module-level constants. This ensures monkeypatch in
tests can redirect the home directory.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


class ScopeError(Exception):
    """Raised when scope cannot be resolved (e.g., not in repo without -g)."""
    pass


@dataclass
class Scope:
    """Resolved scope for a command."""
    is_global: bool
    repo_path: Optional[Path]

    @property
    def is_local(self) -> bool:
        return not self.is_global

    @property
    def backup_root(self) -> Path:
        """Directory that holds .aec-backup/. Global scope has no repo."""
        if self.is_global:
            return Path.home() / ".claude"
        assert self.repo_path is not None
        return self.repo_path

    @property
    def skills_dir(self) -> Path:
        if self.is_global:
            return Path.home() / ".claude" / "skills"
        assert self.repo_path is not None
        return self.repo_path / ".claude" / "skills"

    @property
    def agents_dir(self) -> Path:
        if self.is_global:
            return Path.home() / ".claude" / "agents"
        assert self.repo_path is not None
        return self.repo_path / ".claude" / "agents"

    @property
    def rules_dir(self) -> Path:
        if self.is_global:
            return Path.home() / ".agent-tools" / "rules"
        assert self.repo_path is not None
        return self.repo_path / ".agent-rules"


def find_tracked_repo(start: Optional[Path] = None) -> Optional[Path]:
    """Walk up from start (default cwd) to find a tracked repo.

    A directory is considered a tracked repo if it appears in the setup log
    AND has a .claude/ or .agent-rules/ directory or .aec.json file. A linked
    git worktree counts as tracked when it, or any checkout sharing its git
    directory, is (no marker needed: they may be gitignored). It is its own
    install target: the walk never climbs out of a worktree (they usually
    live inside the main checkout, at `.worktrees/<topic>`).
    """
    if start is None:
        start = Path.cwd()
    tracked = _load_tracked_paths()
    current = start.resolve()
    for _ in range(20):
        common, linked = git_dirs(current)
        if linked:
            if current in tracked or any(git_dirs(t)[0] == common for t in tracked):
                return current
            return None  # a worktree of an untracked repo
        if current in tracked:
            if (current / ".claude").is_dir() or (current / ".agent-rules").is_dir() or (current / ".aec.json").is_file():
                return current
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def git_dirs(path: Path) -> tuple[Optional[Path], bool]:
    """(common git dir, is a linked worktree) for a checkout rooted at `path`.

    Checkouts of one repo share a common git dir; comparing it, rather than
    guessing the main checkout's path, also covers `--separate-git-dir`. A
    linked worktree's `.git` file points at a gitdir with a `commondir`; a
    submodule's (or a separate-git-dir main checkout's) has none. Not a
    checkout root: (None, False).
    """
    dot_git = path / ".git"
    if dot_git.is_dir():
        return dot_git.resolve(), False
    try:
        text = dot_git.read_text().strip()
        if not text.startswith("gitdir:"):
            return None, False
        gitdir = (path / text[len("gitdir:"):].strip()).resolve()
        commondir = gitdir / "commondir"
        if not commondir.is_file():
            return gitdir, False
        return (gitdir / commondir.read_text().strip()).resolve(), True
    except OSError:
        return None, False


def is_catalog_repo(path: Path) -> bool:
    """True when `path` is the aec repo itself, or a worktree of it.

    Its `.claude/skills`, `.claude/agents` and `.agent-rules` are the catalog
    that installs copy from, so they are also its would-be install targets:
    installing, upgrading or uninstalling there deletes the source.
    """
    from .config import get_repo_root

    root = get_repo_root()
    if root is None:
        return False
    path, root = path.resolve(), root.resolve()
    common = git_dirs(path)[0]
    return path == root or (common is not None and common == git_dirs(root)[0])


def catalog_repo_here(global_flag: bool) -> Optional[Path]:
    """The aec repo, when a repo-scoped command runs inside it; else None.

    Skills, rules and agents are used there in place: see ``catalog_hooks``.
    """
    if global_flag:
        return None
    repo = find_tracked_repo()
    return repo if repo is not None and is_catalog_repo(repo) else None


def resolve_scope(global_flag: bool) -> Scope:
    """Resolve scope from the -g flag and current working directory.

    - global_flag=True -> global scope (paths under ~/.claude/, ~/.agent-tools/)
    - global_flag=False in tracked repo -> local scope (paths under repo)
    - global_flag=False outside tracked repo -> ScopeError
    """
    if global_flag:
        return Scope(is_global=True, repo_path=None)
    repo = find_tracked_repo()
    if repo is None:
        raise ScopeError(
            "Not in a tracked repo. Use `-g` for global install, "
            "or `cd` into a project first."
        )
    if is_catalog_repo(repo):
        raise ScopeError(
            f"{repo} is the aec catalog: its items are the install source, so "
            "they can't be installed, upgraded or uninstalled here. "
            "`cd` into a project, or use `-g`."
        )
    return Scope(is_global=False, repo_path=repo)


def get_all_tracked_repos() -> list[Path]:
    """Return all tracked repo paths that exist on disk, plus their linked
    worktrees (which inherit tracking; see find_tracked_repo)."""
    repos = [p for p in _load_tracked_paths() if p.exists()]
    return list(dict.fromkeys(repos + [w for p in repos for w in _linked_worktrees(p)]))


def _linked_worktrees(repo: Path) -> list[Path]:
    """Live linked worktrees of repo, from .git/worktrees/*/gitdir."""
    found = []
    common, _ = git_dirs(repo)
    if common is None:
        return []
    for gitdir in sorted((common / "worktrees").glob("*/gitdir")):
        try:
            wt = Path(gitdir.read_text().strip()).parent.resolve()
        except OSError:
            continue
        if wt.is_dir():
            found.append(wt)
    return found


def _setup_log_path() -> Path:
    """Return the path to the setup log, computed dynamically."""
    return Path.home() / ".agents-environment-config" / "setup-repo-locations.txt"


def _load_tracked_paths() -> set[Path]:
    """Load tracked repo paths, preferring JSON store with txt fallback.

    Delegates to tracked_repos.load_tracked_repos() for the JSON path,
    falling back to the legacy txt file if JSON doesn't exist.
    """
    from .tracked_repos import _read_json, _tracked_repos_path

    json_path = _tracked_repos_path()
    if json_path.exists():
        # Read the file itself, never load_tracked_repos(): a file that vanishes between the
        # exists() check and this read must not trigger the legacy-log migration (a write).
        return {Path(p).resolve() for p in _read_json(json_path)["repos"]}
    return _load_tracked_paths_from_txt()


def _load_tracked_paths_from_txt() -> set[Path]:
    """Load tracked paths from legacy setup-repo-locations.txt.

    Each line has format: timestamp|version|absolute_path
    """
    log = _setup_log_path()
    if not log.exists():
        return set()
    paths: set[Path] = set()
    content = log.read_text().strip()
    if not content:
        return paths
    for line in content.split("\n"):
        parts = line.split("|")
        if len(parts) >= 3:
            paths.add(Path(parts[2]).resolve())
    return paths
