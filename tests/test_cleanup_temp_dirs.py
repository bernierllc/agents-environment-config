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


def test_chrome_start_epochs_reads_only_the_browser():
    fake = ('ps() { if [ "$1" = -axo ]; then printf "%s\\n" '
            '"  956 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome" '
            '" 1051 /Applications/Google Chrome.app/Contents/Frameworks/X/Google Chrome Helper (GPU)"; '
            'else echo "Thu Dec 31 15:10:58 2026"; fi; }\nchrome_start_epochs')
    out = _call(fake).stdout.split()
    expect = subprocess.run(["date", "-j", "-f", "%a %b %d %T %Y", "Thu Dec 31 15:10:58 2026", "+%s"],
                            capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
    assert out == [expect]


def _old_dir(p: Path) -> Path:
    p.mkdir(parents=True)
    f = p / "f"
    f.write_text("x")
    for q in (f, p):
        os.utime(q, (OLD, OLD))
    return p


needs_lsof = pytest.mark.skipif(shutil.which("lsof") is None, reason="temp-dir pruning is skipped without lsof")


@needs_lsof
def test_stale_temp_dirs_are_reported_not_removed_by_default(tmp_path):
    old = _old_dir(tmp_path / "stale")
    r = _call(f'stale_tmp_days() {{ echo 7; }}\nprune_stale_tmp "{tmp_path}"')
    assert old.exists() and "[REPORT] stale temp dir" in r.stdout


@needs_lsof
def test_opt_in_removes_stale_dirs_but_keeps_recent_open_and_cwd_ones(tmp_path):
    old = _old_dir(tmp_path / "stale")
    recent = _old_dir(tmp_path / "recent")
    (recent / "new").write_text("y")  # one recent file inside keeps the whole dir
    held = _old_dir(tmp_path / "held")
    cwd = _old_dir(tmp_path / "cwd")
    procs = [subprocess.Popen(["tail", "-f", str(held / "f")]), subprocess.Popen(["sleep", "60"], cwd=cwd)]
    try:
        time.sleep(0.5)
        r = _call(f'export CLEANUP_PRUNE_TMP=1\nstale_tmp_days() {{ echo 7; }}\nprune_stale_tmp "{tmp_path}"')
    finally:
        for p in procs:
            p.kill()
    assert not old.exists()
    assert recent.exists() and held.exists() and cwd.exists(), r.stdout


def test_stale_days_exceed_the_longest_live_session():
    fake = 'pgrep() { echo 4242; }\nps() { echo " 12-03:00:00"; }\nstale_tmp_days'
    assert _call(fake).stdout.strip() == "13"
    assert _call('pgrep() { :; }\nCLEANUP_TMP_DAYS=9 stale_tmp_days').stdout.strip() == "9"
