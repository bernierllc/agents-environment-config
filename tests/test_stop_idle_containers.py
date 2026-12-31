"""Idle detection and stop rules in scripts/stop-idle-containers.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stop-idle-containers.py"
spec = importlib.util.spec_from_file_location("stop_idle_containers", SCRIPT)
sic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sic)

H = 3600.0

LSOF = """COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME
node     1611 me     23u  IPv4 0x1      0t0  TCP 127.0.0.1:61234->127.0.0.1:54322 (ESTABLISHED)
node     1611 me     24u  IPv6 0x2      0t0  TCP [::1]:61235->[::1]:6379 (ESTABLISHED)
com.docke 900 me     30u  IPv4 0x3      0t0  TCP 127.0.0.1:54322->127.0.0.1:61234 (ESTABLISHED)
curl     2000 me     5u   IPv4 0x4      0t0  TCP 192.168.1.5:50000->140.82.112.3:443 (ESTABLISHED)
"""


def container(name, labels=None, ports=(), auto_remove=False):
    return {
        "Name": "/" + name,
        "Config": {"Labels": labels},
        "HostConfig": {"AutoRemove": auto_remove},
        "NetworkSettings": {"Ports": {f"{p}/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(p)}] for p in ports}
                            | {"9999/tcp": None}},
    }


INSPECT = [
    container("supabase_db_shop", {"com.supabase.cli.project": "shop"}, [54322]),
    container("supabase_kong_shop", {"com.supabase.cli.project": "shop"}, [54321]),
    container("app-db-1", {"com.docker.compose.project": "app"}, [5433]),
    container("app-worker-1", {"com.docker.compose.project": "app"}),
    container("loose-db", None, [5544]),
    container("vitest-boot", None, [5600], auto_remove=True),
    container("sidecar", {}),
]


def test_active_ports_keeps_loopback_remote_ports_only():
    # the server side (54322->61234) names an ephemeral client port; remote 443 is not loopback
    assert sic.active_ports(LSOF) == {54322, 6379, 61234}


def test_group_containers():
    g = sic.group_containers(INSPECT)
    assert set(g) == {"supabase:shop", "compose:app", "container:loose-db",
                      "container:vitest-boot", "container:sidecar"}
    assert g["supabase:shop"]["ports"] == {54321, 54322}
    assert g["compose:app"]["names"] == ["app-db-1", "app-worker-1"]
    assert g["container:vitest-boot"]["auto_remove"] is True
    assert g["container:sidecar"]["ports"] == set()


def test_decide(monkeypatch):
    monkeypatch.setattr(sic, "IDLE_S", 2 * H)
    now = 100 * H
    groups = sic.group_containers(INSPECT)
    state = {"supabase:shop": now - 5 * H, "compose:app": now - 3 * H}
    stop, new_state, notes = sic.decide(groups, {54322}, state, now)
    assert stop == ["compose:app"]                      # idle 3h; shop is in use right now
    assert new_state["supabase:shop"] == now            # use resets the clock
    assert new_state["container:loose-db"] == now       # first sighting starts the clock
    assert "container:vitest-boot" not in new_state     # --rm: never touched
    assert "container:sidecar" not in new_state         # no ports: no signal
    assert any("--rm" in n for n in notes) and any("no published ports" in n for n in notes)


def test_stop_command(monkeypatch):
    groups = sic.group_containers(INSPECT)
    assert sic.stop_command(groups["compose:app"]) == ["docker", "compose", "-p", "app", "stop"]
    assert sic.stop_command(groups["container:loose-db"]) == ["docker", "stop", "loose-db"]
    monkeypatch.setattr(sic.shutil, "which", lambda name: None)
    assert sic.stop_command(groups["supabase:shop"]) is None
    monkeypatch.setattr(sic.shutil, "which", lambda name: "/usr/local/bin/" + name)
    assert sic.stop_command(groups["supabase:shop"]) == ["supabase", "stop", "--project-id", "shop"]


@pytest.fixture
def docker(monkeypatch, tmp_path):
    """Fake machine: every group idle for 3h per the state file; records the commands run."""
    calls = []
    host = {"value": "unix:///tmp/docker.sock"}

    def fake_run(cmd, env=None, timeout=120):
        calls.append((cmd, env))
        if cmd[:2] == ["docker", "context"]:
            return host["value"] + "\n"
        if cmd[:2] == ["docker", "ps"]:
            return "id1\nid2\n"
        if cmd[:2] == ["docker", "inspect"]:
            return json.dumps(INSPECT)
        if cmd[0] == "lsof":
            raise subprocess.CalledProcessError(1, cmd, output=LSOF)  # lsof's partial-permission exit
        return ""

    monkeypatch.setattr(sic, "run", fake_run)
    monkeypatch.setattr(sic.shutil, "which", lambda name: "/usr/local/bin/" + name)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setenv("DOCKER_CONTEXT", "colima")
    monkeypatch.setattr(sic, "IDLE_S", 2 * H)
    state = tmp_path / "state.json"
    old = sic.time.time() - 3 * H
    state.write_text(json.dumps({"compose:app": old, "container:loose-db": old, "supabase:shop": old}))
    monkeypatch.setattr(sic, "STATE", state)
    return {"calls": calls, "host": host, "state": state}


def stops(calls):
    return [c for c, _ in calls if c[:2] in (["docker", "stop"], ["supabase", "stop"]) or "compose" in c]


def test_report_only_by_default(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", False)
    assert sic.main() == 0
    assert stops(docker["calls"]) == []
    out = capsys.readouterr().out
    assert "would stop compose:app" in out and "would stop container:loose-db" in out
    assert "supabase:shop" not in out.split("would stop", 1)[1]  # 54322 is in use
    assert set(json.loads(docker["state"].read_text())) == {"compose:app", "container:loose-db", "supabase:shop"}


def test_enabled_stops_idle_groups_on_the_pinned_socket(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    assert sic.main() == 0
    assert stops(docker["calls"]) == [["docker", "compose", "-p", "app", "stop"], ["docker", "stop", "loose-db"]]
    for cmd, env in docker["calls"]:
        if cmd[0] == "docker" and cmd[1] != "context":
            assert env["DOCKER_HOST"] == "unix:///tmp/docker.sock" and "DOCKER_CONTEXT" not in env
    assert set(json.loads(docker["state"].read_text())) == {"supabase:shop"}  # stopped groups dropped


def test_remote_endpoint_is_left_alone(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["host"]["value"] = "tcp://build-box:2376"
    assert sic.main() == 0
    assert [c for c, _ in docker["calls"]] == [["docker", "context", "inspect", "--format",
                                                "{{.Endpoints.docker.Host}}"]]


def test_failed_stop_exits_1_and_keeps_state(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", True)
    inner = sic.run

    def failing(cmd, env=None, timeout=120):
        if cmd[:2] == ["docker", "stop"]:
            raise subprocess.CalledProcessError(1, cmd, stderr="Error: no such container")
        return inner(cmd, env, timeout)

    monkeypatch.setattr(sic, "run", failing)
    assert sic.main() == 1
    assert "no such container" in capsys.readouterr().err
    assert "container:loose-db" in json.loads(docker["state"].read_text())


def test_failure_log_names_the_command_not_its_argv():
    e = subprocess.TimeoutExpired(["docker", "compose", "-p", "app", "stop"], 300, stderr=b"still stopping\n")
    assert sic.why(e) == "docker timed out after 300s: still stopping"
