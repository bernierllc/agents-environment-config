"""Parsers and decision rules in scripts/resource-watch.py (the hourly memory/disk watch)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "resource-watch.py"
spec = importlib.util.spec_from_file_location("resource_watch", SCRIPT)
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

TOP = """Processes: 900 total
PhysMem: 31G used

PID    MEM   COMMAND
33173  8213M com.apple.Virtua
1611   3320M+ node
1158   120M  npm exec @notionhq
68413  1.5G  T3 Code (Beta)
900    959K  tiny
"""


def test_mem_units():
    assert rw.mem_to_mb("8213M") == 8213
    assert rw.mem_to_mb("1.5G") == 1536
    assert rw.mem_to_mb("2053M+") == 2053
    assert rw.mem_to_mb("1024K") == 1
    with pytest.raises(ValueError):
        rw.mem_to_mb("n/a")


def test_parse_top_keeps_multiword_commands():
    top = rw.parse_top(TOP)
    assert top[68413] == (1536, "T3 Code (Beta)")
    assert len(top) == 5


def test_parse_top_rejects_missing_header():
    with pytest.raises(ValueError):
        rw.parse_top("garbage")


def test_label_footprint_sums_the_process_tree():
    # launchd -> npm exec (1158, the job pid) -> node (1611): the leak lives in the child.
    labels = rw.parse_launchctl("PID\tStatus\tLabel\n1158\t0\tcom.example.my-mcp\n-\t0\tcom.idle\n")
    ppids = rw.parse_ppids("1611 1158\n1158 1\n33173 1\n68413 1\n900 1\n")
    fp = rw.label_footprints(rw.parse_top(TOP), ppids, labels)
    assert fp == {"com.example.my-mcp": 3440}


def test_swap_and_pressure():
    assert rw.parse_swap("vm.swapusage: total = 5120.00M  used = 3917.38M  free = 1202.62M  (encrypted)") == (3917.38, 5120.0)
    assert rw.parse_free_pct("Pageouts: 1\n\nSystem-wide memory free percentage: 58%\n") == 58


def test_only_long_running_test_containers_are_stale():
    ps = ("my-api-test-db\tUp 2 days\n"
          "my-app-vitest-boot-2472\tUp 30 hours\n"
          "setup-postgres-test-1\tUp 7 hours (healthy)\n"
          "supabase_db_my-project\tUp 8 days (healthy)\n"
          "inspiring_elgamal\tUp 44 hours\n"
          "payments-latest\tUp 3 days\n"
          "contest-api\tUp 3 days\n"
          "testing-dashboard\tUp 3 days\n")
    assert rw.stale_test_containers(ps) == ["my-api-test-db", "my-app-vitest-boot-2472"]
    assert rw.parse_up_hours("Up About an hour") == 1


def test_escalates_recurring_key_once_per_window():
    now = 10 * 86400.0
    ev = [{"ts": now - 3600 * i, "key": "restart:com.example.my-mcp"} for i in range(3)]
    ev += [{"ts": now - 8 * 86400, "key": "pressure"}] * 5  # outside the window
    ev += [{"ts": now, "key": "pressure"}] * 2  # under the threshold
    assert rw.due_escalations(ev, now) == [("restart:com.example.my-mcp", 3)]
    ev.append({"ts": now, "key": "escalated:restart:com.example.my-mcp"})
    assert rw.due_escalations(ev, now) == []
