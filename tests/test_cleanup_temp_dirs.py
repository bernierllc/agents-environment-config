"""Chrome launch-copy and stale temp-dir pruning in scripts/cleanup-hung-processes.sh, on real directories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_cleanup_hung_processes_script import _helper_prelude

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="stat -f %B and date -j are BSD/macOS")

OLD = time.time() - 30 * 86400


def _call(body: str) -> subprocess.CompletedProcess:
    r = subprocess.run(["bash", "-c", _helper_prelude() + "\n" + body], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r


def _birth(p: Path) -> int:
    return int(subprocess.run(["stat", "-f", "%B", str(p)], capture_output=True, text=True, check=True).stdout)


def _clone(root: Path, name: str) -> Path:
    c = root / f"code_sign_clone.{name}"
    (c / "Google Chrome.app.bundle").mkdir(parents=True)
    return c


def test_removes_a_copy_with_no_running_chrome_and_keeps_its_chromes_copy(tmp_path):
    a, b = _clone(tmp_path, "AAA"), _clone(tmp_path, "BBB")
    born = _birth(b)
    # pretend "now" is 20 minutes later and one Chrome started 1s before BBB was made
    r = _call(f'date() {{ if [ "$1" = +%s ]; then echo {born + 1200}; else command date "$@"; fi; }}\n'
              f'chrome_start_epochs() {{ echo {born - 1}; }}\nprune_chrome_code_sign_clones "{tmp_path}"')
    # AAA and BBB share a birth second here, so both match the running Chrome
    assert a.exists() and b.exists()
    assert "its Chrome is running" in r.stdout
    r = _call(f'date() {{ if [ "$1" = +%s ]; then echo {born + 1200}; else command date "$@"; fi; }}\n'
              f'chrome_start_epochs() {{ echo {born - 3600}; }}\nprune_chrome_code_sign_clones "{tmp_path}"')
    assert not a.exists() and not b.exists()
    assert "Removing leftover Chrome copy" in r.stdout


@pytest.mark.parametrize("offset,kept", [(300, True), (301, False), (-1, False)])
def test_the_five_minute_window_edges(tmp_path, offset, kept):
    # offset = seconds the copy was made after its Chrome started; negative = Chrome started later
    c = _clone(tmp_path, "EDGE")
    born = _birth(c)
    _call(f'date() {{ if [ "$1" = +%s ]; then echo {born + 1200}; else command date "$@"; fi; }}\n'
          f'chrome_start_epochs() {{ echo {born - offset}; }}\nprune_chrome_code_sign_clones "{tmp_path}"')
    assert c.exists() == kept


def test_keeps_a_copy_younger_than_ten_minutes(tmp_path):
    c = _clone(tmp_path, "NEW")
    _call(f'chrome_start_epochs() {{ :; }}\nprune_chrome_code_sign_clones "{tmp_path}"')
    assert c.exists()


def test_a_failed_chrome_listing_removes_nothing(tmp_path):
    c = _clone(tmp_path, "OLD")
    born = _birth(c)
    r = _call(f'date() {{ if [ "$1" = +%s ]; then echo {born + 1200}; else command date "$@"; fi; }}\n'
              f'chrome_start_epochs() {{ return 1; }}\nprune_chrome_code_sign_clones "{tmp_path}"')
    assert c.exists() and "could not list running Chrome" in r.stdout


_NOW = 'date() { if [ "$1" = +%s ]; then echo 1000000; else command date "$@"; fi; }\n'


def test_chrome_start_epochs_reads_only_the_browser_from_elapsed_time():
    fake = (_NOW + 'ps() { printf "%s\\n" '
            '"1-02:03:04 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome" '
            '"     05:06 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome" '
            '"  01:00:00 /Applications/Google Chrome.app/Contents/Frameworks/X/Google Chrome Helper (GPU)"; }\n'
            'chrome_start_epochs')
    assert _call(fake).stdout.split() == [str(1000000 - 93784), str(1000000 - 306)]


def test_an_unreadable_elapsed_time_fails_the_listing():
    r = subprocess.run(["bash", "-c", _helper_prelude() + "\n" + _NOW +
                        'ps() { echo "garbage /Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; }\n'
                        'chrome_start_epochs'], capture_output=True, text=True, timeout=60)
    assert r.returncode != 0


def _old_dir(p: Path) -> Path:
    p.mkdir(parents=True)
    f = p / "f"
    f.write_text("x")
    for q in (f, p):
        os.utime(q, (OLD, OLD))
    return p


needs_lsof = pytest.mark.skipif(shutil.which("lsof") is None, reason="temp-dir pruning is skipped without lsof")


def _repo_with_unpushed_commit(p: Path) -> Path:
    p.mkdir(parents=True)
    git = ["git", "-C", str(p), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
           "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "core.fsmonitor=false"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    (p / "work.txt").write_text("unpushed")
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "unpushed"], check=True)
    for q in [p, *p.rglob("*")]:
        try:
            os.utime(q, (OLD, OLD), follow_symlinks=False)
        except FileNotFoundError:  # a transient git lock/temp file removed after the listing (seen on CI runners)
            continue
    return p


# Only tmp_dir_recent is stubbed in the reporting tests: utime cannot age ctime, so a
# test tree always looks recent to the real check (covered on its own below).
@needs_lsof
def test_a_stale_tree_holding_unpushed_git_work_is_reported_never_removed(tmp_path):
    repo = _repo_with_unpushed_commit(tmp_path / "root" / "clone")
    r = _call(f'export CLEANUP_PRUNE_TMP=1 CLEANUP_TMP_DAYS=7\npgrep() {{ :; }}\n'
              f'tmp_dir_recent() {{ [ "$2" != 7 ]; }}\nreport_stale_tmp "{tmp_path / "root"}"')
    assert (repo / ".git").is_dir() and (repo / "work.txt").exists()
    assert f"[REPORT] stale temp dir {repo}" in r.stdout


@needs_lsof
def test_in_use_temp_dirs_are_not_reported(tmp_path):
    import socket
    old = _old_dir(tmp_path / "stale")
    recent = _old_dir(tmp_path / "recent")
    sock_dir = _old_dir(tmp_path / "sock")
    srv = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    os.chdir(sock_dir)  # a relative bind dodges the 104-byte AF_UNIX path limit
    try:
        srv.bind("s")
    finally:
        os.chdir(here)
    srv.listen(1)
    held = _old_dir(tmp_path / "held")
    cwd = _old_dir(tmp_path / "cwd")
    procs = [subprocess.Popen(["tail", "-f", str(held / "f")]), subprocess.Popen(["sleep", "60"], cwd=cwd)]
    try:
        time.sleep(0.5)
        r = _call(f'export CLEANUP_TMP_DAYS=7\npgrep() {{ :; }}\n'
                  f'tmp_dir_recent() {{ [ "$1" = "{recent}" ]; }}\nreport_stale_tmp "{tmp_path}"')
    finally:
        srv.close()
        for p in procs:
            p.kill()
    reported = {line.split("stale temp dir ")[1].split(" (")[0] for line in r.stdout.splitlines() if "[REPORT]" in line}
    assert reported == {str(old)}, r.stdout
    assert all(d.exists() for d in (old, recent, held, cwd, sock_dir))
    assert "holds a socket" in r.stdout


@pytest.mark.parametrize("days", ["0", "abc"])
def test_an_invalid_day_count_fails_the_pass(tmp_path, days):
    r = subprocess.run(["bash", "-c", _helper_prelude() + f'\nexport CLEANUP_TMP_DAYS={days}\nreport_stale_tmp "{tmp_path}"'],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "CLEANUP_TMP_DAYS" in r.stderr


def test_the_chrome_copies_are_looked_for_in_the_sibling_x_dir():
    stubs = ('prune_chrome_code_sign_clones() { echo "clones $1"; }\n'
             'report_stale_tmp() { echo "tmp $1"; }\n')
    assert _call(stubs + 'user_temp_cleanup /var/folders/ab/cd/T/').stdout.split("\n")[:2] == [
        "clones /var/folders/ab/cd/X/com.google.Chrome.code_sign_clone", "tmp /var/folders/ab/cd/T"]
    assert _call(stubs + 'CLEANUP_CHROME_CLONE_DIR=/elsewhere user_temp_cleanup /v/T').stdout.startswith("clones /elsewhere\n")
    failing = subprocess.run(["bash", "-c", _helper_prelude() + '\nprune_chrome_code_sign_clones() { :; }\n'
                              'report_stale_tmp() { return 1; }\nuser_temp_cleanup /v/T'], timeout=60)
    assert failing.returncode == 1


def test_recency_counts_new_files_copied_dirs_and_unreadable_parts(tmp_path):
    def recent(d: Path, days: int = 7) -> bool:
        return subprocess.run(["bash", "-c", _helper_prelude() + f'\ntmp_dir_recent "{d}" {days}'],
                              timeout=60).returncode == 0
    fresh = _old_dir(tmp_path / "fresh")
    (fresh / "new").write_text("y")
    assert recent(fresh)
    assert not recent(fresh, 0)  # nothing is younger than 0 days: the stale path is reachable
    assert recent(_repo_with_unpushed_commit(tmp_path / "repo"))  # real check: git's writes leave ctime fresh
    copied = tmp_path / "copied"
    subprocess.run(["cp", "-Rp", str(_old_dir(tmp_path / "src")), str(copied)], check=True)
    assert recent(copied)  # old mtimes, new ctime
    locked = _old_dir(tmp_path / "locked")
    (locked / "sub").mkdir()
    os.chmod(locked / "sub", 0)
    try:
        if os.geteuid() != 0:
            assert recent(locked)  # find error counts as in use
    finally:
        os.chmod(locked / "sub", 0o700)


def test_stale_days_exceed_the_longest_live_session():
    fake = 'pgrep() { echo 4242; }\nps() { echo " 12-03:00:00"; }\nstale_tmp_days'
    assert _call(fake).stdout.strip() == "13"
    assert _call('pgrep() { :; }\nCLEANUP_TMP_DAYS=9 stale_tmp_days').stdout.strip() == "9"


def test_stale_days_count_the_calling_session_and_reject_zero():
    # macOS pgrep hides its own ancestors unless given -a
    fake = 'pgrep() { [ "$1" = -a ] && echo 4242; }\nps() { echo " 3-00:00:00"; }\nstale_tmp_days'
    assert _call(fake).stdout.strip() == "7"
    fake = 'pgrep() { [ "$1" = -a ] && echo 4242; }\nps() { echo " 9-00:00:00"; }\nstale_tmp_days'
    assert _call(fake).stdout.strip() == "10"
    r = subprocess.run(["bash", "-c", _helper_prelude() + "\nCLEANUP_TMP_DAYS=0 stale_tmp_days"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "at least 1" in r.stderr
