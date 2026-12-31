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
ANON = "a" * 64

LSOF = """COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME
node     1611 me     23u  IPv4 0x1      0t0  TCP 127.0.0.1:61234->127.0.0.1:54322 (ESTABLISHED)
limactl   900 me     30u  IPv4 0x3      0t0  TCP 192.168.1.9:7000->192.168.1.5:50000 (ESTABLISHED)
limactl   900 me     31u  IPv6 0x4      0t0  TCP [::ffff:127.0.0.1]:51000->[::ffff:127.0.0.1]:54321 (ESTABLISHED)
node     1611 me     24u  IPv4 0x5      0t0  TCP 127.0.0.1:3000 (LISTEN)
"""


def container(name, labels=None, ports=(), udp=(), auto_remove=False, mounts=()):
    port_map = {f"{p}/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(p)}] for p in ports}
    port_map.update({f"{p}/udp": [{"HostIp": "0.0.0.0", "HostPort": str(p)}] for p in udp})
    port_map["9999/tcp"] = None  # exposed, not published
    return {
        "Id": "id-" + name,
        "Name": "/" + name,
        "Config": {"Labels": labels},
        "HostConfig": {"AutoRemove": auto_remove},
        "Mounts": [{"Type": "volume", "Name": m} for m in mounts],
        "NetworkSettings": {"Ports": port_map},
    }


INSPECT = [
    container("supabase_db_shop", {"com.supabase.cli.project": "shop"}, [54322], mounts=["supabase_db_shop"]),
    container("supabase_kong_shop", {"com.supabase.cli.project": "shop"}, [54321], mounts=[ANON]),
    container("app-db-1", {"com.docker.compose.project": "app"}, [5433]),
    container("app-worker-1", {"com.docker.compose.project": "app"}),
    container("loose-db", None, [5544], mounts=["loose_data"]),
    container("lan-db", None, [7000]),
    container("vitest-boot", None, [5600], auto_remove=True),
    container("dns", None, [5353], udp=[5353]),
    container("scratch-pg", None, [5700], mounts=[ANON]),
    container("sidecar", {}),
]


def test_active_ports_counts_every_established_connection():
    # loopback, LAN and IPv4-mapped IPv6 clients all count; LISTEN lines do not
    assert sic.active_ports(LSOF) == {61234, 54322, 7000, 50000, 51000, 54321}


def test_group_containers():
    g = sic.group_containers(INSPECT)
    assert set(g) == {"supabase:shop", "compose:app", "container:loose-db", "container:lan-db",
                      "container:vitest-boot", "container:dns", "container:scratch-pg", "container:sidecar"}
    assert g["supabase:shop"]["ports"] == {54321, 54322}
    assert g["compose:app"]["names"] == ["app-db-1", "app-worker-1"]
    assert g["container:vitest-boot"]["auto_remove"] is True
    assert g["container:dns"]["udp"] is True and g["container:dns"]["ports"] == {5353}
    assert g["container:scratch-pg"]["anon"] is True and g["container:loose-db"]["anon"] is False
    assert g["container:sidecar"]["ports"] == set()


@pytest.mark.parametrize("bad", [{}, "x", [1], [{"Name": 7, "Id": "a"}], [{"Name": "/x"}]])
def test_group_containers_rejects_a_non_inspect_shape(bad):
    with pytest.raises(ValueError):
        sic.group_containers(bad)


def test_decide():
    now = 100 * H
    groups = sic.group_containers(INSPECT)
    sk = {k: g["state_key"] for k, g in groups.items()}
    state = {sk[k]: now - 3 * H for k in groups}
    stop, new_state, notes = sic.decide(groups, {54322, 7000}, state, now, 2 * H)
    assert stop == ["compose:app", "container:loose-db"]
    assert new_state[sk["supabase:shop"]] == now           # in use: clock reset (its anon volume is fine)
    assert new_state[sk["container:lan-db"]] == now        # in use by a LAN client
    for skipped in ["container:vitest-boot", "container:dns", "container:scratch-pg", "container:sidecar"]:
        assert sk[skipped] not in new_state
    joined = "\n".join(notes)
    assert "--rm" in joined and "UDP" in joined and "anonymous volume" in joined and "no published TCP" in joined
    _, fresh, _ = sic.decide(groups, set(), {}, now, 2 * H)
    assert fresh[sk["compose:app"]] == now                 # first sighting starts the clock


def test_a_recreated_group_starts_a_fresh_clock():
    now = 100 * H
    old = sic.group_containers(INSPECT)
    state = {g["state_key"]: now - 3 * H for g in old.values()}
    recreated = [dict(c, Id=c["Id"] + "-new") if c["Name"] == "/app-db-1" else c for c in INSPECT]
    groups = sic.group_containers(recreated)
    assert groups["compose:app"]["state_key"] != old["compose:app"]["state_key"]
    stop, new_state, _ = sic.decide(groups, set(), state, now, 2 * H)
    assert "compose:app" not in stop and new_state[groups["compose:app"]["state_key"]] == now
    assert "container:loose-db" in stop  # unchanged ids keep their idle time


@pytest.mark.parametrize("raw", ["-1", "0.5", "abc", "nan", "inf"])
def test_parse_hours_rejects_bad_values(raw):
    with pytest.raises(ValueError):
        sic.parse_hours(raw)


def test_load_state_drops_bad_entries():
    state, notes = sic.load_state('{"container:x": true, "container:y": "1", "compose:ok": 5.0}')
    assert state == {"compose:ok": 5.0} and len(notes) == 2
    assert sic.load_state("[1, 2]") == ({}, ["state file is not an object, starting over"])
    assert sic.load_state("{nope")[0] == {}


def test_stop_command(monkeypatch):
    groups = sic.group_containers(INSPECT)
    # compose finds the project's containers by label; no file or project dir needed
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
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    fake = {"host": f"unix://{sock}", "ps": "id1\nid2\n", "inspect": json.dumps(INSPECT),
            "lsof": subprocess.CalledProcessError(1, ["lsof"], output=LSOF)}  # lsof's partial-permission exit

    def fake_run(cmd, env=None, timeout=120):
        calls.append((cmd, env))
        if cmd[:2] == ["docker", "context"]:
            return fake["host"] + "\n"
        key = ("inspect" if cmd[:2] == ["docker", "inspect"] else "ps" if cmd[:2] == ["docker", "ps"]
               else "lsof" if cmd[0] == "lsof" else None)
        if key:
            if isinstance(fake[key], BaseException):
                raise fake[key]
            return fake[key]
        return ""

    monkeypatch.setattr(sic, "run", fake_run)
    monkeypatch.setattr(sic.shutil, "which", lambda name: "/usr/local/bin/" + name)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setenv("DOCKER_CONTEXT", "colima")
    monkeypatch.setenv("STOP_IDLE_HOURS", "2")
    state = tmp_path / "state.json"
    old = sic.time.time() - 3 * H
    state.write_text(json.dumps({g["state_key"]: old for g in sic.group_containers(INSPECT).values()}))
    monkeypatch.setattr(sic, "STATE", state)
    return {"calls": calls, "fake": fake, "state": state, "sock": sock}


def stops(calls):
    return [c for c, _ in calls if c[:2] in (["docker", "stop"], ["supabase", "stop"]) or "compose" in c]


def test_report_only_by_default(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", False)
    assert sic.main() == 0
    assert stops(docker["calls"]) == []
    out = capsys.readouterr().out
    assert "would stop compose:app" in out and "would stop container:loose-db" in out
    assert "would stop supabase:shop" not in out and "would stop container:lan-db" not in out
    assert oct(docker["state"].with_name("state.json.lock").stat().st_mode & 0o777) == "0o600"


def test_enabled_stops_idle_groups_on_the_pinned_socket(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    assert sic.main() == 0
    assert stops(docker["calls"]) == [["docker", "compose", "-p", "app", "stop"], ["docker", "stop", "loose-db"]]
    for cmd, env in docker["calls"]:
        if cmd[0] == "docker" and cmd[1] != "context":
            assert env["DOCKER_HOST"] == docker["fake"]["host"] and "DOCKER_CONTEXT" not in env
    groups = sic.group_containers(INSPECT)
    assert set(json.loads(docker["state"].read_text())) == {groups[k]["state_key"]
                                                            for k in ("supabase:shop", "container:lan-db")}


def test_remote_endpoint_is_left_alone(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["fake"]["host"] = "tcp://build-box:2376"
    assert sic.main() == 0
    assert [c for c, _ in docker["calls"]] == [["docker", "context", "inspect", "--format",
                                                "{{.Endpoints.docker.Host}}"]]


@pytest.mark.parametrize("hours", ["-1", "abc"])
def test_bad_idle_hours_stop_nothing(docker, monkeypatch, hours):
    monkeypatch.setattr(sic, "ENABLED", True)
    monkeypatch.setenv("STOP_IDLE_HOURS", hours)
    assert sic.main() == 1
    assert docker["calls"] == []


@pytest.mark.parametrize("which,value", [
    ("inspect", "not json"),
    ("inspect", '{"Name": "x"}'),
    ("lsof", FileNotFoundError(2, "No such file or directory")),
    ("lsof", subprocess.TimeoutExpired(["lsof"], 60)),
    ("lsof", subprocess.CalledProcessError(1, ["lsof"], output="", stderr="lsof: WARNING: can't stat()\n")),
])
def test_unreadable_inputs_stop_nothing(docker, monkeypatch, capsys, which, value):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["fake"][which] = value
    assert sic.main() == 1
    assert stops(docker["calls"]) == []
    assert "stopping nothing" in capsys.readouterr().err


def test_bad_state_entries_never_read_as_idle(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", True)
    groups = sic.group_containers(INSPECT)
    docker["state"].write_text(json.dumps({groups["compose:app"]["state_key"]: True,
                                           groups["container:loose-db"]["state_key"]: None}))
    assert sic.main() == 0
    assert stops(docker["calls"]) == []  # clocks restart now instead of reading as idle since 1970
    assert capsys.readouterr().out.count("dropping bad state entry") == 2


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
    assert sic.group_containers(INSPECT)["container:loose-db"]["state_key"] in json.loads(docker["state"].read_text())


def test_failure_log_names_the_command_not_its_argv():
    e = subprocess.TimeoutExpired(["docker", "compose", "-p", "app", "stop"], 300, stderr=b"still stopping\n")
    assert sic.why(e) == "docker timed out after 300s: still stopping"


@pytest.mark.parametrize("how", ["no socket", "refused"])
def test_docker_not_running_exits_0(docker, monkeypatch, how):
    monkeypatch.setattr(sic, "ENABLED", True)
    if how == "no socket":
        docker["sock"].unlink()
    else:
        docker["fake"]["ps"] = subprocess.CalledProcessError(
            1, ["docker", "ps"], stderr="failed to connect to the docker API at unix:///x.sock; check if the path "
                                        "is correct and if the daemon is running: connect: connection refused")
    assert sic.main() == 0
    assert stops(docker["calls"]) == []


@pytest.mark.parametrize("err", [subprocess.TimeoutExpired(["docker", "ps"], 30),
                                 subprocess.CalledProcessError(1, ["docker", "ps"], stderr="permission denied")])
def test_docker_not_answering_exits_1(docker, monkeypatch, capsys, err):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["fake"]["ps"] = err
    assert sic.main() == 1
    assert stops(docker["calls"]) == []
    assert "stopping nothing" in capsys.readouterr().err


def test_a_group_in_use_by_stop_time_is_kept(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    inner, seen = sic.run, []

    def lsof_late_client(cmd, env=None, timeout=120):
        if cmd[0] == "lsof":
            seen.append(1)
            if len(seen) > 1:  # a client of loose-db (port 5544) connected after the first sample
                return LSOF + "node 9 u 3u IPv4 0t0 TCP 127.0.0.1:62000->127.0.0.1:5544 (ESTABLISHED)\n"
        return inner(cmd, env, timeout)

    monkeypatch.setattr(sic, "run", lsof_late_client)
    assert sic.main() == 0
    assert stops(docker["calls"]) == [["docker", "compose", "-p", "app", "stop"]]
    key = sic.group_containers(INSPECT)["container:loose-db"]["state_key"]
    assert json.loads(docker["state"].read_text())[key] > sic.time.time() - 60


def test_a_failed_recheck_keeps_the_group_and_fails_the_run(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    inner, seen = sic.run, []

    def lsof_dies(cmd, env=None, timeout=120):
        if cmd[0] == "lsof":
            seen.append(1)
            if len(seen) > 1:
                raise subprocess.TimeoutExpired(cmd, 60)
        return inner(cmd, env, timeout)

    monkeypatch.setattr(sic, "run", lsof_dies)
    assert sic.main() == 1
    assert stops(docker["calls"]) == []


def test_an_overlapping_run_exits_0_and_does_nothing(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", True)
    before = docker["state"].read_text()
    with docker["state"].with_name("state.json.lock").open("w") as held:
        sic.fcntl.flock(held, sic.fcntl.LOCK_EX | sic.fcntl.LOCK_NB)
        assert sic.main() == 0
    assert docker["calls"] == [] and docker["state"].read_text() == before
    assert "another run holds the lock" in capsys.readouterr().out


def test_unreadable_state_file_exits_1(docker, monkeypatch, capsys):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["state"].unlink()
    docker["state"].mkdir()
    assert sic.main() == 1
    assert stops(docker["calls"]) == []
    assert "cannot read state file" in capsys.readouterr().err


def test_a_restarted_container_starts_a_fresh_clock():
    restarted = [dict(c, State={"StartedAt": "2026-12-31T12:00:00Z"}) if c["Name"] == "/loose-db" else c
                 for c in INSPECT]
    assert (sic.group_containers(restarted)["container:loose-db"]["state_key"]
            != sic.group_containers(INSPECT)["container:loose-db"]["state_key"])


RESTARTED = json.dumps([dict(c, State={"StartedAt": "2026-12-31T19:30:00Z"}) if c["Name"] == "/loose-db" else c
                        for c in INSPECT])


@pytest.mark.parametrize("when", ["before the first stop", "during the first stop"])
def test_a_group_restarted_during_the_run_is_kept_with_a_fresh_clock(docker, monkeypatch, when):
    monkeypatch.setattr(sic, "ENABLED", True)
    inner = sic.run

    def restart_loose_db(cmd, env=None, timeout=120):
        if when == "before the first stop" and cmd[0] == "lsof":
            docker["fake"]["inspect"] = RESTARTED  # restarted while the first sample was taken
        if "compose" in cmd:
            docker["fake"]["inspect"] = RESTARTED  # restarted while compose:app was stopping
        return inner(cmd, env, timeout)

    monkeypatch.setattr(sic, "run", restart_loose_db)
    assert sic.main() == 0
    assert stops(docker["calls"]) == [["docker", "compose", "-p", "app", "stop"]]
    state = json.loads(docker["state"].read_text())
    old = sic.group_containers(INSPECT)["container:loose-db"]["state_key"]
    new = sic.group_containers(json.loads(RESTARTED))["container:loose-db"]["state_key"]
    assert old not in state and state[new] > sic.time.time() - 60


def test_no_established_connections_at_all_is_idle_not_a_failure(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    docker["fake"]["lsof"] = subprocess.CalledProcessError(1, ["lsof"], output="", stderr="")  # real lsof, none
    assert sic.main() == 0
    assert ["docker", "stop", "loose-db"] in stops(docker["calls"])


def test_an_interrupted_run_saves_its_clocks_and_exits_130(docker, monkeypatch):
    monkeypatch.setattr(sic, "ENABLED", True)
    inner = sic.run

    def interrupt_second_stop(cmd, env=None, timeout=120):
        if cmd[:2] == ["docker", "stop"]:
            raise KeyboardInterrupt
        return inner(cmd, env, timeout)

    monkeypatch.setattr(sic, "run", interrupt_second_stop)
    assert sic.main() == 130
    state = json.loads(docker["state"].read_text())
    assert sic.group_containers(INSPECT)["compose:app"]["state_key"] not in state  # stopped before the interrupt
